"""Generatore comandi CLI basato sui profili dispositivo e gestione placeholder."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Iterable

from app.models import (
    DeviceProfile,
    LanIpRequest,
    LanVlanRequest,
    PortForwardRequest,
    PortModeRequest,
    TftpConfigRequest,
    UsbConfigCopyRequest,
    UsbUpdateRequest,
    WifiConfigRequest,
)

PLACEHOLDER_REGEX = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")
ANGLE_PLACEHOLDER_REGEX = re.compile(r"(?<!<)<([^<>\r\n]{1,48})>(?!>)")
IGNORED_ANGLE_TOKENS = {"empty"}


class CommandBuildError(ValueError):
    """Errore di validazione dei parametri per la generazione dei comandi CLI."""


def extract_placeholders(text: str) -> list[str]:
    """Restituisce i nomi unici dei placeholder {{VAR}} nell'ordine in cui compaiono."""
    seen: list[str] = []
    for match in PLACEHOLDER_REGEX.finditer(text):
        key = match.group(1)
        if key not in seen:
            seen.append(key)
    return seen


def render_placeholders(text: str, values: dict[str, str]) -> str:
    """Sostituisce i placeholder {{VAR}} nel testo con i valori forniti."""
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in values and values[key] != "":
            return str(values[key])
        return match.group(0)

    return PLACEHOLDER_REGEX.sub(_replace, text)


MINIMAL_MANAGED_PLACEHOLDERS = {
    "IP_CPE",
    "CPE_IP",
    "WAN_IP",
    "LAN_IP",
    "CPE_MASK",
    "WAN_MASK",
    "LAN_MASK",
    "SUBNET_MASK",
    "CPE_CIDR",
    "WAN_CIDR",
    "LAN_CIDR",
    "CIDR",
    "IP_POP",
    "POP_IP",
    "GATEWAY_IP",
    "NEXT_HOP",
    "VLAN",
    "VLAN_ID",
    "WAN_VLAN",
    "MGMT_VLAN",
    "HOSTNAME",
    "SYSNAME",
}

_IPV4_MASK_RE = re.compile(
    r"(?:ip\s+address|ip\s+addr)\s+(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,3}(?:\.\d{1,3}){3})",
    re.IGNORECASE,
)
_IPV4_CIDR_RE = re.compile(
    r"(?:ip\s+address|address=)\s*(\d{1,3}(?:\.\d{1,3}){3})/(\d{1,2})",
    re.IGNORECASE,
)
_DEFAULT_ROUTE_RE = re.compile(
    r"(?:ip\s+route(?:-static)?\s+0\.0\.0\.0(?:\s+0\.0\.0\.0|/0)\s+(?:(?:\S+\s+)?)|"
    r"set\s+ip\s+route\s+0\.0\.0\.0/0\s+|gateway=)(\d{1,3}(?:\.\d{1,3}){3})",
    re.IGNORECASE,
)
_VLAN_DETECT_PATTERNS = (
    re.compile(r"encapsulation\s+dot1[qQ]\s+(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"dot1q\s+termination\s+vid\s+(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"vlan-id[=\s]+(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"(?:interface|interfaces)\s+[A-Za-z0-9/_-]+\.(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"interface\s+(?:Vlanif|Vlan)(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"\bvlan\s+(\d{1,4})\b", re.IGNORECASE),
)
_HOSTNAME_DETECT_RE = re.compile(
    r"^(?:hostname|sysname|set\s+system\s+hostname)\s+([A-Za-z0-9_.-]+)"
    r"|^/system\s+identity\s+set\s+name=([A-Za-z0-9_.-]+)",
    re.IGNORECASE | re.MULTILINE,
)


def _norm_var_key(key: str) -> str:
    return re.sub(r"[\s_-]+", " ", key.strip().lower())


ANGLE_CPE_IP_MASK_KEYS = {"ip cpe/mask", "ip/mask", "ip wan/mask"}
ANGLE_CPE_IP_KEYS = {
    "ip wan data cpe",
    "ip wan cpe dati",
    "ip add wan dati",
    "ip cpe",
    "cpe ip",
    "wan dati",
}
ANGLE_CPE_MASK_KEYS = {
    "wan data network mask",
    "netmask wan dati",
    "subnetmask wan dati",
    "mask",
    "prefix length",
    "mask wan dati in formato /xx",
    "cpe mask",
    "cpe cidr",
}
ANGLE_POP_IP_KEYS = {
    "ip pe",
    "ip pop",
    "ip wan data pe",
    "ip wan pe dati",
    "ip dati pe",
    "ip add bng dati",
    "rotta",
    "ip gw",
    "ip gateway",
    "gateway",
}
ANGLE_VLAN_KEYS = {
    "vlan id dati",
    "vlan",
    "vlanid",
    "vlan id",
    "tag",
    "1036/1037",
    "do1q wan dati",
    "dot1q wan dati",
    "vlan dati",
}
ANGLE_HOSTNAME_KEYS = {"hostname", "sysname", "0705lccpe1"}
ANGLE_VOCE_IP_KEYS = {"ip add wan voce", "wan voce", "ip wan voce"}
ANGLE_VOCE_MASK_KEYS = {
    "netmask wan voce",
    "subnetmask wan voce",
    "mask wan voce in formato /xx",
}
ANGLE_VOCE_BNG_KEYS = {
    "ip add bng voce",
    "ip add nexthopbng voce",
    "nexthop bng voce",
    "ip bng voce",
}

ALL_MANAGED_ANGLE_KEYS = (
    ANGLE_CPE_IP_MASK_KEYS
    | ANGLE_CPE_IP_KEYS
    | ANGLE_CPE_MASK_KEYS
    | ANGLE_POP_IP_KEYS
    | ANGLE_VLAN_KEYS
    | ANGLE_HOSTNAME_KEYS
    | ANGLE_VOCE_IP_KEYS
    | ANGLE_VOCE_MASK_KEYS
    | ANGLE_VOCE_BNG_KEYS
)


def extract_template_variables(text: str) -> list[str]:
    """Restituisce i segnaposto non gestiti automaticamente ({{VAR}} e <VAR>) presenti nel testo."""
    seen: list[str] = []
    for key in extract_placeholders(text):
        if key not in MINIMAL_MANAGED_PLACEHOLDERS and key not in seen:
            seen.append(key)
    for match in ANGLE_PLACEHOLDER_REGEX.finditer(text):
        raw_key = match.group(1).strip()
        if not raw_key:
            continue
        norm = _norm_var_key(raw_key)
        if norm in IGNORED_ANGLE_TOKENS or norm in ALL_MANAGED_ANGLE_KEYS:
            continue
        # Ignora eventuali prompt Huawei/router o testo con simboli non da variabile
        if any(ch in raw_key for ch in ("=", ";", "\t")):
            continue
        token = f"<{raw_key}>"
        if token not in seen:
            seen.append(token)
    return seen


def extract_unresolved_template_tokens(text: str) -> list[str]:
    """Restituisce eventuali segnaposto {{VAR}} o <VAR> ancora presenti nel testo finale."""
    seen: list[str] = []
    for key in extract_placeholders(text):
        tok = f"{{{{{key}}}}}"
        if tok not in seen:
            seen.append(tok)
    for match in ANGLE_PLACEHOLDER_REGEX.finditer(text):
        raw_key = match.group(1).strip()
        if not raw_key or _norm_var_key(raw_key) in IGNORED_ANGLE_TOKENS:
            continue
        if any(ch in raw_key for ch in ("=", ";", "\t")):
            continue
        tok = f"<{raw_key}>"
        if tok not in seen:
            seen.append(tok)
    return seen


def normalize_mask_and_cidr(mask_or_cidr: str) -> tuple[str, str]:
    """Converte una subnet mask (es. 255.255.255.252) o un CIDR (es. /30 o 30) in (mask, cidr)."""
    cleaned = mask_or_cidr.strip().lstrip("/")
    if not cleaned:
        return "", ""
    try:
        net = ipaddress.IPv4Network(f"0.0.0.0/{cleaned}", strict=False)
        return str(net.netmask), str(net.prefixlen)
    except ValueError:
        return cleaned, ""


def _is_typical_lan_ip(ip_val: str) -> bool:
    return ip_val in ("192.168.1.1", "192.168.0.1", "192.168.1.254", "0.0.0.0")


def detect_minimal_network_params(text: str) -> dict[str, str]:
    """Rileva automaticamente IP CPE, Mask/CIDR, IP POP, VLAN, Hostname e (Vodafone) WAN Voce."""
    detected: dict[str, str] = {
        "ip_cpe": "",
        "cpe_mask": "",
        "cpe_cidr": "",
        "ip_pop": "",
        "vlan": "",
        "hostname": "",
        "ip_voce": "",
        "voce_mask": "",
        "voce_cidr": "",
        "ip_bng_voce": "",
        "has_voce": "",
    }

    # Verifica se il template contiene riferimenti Vodafone Voce (vcc1 / 1035 / WAN_VOCE)
    text_low = text.lower()
    if any(
        tok in text_low
        for tok in ("wan_voce", "bng_voce", "vcc1", ".1035", "dot1q 1035", "vid 1035")
    ):
        detected["has_voce"] = "1"

    # Raccoglie tutte le coppie (ip, mask, cidr, line_context) dal testo
    ip_entries: list[tuple[str, str, str, str]] = []
    current_iface = ""
    for line in text.splitlines():
        l_strip = line.strip()
        l_low = l_strip.lower()
        if l_low.startswith(("interface ", "set interfaces ")):
            current_iface = l_low
        m_mask = _IPV4_MASK_RE.search(l_strip)
        if m_mask:
            ip_v, mask_v = m_mask.group(1), m_mask.group(2)
            if ip_v != "0.0.0.0":
                m_norm, c_norm = normalize_mask_and_cidr(mask_v)
                ip_entries.append((ip_v, m_norm, c_norm, current_iface + " " + l_low))
            continue
        m_cidr = _IPV4_CIDR_RE.search(l_strip)
        if m_cidr:
            ip_v, cidr_v = m_cidr.group(1), m_cidr.group(2)
            if ip_v != "0.0.0.0":
                m_norm, c_norm = normalize_mask_and_cidr(cidr_v)
                ip_entries.append((ip_v, m_norm, c_norm, current_iface + " " + l_low))

    # Separa eventuali interfacce Voce (.1035 / vcc1) da Dati (.1036 / vcc2 / generiche non-LAN)
    voce_candidates = [
        e for e in ip_entries if any(k in e[3] for k in (".1035", "vcc1", "voce")) and not _is_typical_lan_ip(e[0])
    ]
    dati_candidates = [
        e for e in ip_entries if not any(k in e[3] for k in (".1035", "vcc1", "voce", "vlanif1", "lan_dati", "vlan30")) and not _is_typical_lan_ip(e[0])
    ]

    if voce_candidates:
        detected["ip_voce"], detected["voce_mask"], detected["voce_cidr"] = voce_candidates[0][:3]
    if dati_candidates:
        detected["ip_cpe"], detected["cpe_mask"], detected["cpe_cidr"] = dati_candidates[0][:3]
    elif ip_entries:
        # Fallback se il file ha solo un IP (es. config generica con Vlan1)
        non_lan = [e for e in ip_entries if not _is_typical_lan_ip(e[0])]
        chosen = non_lan[0] if non_lan else ip_entries[0]
        detected["ip_cpe"], detected["cpe_mask"], detected["cpe_cidr"] = chosen[:3]

    # Rileva IP POP (default route) e IP BNG Voce (vcc1 defaultrouter o rotte 91.80.x)
    pop_match = _DEFAULT_ROUTE_RE.search(text)
    if pop_match:
        detected["ip_pop"] = pop_match.group(1)

    bng_voce_m = re.search(
        r"(?:set\s+interfaces\s+vcc1\s+ip\s+defaultrouter|"
        r"(?:add\s+ip\s+route|ip\s+route(?:-static)?)\s+91\.80\.33\.0\s+255\.255\.255\.128)\s+(\d{1,3}(?:\.\d{1,3}){3})",
        text,
        re.IGNORECASE,
    )
    if bng_voce_m:
        detected["ip_bng_voce"] = bng_voce_m.group(1)

    # Rileva VLAN Dati (evitando 1035 voce e 30/1 LAN se esiste una VLAN dati come 1036/1037/835/100/90)
    vlan_candidates: list[str] = []
    for pattern in (
        *_VLAN_DETECT_PATTERNS,
        re.compile(r"802\.1QP\s+(\d{1,4})\b", re.IGNORECASE),
    ):
        for m in pattern.finditer(text):
            v = m.group(1)
            if v not in vlan_candidates:
                vlan_candidates.append(v)

    non_voce_lan_vlans = [v for v in vlan_candidates if v not in ("1", "30", "1035")]
    if non_voce_lan_vlans:
        detected["vlan"] = non_voce_lan_vlans[0]
    elif vlan_candidates:
        detected["vlan"] = vlan_candidates[0]

    host_match = _HOSTNAME_DETECT_RE.search(text)
    if host_match:
        val = host_match.group(1) or host_match.group(2) or ""
        if val and not val.startswith(("{{", "<")):
            detected["hostname"] = val
    else:
        aethra_host = re.search(r"^set\s+system\s+name\s+([A-Za-z0-9_.-]+)", text, re.IGNORECASE | re.MULTILINE)
        if aethra_host and not aethra_host.group(1).startswith("<"):
            detected["hostname"] = aethra_host.group(1)

    return detected


def apply_minimal_network_params(
    text: str,
    ip_cpe: str = "",
    cpe_mask_or_cidr: str = "",
    ip_pop: str = "",
    vlan: str = "",
    hostname: str = "",
    extra_placeholders: dict[str, str] | None = None,
    ip_voce: str = "",
    voce_mask_or_cidr: str = "",
    ip_bng_voce: str = "",
) -> str:
    """Applica IP CPE, Subnet Mask/CIDR, IP POP, VLAN, Hostname e (Vodafone) WAN Voce.

    Funziona su:
    - Template con segnaposto {{VAR}}
    - Template reali Fastweb / Vodafone con segnaposto <VAR> (es. <IP WAN DATA CPE>, <VLAN ID DATI>, <1036/1037>, <IP_ADD_WAN_DATI>, ecc.)
    - File di configurazione reali che contengono già vecchi IP/VLAN concreti
    """
    ip_cpe_clean = ip_cpe.strip()
    ip_pop_clean = ip_pop.strip()
    vlan_clean = vlan.strip()
    host_clean = hostname.strip()
    new_mask, new_cidr = normalize_mask_and_cidr(cpe_mask_or_cidr)

    ip_voce_clean = ip_voce.strip()
    ip_bng_voce_clean = ip_bng_voce.strip()
    voce_mask, voce_cidr = normalize_mask_and_cidr(voce_mask_or_cidr)

    existing_curly = set(extract_placeholders(text))
    existing_angle_norms = {
        _norm_var_key(m.group(1))
        for m in ANGLE_PLACEHOLDER_REGEX.finditer(text)
        if m.group(1).strip()
    }
    detected = detect_minimal_network_params(text)

    # 1) Sostituzione segnaposto {{VAR}}
    curly_values: dict[str, str] = {}
    angle_extra_values: dict[str, str] = {}
    for k, v in (extra_placeholders or {}).items():
        if k.startswith("<") and k.endswith(">"):
            angle_extra_values[_norm_var_key(k[1:-1])] = v
        else:
            curly_values[k] = v

    if ip_cpe_clean:
        for k in ("IP_CPE", "CPE_IP", "WAN_IP", "LAN_IP"):
            curly_values.setdefault(k, ip_cpe_clean)
    if new_mask:
        for k in ("CPE_MASK", "WAN_MASK", "LAN_MASK", "SUBNET_MASK"):
            curly_values.setdefault(k, new_mask)
    if new_cidr:
        for k in ("CPE_CIDR", "WAN_CIDR", "LAN_CIDR", "CIDR"):
            curly_values.setdefault(k, new_cidr)
    if ip_pop_clean:
        for k in ("IP_POP", "POP_IP", "GATEWAY_IP", "NEXT_HOP"):
            curly_values.setdefault(k, ip_pop_clean)
    if vlan_clean:
        for k in ("VLAN", "VLAN_ID", "WAN_VLAN", "MGMT_VLAN"):
            curly_values.setdefault(k, vlan_clean)
    if host_clean:
        for k in ("HOSTNAME", "SYSNAME"):
            curly_values.setdefault(k, host_clean)

    result = render_placeholders(text, curly_values)

    # 2) Sostituzione segnaposto reali Fastweb / Vodafone <...>
    def _replace_angle(match: re.Match[str]) -> str:
        raw_inner = match.group(1).strip()
        norm = _norm_var_key(raw_inner)
        if norm in IGNORED_ANGLE_TOKENS:
            return match.group(0)

        start_idx = match.start()
        preceded_by_slash = start_idx > 0 and result[start_idx - 1] == "/"

        if norm in ANGLE_CPE_IP_MASK_KEYS:
            if ip_cpe_clean:
                if new_cidr:
                    return f"{ip_cpe_clean}/{new_cidr}"
                if new_mask:
                    return f"{ip_cpe_clean} {new_mask}"
                return ip_cpe_clean
            return match.group(0)

        if norm in ANGLE_CPE_IP_KEYS:
            return ip_cpe_clean or match.group(0)

        if norm in ANGLE_CPE_MASK_KEYS:
            wants_cidr = preceded_by_slash or any(w in norm for w in ("prefix", "cidr", "/xx"))
            if wants_cidr and new_cidr:
                return new_cidr
            if not wants_cidr and new_mask:
                return new_mask
            return (new_cidr or new_mask) or match.group(0)

        if norm in ANGLE_POP_IP_KEYS:
            return ip_pop_clean or match.group(0)

        if norm in ANGLE_VLAN_KEYS:
            return vlan_clean or match.group(0)

        if norm in ANGLE_HOSTNAME_KEYS:
            return host_clean or match.group(0)

        if norm in ANGLE_VOCE_IP_KEYS:
            return ip_voce_clean or match.group(0)

        if norm in ANGLE_VOCE_MASK_KEYS:
            wants_cidr = preceded_by_slash or any(w in norm for w in ("prefix", "cidr", "/xx"))
            if wants_cidr and voce_cidr:
                return voce_cidr
            if not wants_cidr and voce_mask:
                return voce_mask
            return (voce_cidr or voce_mask) or match.group(0)

        if norm in ANGLE_VOCE_BNG_KEYS:
            return ip_bng_voce_clean or match.group(0)

        if norm in angle_extra_values and angle_extra_values[norm] != "":
            return angle_extra_values[norm]

        return match.group(0)

    result = ANGLE_PLACEHOLDER_REGEX.sub(_replace_angle, result)

    # Sostituisce anche eventuali parole bare tipiche Fastweb (IP_CPE, NET_MASK, IP_PE, .TAG / vid TAG)
    if ip_cpe_clean:
        result = re.sub(r"\bIP_CPE\b", ip_cpe_clean, result)
    if new_mask:
        result = re.sub(r"\bNET_MASK\b", new_mask, result)
    if ip_pop_clean:
        result = re.sub(r"\bIP_PE\b", ip_pop_clean, result)
    if vlan_clean:
        result = re.sub(r"(\.)TAG\b", rf"\g<1>{vlan_clean}", result)
        result = re.sub(r"(\bvid\s+)TAG\b", rf"\g<1>{vlan_clean}", result, flags=re.IGNORECASE)

    # 3) Sostituzione intelligente su file reali senza segnaposto
    has_cpe_ph = bool(existing_curly & {"IP_CPE", "CPE_IP", "WAN_IP", "LAN_IP"}) or bool(
        existing_angle_norms & (ANGLE_CPE_IP_KEYS | ANGLE_CPE_IP_MASK_KEYS)
    )
    has_pop_ph = bool(existing_curly & {"IP_POP", "POP_IP", "GATEWAY_IP", "NEXT_HOP"}) or bool(
        existing_angle_norms & ANGLE_POP_IP_KEYS
    )
    has_mask_ph = bool(
        existing_curly & {"CPE_MASK", "WAN_MASK", "LAN_MASK", "SUBNET_MASK", "CPE_CIDR", "WAN_CIDR", "LAN_CIDR", "CIDR"}
    ) or bool(existing_angle_norms & (ANGLE_CPE_MASK_KEYS | ANGLE_CPE_IP_MASK_KEYS))
    has_vlan_ph = bool(existing_curly & {"VLAN", "VLAN_ID", "WAN_VLAN", "MGMT_VLAN"}) or bool(
        existing_angle_norms & ANGLE_VLAN_KEYS
    )
    has_host_ph = bool(existing_curly & {"HOSTNAME", "SYSNAME"}) or bool(
        existing_angle_norms & ANGLE_HOSTNAME_KEYS
    )
    has_voce_ip_ph = bool(existing_angle_norms & ANGLE_VOCE_IP_KEYS)
    has_voce_mask_ph = bool(existing_angle_norms & ANGLE_VOCE_MASK_KEYS)
    has_voce_bng_ph = bool(existing_angle_norms & ANGLE_VOCE_BNG_KEYS)

    # Usa token sentinella per evitare collisioni se due IP si scambiano
    replacements: list[tuple[str, str, str]] = []
    if ip_cpe_clean and not has_cpe_ph and detected["ip_cpe"] and detected["ip_cpe"] != ip_cpe_clean:
        replacements.append((detected["ip_cpe"], "__MCC_NEW_CPE_IP__", ip_cpe_clean))
    if ip_pop_clean and not has_pop_ph and detected["ip_pop"] and detected["ip_pop"] != ip_pop_clean:
        replacements.append((detected["ip_pop"], "__MCC_NEW_POP_IP__", ip_pop_clean))
    if ip_voce_clean and not has_voce_ip_ph and detected["ip_voce"] and detected["ip_voce"] != ip_voce_clean:
        replacements.append((detected["ip_voce"], "__MCC_NEW_VOCE_IP__", ip_voce_clean))
    if ip_bng_voce_clean and not has_voce_bng_ph and detected["ip_bng_voce"] and detected["ip_bng_voce"] != ip_bng_voce_clean:
        replacements.append((detected["ip_bng_voce"], "__MCC_NEW_BNG_VOCE_IP__", ip_bng_voce_clean))

    for old_ip, sentinel, _new_ip in replacements:
        result = re.sub(rf"(?<![\d.]){re.escape(old_ip)}(?![\d.])", sentinel, result)
    for _old_ip, sentinel, new_ip in replacements:
        result = result.replace(sentinel, new_ip)

    if (new_mask or new_cidr) and not has_mask_ph:
        target_ip = ip_cpe_clean or detected["ip_cpe"]
        if target_ip:
            if new_mask and detected["cpe_mask"]:
                result = re.sub(
                    rf"(ip\s+address\s+{re.escape(target_ip)}\s+){re.escape(detected['cpe_mask'])}(?![\d.])",
                    rf"\g<1>{new_mask}",
                    result,
                    flags=re.IGNORECASE,
                )
            if new_cidr and detected["cpe_cidr"]:
                result = re.sub(
                    rf"({re.escape(target_ip)}/){re.escape(detected['cpe_cidr'])}\b",
                    rf"\g<1>{new_cidr}",
                    result,
                )

    if (voce_mask or voce_cidr) and not has_voce_mask_ph:
        target_voce_ip = ip_voce_clean or detected["ip_voce"]
        if target_voce_ip:
            if voce_mask and detected["voce_mask"]:
                result = re.sub(
                    rf"(ip\s+address\s+{re.escape(target_voce_ip)}\s+){re.escape(detected['voce_mask'])}(?![\d.])",
                    rf"\g<1>{voce_mask}",
                    result,
                    flags=re.IGNORECASE,
                )
            if voce_cidr and detected["voce_cidr"]:
                result = re.sub(
                    rf"({re.escape(target_voce_ip)}/){re.escape(detected['voce_cidr'])}\b",
                    rf"\g<1>{voce_cidr}",
                    result,
                )

    if vlan_clean and not has_vlan_ph and detected["vlan"] and detected["vlan"] != vlan_clean:
        old_v = re.escape(detected["vlan"])
        vlan_ctx_patterns = (
            rf"(encapsulation\s+dot1[qQ]\s+){old_v}\b",
            rf"(dot1q\s+termination\s+vid\s+){old_v}\b",
            rf"(802\.1QP\s+){old_v}\b",
            rf"(vlan-id[=\s]+){old_v}\b",
            rf"(interface\s+(?:Vlanif|Vlan|BDI)){old_v}\b",
            rf"((?:interface|interfaces)\s+[A-Za-z0-9/_-]+\.){old_v}\b",
            rf"(\bvlan\s+){old_v}\b",
            rf"(switchport\s+access\s+vlan\s+){old_v}\b",
            rf"(port\s+default\s+vlan\s+){old_v}\b",
            rf"(pvid\s+vlan\s+){old_v}\b",
        )
        for pat in vlan_ctx_patterns:
            result = re.sub(pat, rf"\g<1>{vlan_clean}", result, flags=re.IGNORECASE)

    if host_clean and not has_host_ph and detected["hostname"] and detected["hostname"] != host_clean:
        old_h = re.escape(detected["hostname"])
        result = re.sub(
            rf"^((?:hostname|sysname|set\s+system\s+hostname|set\s+system\s+name)\s+|/system\s+identity\s+set\s+name=){old_h}\b",
            rf"\g<1>{host_clean}",
            result,
            flags=re.IGNORECASE | re.MULTILINE,
        )

    return result


def parse_ipv4_and_mask(ip_str: str, mask_or_cidr: str) -> tuple[str, str, int, str]:
    """Valida IPv4 e subnet mask (o CIDR come '/24' o '24').

    Restituisce: (ip_address, subnet_mask, cidr_prefix, network_address)
    """
    ip_clean = ip_str.strip()
    mask_clean = mask_or_cidr.strip().lstrip("/")
    if not ip_clean or not mask_clean:
        raise CommandBuildError("Inserire sia l'indirizzo IP che la Subnet Mask (o prefisso CIDR).")

    try:
        iface = ipaddress.IPv4Interface(f"{ip_clean}/{mask_clean}")
    except ValueError as exc:
        raise CommandBuildError(f"Indirizzo IP o Subnet Mask non validi: {exc}") from exc

    return (
        str(iface.ip),
        str(iface.netmask),
        int(iface.network.prefixlen),
        str(iface.network.network_address),
    )


def _format_template_lines(
    lines: Iterable[str],
    context: dict[str, str],
    drop_empty_rendered: bool = True,
) -> list[str]:
    rendered: list[str] = []
    for raw in lines:
        try:
            line = raw.format(**context)
        except KeyError as exc:
            raise CommandBuildError(
                f"Template profilo non valido: segnaposto sconosciuto {exc}."
            ) from exc
        if drop_empty_rendered and raw.strip() != "" and line.strip() == "":
            continue
        rendered.append(line)
    return rendered


def _append_save_commands(commands: list[str], profile: DeviceProfile, save_after: bool) -> list[str]:
    if not save_after:
        return commands
    save_cmds = profile.cli.get("save_config", [])
    if save_cmds:
        return [*commands, *save_cmds]
    return commands


def build_usb_list_commands(profile: DeviceProfile, usb_path: str = "") -> list[str]:
    resolved_usb = usb_path.strip() or str(profile.cli.get("default_usb_path", "usb0:"))
    tpl = profile.templates.get("usb_list_files", ["dir {usb_path}"])
    return _format_template_lines(tpl, {"usb_path": resolved_usb}, drop_empty_rendered=False)


def build_reset_commands(profile: DeviceProfile, mode: str = "factory") -> list[str]:
    """Restituisce i comandi CLI specifici del profilo per Factory Reset o Solo Riavvio."""
    clean_mode = (mode or "factory").strip().lower()
    if clean_mode == "reboot":
        return list(profile.cli.get("reboot_device", ["reboot"]))
    return list(profile.cli.get("factory_reset", ["factory-reset", "y"]))


def build_post_operation_reboot_commands(profile: DeviceProfile, operation_kind: str = "generic") -> list[str]:
    """Restituisce i comandi CLI di riavvio da proporre dopo aggiornamento o configurazione CPE."""
    kind = (operation_kind or "generic").strip().lower()
    if kind in ("usb_config_direct", "tftp_config_direct") and profile.templates.get("usb_config_reload_direct"):
        return list(profile.templates["usb_config_reload_direct"])
    if kind in ("usb_config", "tftp_config", "tftp_config_direct") and profile.templates.get("usb_config_reload"):
        return list(profile.templates["usb_config_reload"])
    if kind in ("usb_firmware", "tftp_firmware", "xmodem") and profile.templates.get("usb_reload"):
        return list(profile.templates["usb_reload"])
    return list(profile.cli.get("reboot_device", profile.templates.get("usb_reload", ["reboot"])))


def build_tftp_lan_setup_commands(
    profile: DeviceProfile,
    interface: str = "",
    router_ip: str = "192.168.1.1",
    mask_or_cidr: str = "255.255.255.0",
    enable_dhcp: bool = True,
) -> list[str]:
    """Genera i comandi CLI per configurare una LAN temporanea (+ DHCP) sul modem sbiancato prima del TFTP."""
    ip_addr, subnet_mask, cidr, network_addr = parse_ipv4_and_mask(router_ip, mask_or_cidr)
    net = ipaddress.IPv4Network(f"{network_addr}/{cidr}")
    hosts = list(net.hosts())
    # Sceglie un range DHCP piccolo subito dopo l'IP del modem (es. 192.168.1.2 - 192.168.1.20)
    dhcp_hosts = [str(h) for h in hosts if str(h) != ip_addr]
    dhcp_start = dhcp_hosts[0] if dhcp_hosts else ip_addr
    dhcp_end = dhcp_hosts[min(18, len(dhcp_hosts) - 1)] if dhcp_hosts else ip_addr

    iface = (
        interface.strip()
        or str(profile.cli.get("default_tftp_lan_interface", ""))
        or str(profile.cli.get("default_lan_interface", "eth0"))
    )

    tpl_key = "tftp_setup_lan_dhcp" if enable_dhcp else "tftp_setup_lan"
    tpl = profile.templates.get(tpl_key) or profile.templates.get("tftp_setup_lan")
    if not tpl:
        raise CommandBuildError(
            f"Il profilo '{profile.name}' non definisce il template '{tpl_key}'."
        )

    context = {
        "tftp_lan_iface": iface,
        "router_ip": ip_addr,
        "subnet_mask": subnet_mask,
        "cidr": str(cidr),
        "network_address": network_addr,
        "dhcp_start": dhcp_start,
        "dhcp_end": dhcp_end,
    }
    return _format_template_lines(tpl, context, drop_empty_rendered=False)


def build_usb_update_commands(profile: DeviceProfile, req: UsbUpdateRequest) -> list[str]:
    """Genera i comandi CLI per l'aggiornamento firmware da chiavetta USB."""
    if req.custom_command.strip():
        commands = [line for line in req.custom_command.splitlines() if line.strip() != ""]
        if req.include_reload:
            commands.extend(profile.templates.get("usb_reload", ["reload"]))
        return commands

    firmware_file = req.firmware_file.strip()
    if not firmware_file:
        raise CommandBuildError("Inserire il nome del file firmware presente sulla chiavetta USB.")

    usb_path = req.usb_path.strip() or str(profile.cli.get("default_usb_path", "usb0:"))
    context = {
        "usb_path": usb_path,
        "firmware_file": firmware_file,
    }

    if firmware_file.lower().endswith(".pat") and profile.templates.get("usb_update_patch"):
        template_key = "usb_update_patch"
    else:
        template_key = "usb_update_direct" if req.mode == "direct" else "usb_update_copy_and_boot"
    tpl = profile.templates.get(template_key)
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template '{template_key}'.")

    commands = _format_template_lines(tpl, context, drop_empty_rendered=False)
    if req.include_reload:
        reload_tpl = profile.templates.get("usb_reload", ["reload"])
        commands.extend(_format_template_lines(reload_tpl, context, drop_empty_rendered=False))
    return commands


def build_usb_config_list_commands(profile: DeviceProfile, usb_path: str = "") -> list[str]:
    """Genera i comandi CLI per elencare i file di configurazione presenti sulla chiavetta USB."""
    resolved_usb = usb_path.strip() or str(profile.cli.get("default_usb_path", "usb0:/"))
    tpl = profile.templates.get("usb_config_list") or profile.templates.get("usb_list_files", ["dir {usb_path}"])
    return _format_template_lines(tpl, {"usb_path": resolved_usb}, drop_empty_rendered=False)


def is_huawei_profile(profile: DeviceProfile | None) -> bool:
    """Restituisce True se il profilo dispositivo corrisponde a un modem/router Huawei VRP."""
    if profile is None:
        return False
    return "huawei" in profile.id.lower() or "huawei" in profile.vendor.lower()


def normalize_config_filename_for_profile(profile: DeviceProfile | None, filename: str) -> str:
    """Normalizza l'estensione del file configurazione per il profilo attivo.

    Su Huawei VRP il comando 'startup saved-configuration' accetta solo file .cfg (o .zip):
    se il file termina in '.txt', viene automaticamente rinominato in '.cfg'.
    """
    clean = filename.strip()
    if not clean:
        return ""
    if is_huawei_profile(profile) and clean.lower().endswith(".txt"):
        return clean[:-4] + ".cfg"
    return clean


def resolve_tftp_config_filename(profile: DeviceProfile | None, file_path_or_name: str) -> str:
    """Calcola il nome file sicuro esposto via TFTP (con rinomina .txt -> .cfg su Huawei e senza spazi)."""
    raw = file_path_or_name.strip()
    if not raw:
        return ""
    base = Path(raw.replace("\\", "/")).name.strip()
    normalized = normalize_config_filename_for_profile(profile, base)
    return re.sub(r"\s+", "_", normalized)


def build_usb_config_copy_commands(profile: DeviceProfile, req: UsbConfigCopyRequest) -> list[str]:
    """Genera i comandi CLI specifici del modem per copiare/caricare una configurazione completa da USB."""
    if req.custom_command.strip():
        commands = [line for line in req.custom_command.splitlines() if line.strip() != ""]
        if req.include_reload:
            commands.extend(profile.templates.get("usb_config_reload", profile.templates.get("usb_reload", ["reload"])))
        return commands

    config_file = req.config_file.strip()
    if not config_file:
        raise CommandBuildError("Inserire il nome del file di configurazione presente sulla chiavetta USB (es. config.cfg / cliente.usr).")

    usb_path = req.usb_path.strip() or str(profile.cli.get("default_usb_path", "usb0:/"))
    target_config_file = normalize_config_filename_for_profile(profile, config_file)
    context = {
        "usb_path": usb_path,
        "config_file": config_file,
        "target_config_file": target_config_file,
    }

    is_direct = req.mode == "direct"
    template_key = "usb_config_direct" if is_direct else "usb_config_startup"
    tpl = profile.templates.get(template_key)
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template '{template_key}'.")

    commands: list[str] = []
    if is_direct and is_huawei_profile(profile) and target_config_file != config_file:
        commands.append(f"rename {usb_path}{config_file} {usb_path}{target_config_file}")
    commands.extend(_format_template_lines(tpl, context, drop_empty_rendered=False))
    if req.include_reload:
        if is_direct and profile.templates.get("usb_config_reload_direct"):
            reload_tpl = profile.templates["usb_config_reload_direct"]
        else:
            reload_tpl = profile.templates.get("usb_config_reload") or profile.templates.get("usb_reload", ["reload"])
        commands.extend(_format_template_lines(reload_tpl, context, drop_empty_rendered=False))
    return commands


def build_tftp_config_commands(profile: DeviceProfile | None, req: TftpConfigRequest) -> list[str]:
    """Genera i comandi CLI specifici del modem per caricare una configurazione completa via TFTP."""
    if req.custom_command.strip():
        commands = [line for line in req.custom_command.splitlines() if line.strip() != ""]
        if req.include_reload and profile:
            commands.extend(profile.templates.get("usb_config_reload", profile.templates.get("usb_reload", ["reload"])))
        return commands

    filename = resolve_tftp_config_filename(profile, req.config_file)
    if not filename:
        raise CommandBuildError("Selezionare un file di configurazione da servire via TFTP (es. config.cfg, cliente.txt, cliente.usr).")

    pc_ip = req.pc_ip.strip() or "192.168.1.2"
    context = {
        "pc_ip": pc_ip,
        "filename": filename,
        "config_file": filename,
    }

    is_direct = req.mode == "direct"
    tpl: list[str] | None = None
    if profile is not None:
        if is_direct and profile.templates.get("tftp_config_direct"):
            tpl = profile.templates["tftp_config_direct"]
        elif profile.templates.get("tftp_config"):
            tpl = profile.templates["tftp_config"]

    if tpl:
        commands = _format_template_lines(tpl, context, drop_empty_rendered=False)
    else:
        commands = [f"tftp {pc_ip} get {filename}"]

    if req.include_reload and profile is not None:
        if is_direct and profile.templates.get("usb_config_reload_direct"):
            reload_tpl = profile.templates["usb_config_reload_direct"]
        else:
            reload_tpl = profile.templates.get("usb_config_reload") or profile.templates.get("usb_reload", ["reload"])
        commands.extend(_format_template_lines(reload_tpl, context, drop_empty_rendered=False))
    return commands


def build_lan_ip_commands(profile: DeviceProfile, req: LanIpRequest) -> list[str]:
    """Genera i comandi CLI per il cambio IP LAN (+ pool DHCP e NAT/ACL opzionali)."""
    interface = req.interface.strip() or str(profile.cli.get("default_lan_interface", "Vlan1"))
    ip_addr, subnet_mask, cidr, network_addr = parse_ipv4_and_mask(req.ip_address, req.subnet_mask)

    net = ipaddress.IPv4Network(f"{network_addr}/{cidr}")
    hosts = list(net.hosts())
    default_start = str(hosts[9]) if len(hosts) > 10 else str(hosts[0] if hosts else ip_addr)
    default_end = str(hosts[-2]) if len(hosts) > 2 else str(hosts[-1] if hosts else ip_addr)

    context = {
        "interface": interface,
        "ip_address": ip_addr,
        "subnet_mask": subnet_mask,
        "wildcard_mask": str(net.hostmask),
        "cidr": str(cidr),
        "network_address": network_addr,
        "dhcp_pool_name": req.dhcp_pool_name.strip() or "LAN_POOL",
        "dhcp_exclude_start": req.dhcp_exclude_start.strip() or default_start,
        "dhcp_exclude_end": req.dhcp_exclude_end.strip() or default_end,
        "dns_server": req.dns_server.strip() or "8.8.8.8",
    }

    tpl = profile.templates.get("lan_ip_change")
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template 'lan_ip_change'.")

    commands = _format_template_lines(tpl, context)

    if req.configure_dhcp:
        dhcp_tpl = profile.templates.get("lan_dhcp_pool", [])
        if dhcp_tpl:
            commands.extend(_format_template_lines(dhcp_tpl, context))

    if req.update_nat:
        nat_tpl = profile.templates.get("lan_nat_update", [])
        if nat_tpl:
            commands.extend(_format_template_lines(nat_tpl, context))

    return _append_save_commands(commands, profile, req.save_after)


def _port_suffix(iface: str) -> str:
    digits = re.findall(r"\d+", iface)
    return digits[-1] if digits else re.sub(r"[^A-Za-z0-9]+", "_", iface).strip("_") or "1"


def build_lan_vlan_commands(profile: DeviceProfile, req: LanVlanRequest) -> list[str]:
    """Genera i comandi CLI per creare una nuova VLAN LAN completa di gateway, DHCP, NAT e porte."""
    vlan_id = req.vlan_id.strip()
    if not vlan_id.isdigit() or not (1 <= int(vlan_id) <= 4094):
        raise CommandBuildError("Inserire un ID VLAN numerico valido (1 - 4094).")

    vlan_name_clean = re.sub(r"[^A-Za-z0-9_-]+", "_", req.vlan_name.strip() or f"VLAN_{vlan_id}")
    vlan_iface_name = f"lan_{vlan_name_clean.lower()}"
    ip_addr, subnet_mask, cidr, network_addr = parse_ipv4_and_mask(req.ip_address, req.subnet_mask)

    net = ipaddress.IPv4Network(f"{network_addr}/{cidr}")
    hosts = list(net.hosts())
    default_start = str(hosts[9]) if len(hosts) > 10 else str(hosts[0] if hosts else ip_addr)
    default_end = str(hosts[-2]) if len(hosts) > 2 else str(hosts[-1] if hosts else ip_addr)
    bridge_id = req.bridge_id.strip() if req.bridge_id.strip().isdigit() else "2"

    context = {
        "vlan_id": vlan_id,
        "vlan_name": vlan_name_clean,
        "vlan_iface_name": vlan_iface_name,
        "ip_address": ip_addr,
        "subnet_mask": subnet_mask,
        "wildcard_mask": str(net.hostmask),
        "cidr": str(cidr),
        "network_address": network_addr,
        "dhcp_start": req.dhcp_start.strip() or default_start,
        "dhcp_end": req.dhcp_end.strip() or default_end,
        "dns_server": req.dns_server.strip() or "8.8.8.8",
        "bridge_id": bridge_id,
        "nat_rule_id": str(20 + int(bridge_id) * 10),
    }

    tpl = profile.templates.get("lan_vlan_add")
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template 'lan_vlan_add'.")

    commands = _format_template_lines(tpl, context)

    if req.configure_dhcp:
        dhcp_tpl = profile.templates.get("lan_vlan_dhcp", [])
        if dhcp_tpl:
            commands.extend(_format_template_lines(dhcp_tpl, context))

    if req.enable_nat:
        nat_tpl = profile.templates.get("lan_vlan_nat", [])
        if nat_tpl:
            commands.extend(_format_template_lines(nat_tpl, context))

    ports = [p.strip() for p in re.split(r"[,;\n]+", req.assign_ports.strip()) if p.strip()]
    port_tpl = profile.templates.get("lan_vlan_port_assign", [])
    if ports and port_tpl:
        for port_iface in ports:
            p_ctx = {**context, "port_iface": port_iface, "port_suffix": _port_suffix(port_iface)}
            commands.extend(_format_template_lines(port_tpl, p_ctx))

    return _append_save_commands(commands, profile, req.save_after)


def build_port_forward_commands(profile: DeviceProfile, req: PortForwardRequest) -> list[str]:
    """Genera i comandi CLI per aprire una porta (NAT Server / Port Forwarding) verso un IP LAN."""
    proto = req.protocol.strip().lower()
    if proto not in ("tcp", "udp", "both"):
        raise CommandBuildError("Protocollo non valido: scegliere tcp, udp oppure both (TCP+UDP).")

    ext_port = req.external_port.strip()
    int_port = req.internal_port.strip() or ext_port
    if not ext_port.isdigit() or not (1 <= int(ext_port) <= 65535):
        raise CommandBuildError("Inserire una porta esterna valida (1 - 65535).")
    if not int_port.isdigit() or not (1 <= int(int_port) <= 65535):
        raise CommandBuildError("Inserire una porta interna valida (1 - 65535).")

    int_ip = req.internal_ip.strip()
    try:
        ipaddress.IPv4Address(int_ip)
    except ValueError as exc:
        raise CommandBuildError(f"Indirizzo IP interno non valido: {int_ip}") from exc

    pub_ip = req.public_ip.strip()
    if pub_ip:
        try:
            ipaddress.IPv4Address(pub_ip)
        except ValueError as exc:
            raise CommandBuildError(f"Indirizzo IP pubblico non valido: {pub_ip}") from exc

    wan_iface = req.wan_interface.strip() or str(profile.cli.get("default_wan_interface", "vcc2"))
    huawei_global = pub_ip if pub_ip else "current-interface"
    cisco_global = pub_ip if pub_ip else f"interface {wan_iface}"

    tpl = profile.templates.get("port_forward")
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template 'port_forward'.")

    protocols = ["tcp", "udp"] if proto == "both" else [proto]
    commands: list[str] = []
    for p in protocols:
        ctx = {
            "protocol": p,
            "protocol_upper": p.upper(),
            "wan_interface": wan_iface,
            "public_ip": pub_ip,
            "huawei_global_target": huawei_global,
            "cisco_global_target": cisco_global,
            "external_port": ext_port,
            "internal_ip": int_ip,
            "internal_port": int_port,
            "description": req.description.strip() or f"PF_{p.upper()}_{ext_port}",
        }
        commands.extend(_format_template_lines(tpl, ctx))

    return _append_save_commands(commands, profile, req.save_after)


def build_port_mode_commands(profile: DeviceProfile, req: PortModeRequest) -> list[str]:
    """Genera i comandi CLI per configurare una porta in modalità Access o Trunk."""
    interface = req.interface.strip()
    if not interface:
        raise CommandBuildError("Specificare l'interfaccia/porta da configurare (es. GigabitEthernet0/1).")

    mode = req.mode.strip().lower()
    if mode not in ("access", "trunk"):
        raise CommandBuildError("Modalità porta non valida: scegliere 'access' o 'trunk'.")

    helpers = profile.helpers
    admin_cmd = helpers.get("admin_up", "no shutdown") if req.admin_up else helpers.get("admin_down", "shutdown")
    mikrotik_disabled = "no" if req.admin_up else "yes"

    voice_vlan_line = ""
    if req.voice_vlan.strip() and helpers.get("voice_vlan_format"):
        voice_vlan_line = helpers["voice_vlan_format"].format(voice_vlan=req.voice_vlan.strip())

    allowed_clean = re.sub(r"\s+", "", req.allowed_vlans.strip()) or "all"
    allowed_space = " ".join(part for part in re.split(r"[,\s]+", req.allowed_vlans.strip()) if part) or "all"

    if mode == "access" and not req.access_vlan.strip():
        raise CommandBuildError("Specificare la VLAN ID per la porta in modalità Access.")

    context = {
        "interface": interface,
        "port_suffix": _port_suffix(interface),
        "description": req.description.strip() or f"Porta {mode.upper()}",
        "access_vlan": req.access_vlan.strip() or "1",
        "voice_vlan": req.voice_vlan.strip(),
        "voice_vlan_line": voice_vlan_line,
        "native_vlan": req.native_vlan.strip() or "1",
        "allowed_vlans": allowed_clean,
        "allowed_vlans_space": allowed_space,
        "admin_state_cmd": admin_cmd,
        "mikrotik_disabled": mikrotik_disabled,
    }

    template_key = "port_access" if mode == "access" else "port_trunk"
    tpl = profile.templates.get(template_key)
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template '{template_key}'.")

    commands = _format_template_lines(tpl, context)
    if mode == "trunk" and profile.templates.get("port_trunk_vlan_line"):
        vlan_ids = [v for v in re.split(r"[,\s]+", req.allowed_vlans.strip()) if v.isdigit()]
        for vid in vlan_ids:
            commands.extend(
                _format_template_lines(
                    profile.templates["port_trunk_vlan_line"],
                    {**context, "vid": vid},
                )
            )
    return _append_save_commands(commands, profile, req.save_after)


def _quote_cli_if_spaces(value: str) -> str:
    """Quota il valore con doppi apici solo se contiene spazi (stile ADB VM B8802)."""
    if any(ch.isspace() for ch in value):
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _parse_adb_wifi_targets(radio_iface: str, band: str) -> list[tuple[str, str]]:
    """Mappa la selezione del menu a tendina Wi-Fi ADB in coppie (radio_name, ssid_slot)."""
    raw = radio_iface.strip()
    low = raw.lower()
    band_low = (band or "").lower()

    if "radio 1 + 2" in low or "entrambe" in low or "dual band" in low or ("ssid1" in low and "ssid2" in low) or ("ssid3" in low and "ssid4" in low):
        if "guest" in low or "ssid3" in low or "ssid4" in low:
            return [("Wi-Fi Radio 1", "SSID3"), ("Wi-Fi Radio 2", "SSID4")]
        return [("Wi-Fi Radio 1", "SSID1"), ("Wi-Fi Radio 2", "SSID2")]

    if "|" in raw:
        left, right = raw.split("|", 1)
        radio = left.strip().strip('"') or "Wi-Fi Radio 1"
        slot_match = re.search(r"\b(SSID\d+)\b", right, re.IGNORECASE)
        slot = slot_match.group(1).upper() if slot_match else ("SSID2" if "2" in radio else "SSID1")
        return [(radio, slot)]

    if any(tok in low for tok in ("radio 2", "ssid2", "ssid4", "wl1", "wlan1")) or ("5ghz" in low and "2.4" not in low):
        slot = "SSID4" if ("ssid4" in low or "guest" in low) else "SSID2"
        return [("Wi-Fi Radio 2", slot)]

    if any(tok in low for tok in ("radio 1", "ssid1", "ssid3", "wl0", "wlan0", "2.4")):
        slot = "SSID3" if ("ssid3" in low or "guest" in low) else "SSID1"
        return [("Wi-Fi Radio 1", slot)]

    radio_clean = raw.strip('"') or "Wi-Fi Radio 1"
    if "5ghz" in band_low and "2.4" not in band_low:
        return [(radio_clean, "SSID2")]
    return [(radio_clean, "SSID1")]


def build_wifi_commands(profile: DeviceProfile, req: WifiConfigRequest) -> list[str]:
    """Genera i comandi CLI per aggiungere o modificare una rete Wi-Fi."""
    ssid = req.ssid.strip()
    if not ssid:
        raise CommandBuildError("Inserire il nome della rete Wi-Fi (SSID).")
    if len(req.password) < 8:
        raise CommandBuildError("La password Wi-Fi WPA2/WPA3 deve contenere almeno 8 caratteri.")

    action = req.action.strip().lower()
    if action not in ("add", "modify"):
        raise CommandBuildError("Azione Wi-Fi non valida: scegliere 'add' o 'modify'.")

    helpers = profile.helpers
    wifi_state_cmd = helpers.get("wifi_enable", "no shutdown") if req.enabled else helpers.get("wifi_disable", "shutdown")
    mikrotik_wifi_disabled = "no" if req.enabled else "yes"
    radio_iface = req.radio_interface.strip() or str(profile.cli.get("default_wifi_interface", "Dot11Radio0"))
    band_low = (req.band or "").lower()
    aethra_rf_mode = "ac-an" if ("5ghz" in band_low and "2.4" not in band_low) or radio_iface.lower().endswith("1") else "b-g-n"

    context = {
        "radio_interface": radio_iface,
        "ssid": ssid,
        "ssid_cli": _quote_cli_if_spaces(ssid),
        "password": req.password,
        "password_cli": _quote_cli_if_spaces(req.password),
        "vlan_id": req.vlan_id.strip() or "1",
        "security": req.security.strip() or "WPA2-PSK",
        "band": req.band.strip() or "2.4GHz / 5GHz",
        "aethra_rf_mode": aethra_rf_mode,
        "wifi_state_cmd": wifi_state_cmd,
        "mikrotik_wifi_disabled": mikrotik_wifi_disabled,
    }

    template_key = "wifi_add" if action == "add" else "wifi_modify"
    tpl = profile.templates.get(template_key)
    if not tpl:
        raise CommandBuildError(f"Il profilo '{profile.name}' non definisce il template '{template_key}'.")

    # Gestione multi-radio / multi-SSID per ADB VM B8802 (configure -> interface -> wifi "Wi-Fi Radio 1/2" + ssid SSID1..4)
    if any("{adb_wifi_radio}" in line for line in tpl):
        targets = _parse_adb_wifi_targets(radio_iface, req.band)
        enter_cfg = list(profile.cli.get("enter_config", ["configure"]))
        exit_cfg = list(profile.cli.get("exit_config", ["commit", "exit"]))
        parent_enter = list(profile.cli.get("wifi_parent_enter", []))
        parent_exit = list(profile.cli.get("wifi_parent_exit", []))
        commands: list[str] = [*enter_cfg, *parent_enter]
        for adb_radio, adb_slot in targets:
            t_ctx = {**context, "adb_wifi_radio": adb_radio, "adb_ssid_slot": adb_slot}
            commands.extend(_format_template_lines(tpl, t_ctx))
        commands.extend(parent_exit)
        commands.extend(exit_cfg)
        return _append_save_commands(commands, profile, req.save_after)

    commands = _format_template_lines(tpl, context)
    return _append_save_commands(commands, profile, req.save_after)


def prepare_config_lines(
    raw_text: str,
    profile: DeviceProfile | None = None,
    skip_comments: bool = True,
    skip_empty: bool = True,
    wrap_with_config_mode: bool = False,
    save_after: bool = False,
) -> list[str]:
    """Pulisce uno script di configurazione completo o minimo prima dell'invio seriale."""
    comment_prefixes = tuple(profile.cli.get("comment_prefixes", ["!", "#"])) if profile else ("!", "#")
    lines: list[str] = []

    for raw_line in raw_text.splitlines():
        stripped = raw_line.strip()
        if skip_empty and not stripped:
            continue
        if skip_comments and stripped and any(stripped.startswith(p) for p in comment_prefixes):
            continue
        lines.append(raw_line.rstrip())

    if wrap_with_config_mode and profile:
        enter_cfg = list(profile.cli.get("enter_config", []))
        exit_cfg = list(profile.cli.get("exit_config", []))
        save_cmds_low = {s.strip().lower() for s in profile.cli.get("save_config", [])}
        first_low = lines[0].strip().lower() if lines else ""
        enter_first_low = enter_cfg[0].strip().lower() if enter_cfg else ""
        # Evita di duplicare 'configure' / 'system-view' / 'top' se lo script inizia già così
        prefix = (
            []
            if (enter_first_low and (first_low == enter_first_low or first_low.startswith(enter_first_low + " ")))
            else enter_cfg
        )
        tail_low = {l.strip().lower() for l in lines[-6:]}
        exit_last_low = exit_cfg[-1].strip().lower() if exit_cfg else ""
        already_exited = (
            bool(exit_last_low and exit_last_low in tail_low)
            or bool(save_cmds_low and tail_low & save_cmds_low)
            or any(t.startswith(("customerdefault", "restore defaultsettings")) for t in tail_low)
        )
        suffix = [] if already_exited else exit_cfg
        lines = [*prefix, *lines, *suffix]

    if save_after and profile:
        save_cmds = list(profile.cli.get("save_config", []))
        tail_low = {l.strip().lower() for l in lines[-6:]}
        if save_cmds and save_cmds[0].strip().lower() not in tail_low:
            lines.extend(save_cmds)

    return lines
