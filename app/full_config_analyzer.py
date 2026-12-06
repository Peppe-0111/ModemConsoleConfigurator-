"""Analizzatore e modifica coordinata di configurazioni complete reali (Aethra, Huawei, Cisco)."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field

from app.command_builder import normalize_mask_and_cidr


@dataclass
class FullConfigSummary:
    vendor: str = "Generico"
    hostname: str = ""
    lan_iface: str = ""
    lan_ip: str = ""
    lan_mask: str = ""
    lan_cidr: str = ""
    lan_network: str = ""
    lan_wildcard: str = ""
    voce_lan_ip: str = ""
    dhcp_dns: str = ""
    wifi_iface: str = ""
    wifi_ssid: str = ""
    wifi_has_encrypted_key: bool = False
    ports: list[str] = field(default_factory=list)
    port_forwards: list[str] = field(default_factory=list)

    def format_summary_line(self) -> str:
        parts = [f"Vendor: {self.vendor}"]
        if self.hostname:
            parts.append(f"Host: {self.hostname}")
        if self.lan_ip:
            cidr_part = f"/{self.lan_cidr}" if self.lan_cidr else ""
            iface_part = f" ({self.lan_iface})" if self.lan_iface else ""
            parts.append(f"LAN Dati: {self.lan_ip}{cidr_part}{iface_part}")
        if self.voce_lan_ip:
            parts.append(f"LAN Voce: {self.voce_lan_ip}")
        if self.wifi_ssid:
            parts.append(f"Wi-Fi ({self.wifi_iface or 'wlan0'}): {self.wifi_ssid}")
        if self.ports:
            parts.append(f"Porte: {', '.join(self.ports[:6])}")
        if self.port_forwards:
            parts.append(f"NAT Server: {len(self.port_forwards)} regole")
        return "  •  ".join(parts)


def _detect_vendor(text: str) -> str:
    low = text.lower()
    if 'wifi "wi-fi radio' in low or "ssidname " in low or "saepassphrase " in low or "keypassphrase " in low:
        return "ADB"
    if "add interfaces ifc" in low or "add dhcpserver" in low or "set wlan0" in low or "add napt " in low:
        return "Aethra"
    if "sysname " in low or "interface vlanif" in low or "ip pool " in low or "port link-type" in low:
        return "Huawei"
    if "hostname " in low and ("interface gigabitethernet" in low or "interface vlan" in low or "ip dhcp pool" in low):
        return "Cisco"
    return "Generico"


def _fill_network_info(summary: FullConfigSummary, ip_val: str, mask_or_cidr: str) -> None:
    mask, cidr = normalize_mask_and_cidr(mask_or_cidr)
    summary.lan_ip = ip_val
    summary.lan_mask = mask
    summary.lan_cidr = cidr
    if cidr:
        try:
            net = ipaddress.IPv4Interface(f"{ip_val}/{cidr}").network
            summary.lan_network = str(net.network_address)
            summary.lan_wildcard = str(net.hostmask)
        except ValueError:
            pass


def analyze_full_config(text: str) -> FullConfigSummary:
    """Estrae automaticamente i parametri principali modificabili da una configurazione completa."""
    summary = FullConfigSummary(vendor=_detect_vendor(text))
    lines = text.splitlines()

    # Hostname
    for pat in (
        r"^set\s+system\s+name\s+(\S+)",
        r"^sysname\s+(\S+)",
        r"^hostname\s+(\S+)",
    ):
        m = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if m:
            summary.hostname = m.group(1)
            break

    if summary.vendor == "Aethra":
        m_lan = re.search(
            r"^set\s+interfaces\s+(lan_dati|vlan\d+)\s+ip\s+address\s+(\d+\.\d+\.\d+\.\d+)/(\d{1,2})",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if m_lan:
            summary.lan_iface = m_lan.group(1)
            _fill_network_info(summary, m_lan.group(2), m_lan.group(3))

        m_voce = re.search(
            r"^set\s+interfaces\s+lan_voce\s+ip\s+address\s+(\d+\.\d+\.\d+\.\d+/\d{1,2})",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if m_voce:
            summary.voce_lan_ip = m_voce.group(1)

        m_dns = re.search(
            r"^set\s+dhcpserver\s+lan_dati\s+dns1\s+(\d+\.\d+\.\d+\.\d+)",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if m_dns:
            summary.dhcp_dns = m_dns.group(1)

        m_wifi = re.search(r"^set\s+(wlan\d+)\s+ssid\s+(.+)$", text, re.IGNORECASE | re.MULTILINE)
        if m_wifi:
            summary.wifi_iface = m_wifi.group(1)
            summary.wifi_ssid = m_wifi.group(2).strip().strip('"')
        if "{--aepwd--}" in text:
            summary.wifi_has_encrypted_key = True

        for pm in re.finditer(r"^set\s+(eth\d+-\d+)\s+native-vid\s+(\d+)", text, re.IGNORECASE | re.MULTILINE):
            summary.ports.append(f"{pm.group(1)}:V{pm.group(2)}")

        for nfm in re.finditer(
            r"^add\s+napt\s+\S+\s+PROXY-INOUT\s+(\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s+(\w+)",
            text,
            re.IGNORECASE | re.MULTILINE,
        ):
            summary.port_forwards.append(f"{nfm.group(4).upper()} {nfm.group(1)}->{nfm.group(2)}:{nfm.group(3)}")

    elif summary.vendor == "Huawei":
        # Scansiona blocchi interface Vlanif30 / Vlanif1 / Vlanif20 e porte GigabitEthernet
        cur_iface = ""
        cur_port_mode = ""
        cur_port_vlan = ""
        lan_candidates: list[tuple[str, str, str]] = []

        def _flush_port() -> None:
            nonlocal cur_iface, cur_port_mode, cur_port_vlan
            if cur_iface and cur_port_vlan:
                short_p = cur_iface.replace("GigabitEthernet", "Gi").replace("Ethernet", "Eth")
                tag = "T" if cur_port_mode == "trunk" else "V"
                summary.ports.append(f"{short_p}:{tag}{cur_port_vlan}")
            cur_port_mode = ""
            cur_port_vlan = ""

        for line in lines:
            st = line.strip()
            low = st.lower()
            if not line.startswith((" ", "\t")) and st:
                _flush_port()
                if low.startswith("interface "):
                    cur_iface = st.split(maxsplit=1)[1].strip()
                else:
                    cur_iface = ""
                continue

            if cur_iface.lower().startswith("vlanif"):
                m_ip = re.match(r"ip\s+address\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)", st, re.IGNORECASE)
                if m_ip:
                    if cur_iface.lower() == "vlanif20":
                        summary.voce_lan_ip = f"{m_ip.group(1)}/{normalize_mask_and_cidr(m_ip.group(2))[1]}"
                    else:
                        lan_candidates.append((cur_iface, m_ip.group(1), m_ip.group(2)))
            elif cur_iface:
                if "port link-type trunk" in low:
                    cur_port_mode = "trunk"
                elif "port link-type access" in low:
                    cur_port_mode = "access"
                m_dv = re.match(r"port\s+default\s+vlan\s+(\d+)", st, re.IGNORECASE)
                if m_dv:
                    cur_port_vlan = m_dv.group(1)
                m_pf = re.match(
                    r"nat\s+server\s+protocol\s+(\w+)\s+global\s+\S+\s+(\d+)\s+inside\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)",
                    st,
                    re.IGNORECASE,
                )
                if m_pf:
                    summary.port_forwards.append(f"{m_pf.group(1).upper()} {m_pf.group(2)}->{m_pf.group(3)}:{m_pf.group(4)}")
        _flush_port()

        if lan_candidates:
            # Preferisce Vlanif30 (Dati) se presente
            preferred = [c for c in lan_candidates if c[0].lower() == "vlanif30"] or lan_candidates
            summary.lan_iface = preferred[0][0]
            _fill_network_info(summary, preferred[0][1], preferred[0][2])

        # DNS pool_dati
        m_pool = re.search(r"ip\s+pool\s+pool_dati[\s\S]{0,250}?dns-list\s+(\d+\.\d+\.\d+\.\d+)", text, re.IGNORECASE)
        if m_pool:
            summary.dhcp_dns = m_pool.group(1)

        m_ssid = re.search(r"^\s*ssid\s+(.+)$", text, re.IGNORECASE | re.MULTILINE)
        if m_ssid:
            summary.wifi_iface = "Wlan-Radio0/0/0"
            summary.wifi_ssid = m_ssid.group(1).strip()

    elif summary.vendor == "ADB":
        m_lan = re.search(
            r"interface\s+(Bridge\d+|br\d+|lan\S*|Vlan\d+)[\s\S]{0,220}?ip\s+address\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)",
            text,
            re.IGNORECASE,
        )
        if m_lan:
            summary.lan_iface = m_lan.group(1)
            _fill_network_info(summary, m_lan.group(2), m_lan.group(3))

        m_radio = re.search(r'^\s*wifi\s+"([^"]+)"', text, re.IGNORECASE | re.MULTILINE)
        m_slot = re.search(r"^\s*ssid\s+(SSID\d+)\b", text, re.IGNORECASE | re.MULTILINE)
        m_ssid = re.search(r"^\s*ssidName\s+(.+)$", text, re.IGNORECASE | re.MULTILINE)
        if m_ssid:
            radio_lbl = m_radio.group(1) if m_radio else "Wi-Fi Radio 1"
            slot_lbl = m_slot.group(1) if m_slot else "SSID1"
            summary.wifi_iface = f"{radio_lbl}/{slot_lbl}"
            summary.wifi_ssid = m_ssid.group(1).strip().strip('"')

    else:
        # Cisco / Generico
        m_lan = re.search(
            r"interface\s+(Vlan\d+|GigabitEthernet[\d/]+)[\s\S]{0,220}?ip\s+address\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)",
            text,
            re.IGNORECASE,
        )
        if m_lan:
            summary.lan_iface = m_lan.group(1)
            _fill_network_info(summary, m_lan.group(2), m_lan.group(3))

        m_ssid = re.search(r"^dot11\s+ssid\s+(.+)$", text, re.IGNORECASE | re.MULTILINE)
        if m_ssid:
            summary.wifi_iface = "Dot11Radio0"
            summary.wifi_ssid = m_ssid.group(1).strip()

    return summary


def apply_full_config_edits(
    text: str,
    new_hostname: str = "",
    new_lan_ip: str = "",
    new_lan_mask_or_cidr: str = "",
    new_dhcp_dns: str = "",
    new_wifi_ssid: str = "",
    new_wifi_password: str = "",
    update_dhcp: bool = True,
    update_nat: bool = True,
) -> str:
    """Applica modifiche coordinate (LAN + DHCP + NAT/ACL, Wi-Fi, Hostname) a una configurazione completa."""
    summary = analyze_full_config(text)
    result = text

    host_clean = new_hostname.strip()
    if host_clean:
        if summary.vendor == "Aethra":
            result = re.sub(
                r"^(set\s+system\s+name\s+)\S+",
                rf"\g<1>{host_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        elif summary.vendor == "Huawei":
            result = re.sub(
                r"^(sysname\s+)\S+",
                rf"\g<1>{host_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        else:
            result = re.sub(
                r"^(hostname\s+)\S+",
                rf"\g<1>{host_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )

    # Cambio IP LAN coordinato (Interfaccia + DHCP + NAT/ACL)
    lan_ip_clean = new_lan_ip.strip()
    if lan_ip_clean:
        mask_input = new_lan_mask_or_cidr.strip() or summary.lan_mask or summary.lan_cidr or "255.255.255.0"
        new_mask, new_cidr = normalize_mask_and_cidr(mask_input)
        if not new_cidr:
            new_mask, new_cidr = "255.255.255.0", "24"
        iface = ipaddress.IPv4Interface(f"{lan_ip_clean}/{new_cidr}")
        new_net = str(iface.network.network_address)
        new_wild = str(iface.network.hostmask)
        hosts = list(iface.network.hosts())
        new_start = str(hosts[1]) if len(hosts) > 2 and str(hosts[0]) == lan_ip_clean else str(hosts[0] if hosts else lan_ip_clean)
        new_end = str(hosts[-2]) if len(hosts) > 2 and str(hosts[-1]) == lan_ip_clean else str(hosts[-1] if hosts else lan_ip_clean)

        if summary.vendor == "Aethra":
            lan_if = re.escape(summary.lan_iface or "lan_dati")
            result = re.sub(
                rf"^(set\s+interfaces\s+{lan_if}\s+ip\s+address\s+)\d+\.\d+\.\d+\.\d+/\d{{1,2}}",
                rf"\g<1>{lan_ip_clean}/{new_cidr}",
                result,
                flags=re.IGNORECASE | re.MULTILINE,
            )
            if update_dhcp:
                result = re.sub(
                    rf"^(set\s+dhcpserver\s+{lan_if}\s+startaddress\s+)\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{new_start}",
                    result,
                    flags=re.IGNORECASE | re.MULTILINE,
                )
                result = re.sub(
                    rf"^(set\s+dhcpserver\s+{lan_if}\s+endaddress\s+)\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{new_end}",
                    result,
                    flags=re.IGNORECASE | re.MULTILINE,
                )
                result = re.sub(
                    rf"^(set\s+dhcpserver\s+{lan_if}\s+netmask\s+)\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{new_mask}",
                    result,
                    flags=re.IGNORECASE | re.MULTILINE,
                )
                result = re.sub(
                    rf"^(set\s+dhcpserver\s+{lan_if}\s+defaultrouter\s+)\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{lan_ip_clean}",
                    result,
                    flags=re.IGNORECASE | re.MULTILINE,
                )
            if update_nat and summary.lan_network:
                old_net_esc = re.escape(summary.lan_network)
                result = re.sub(
                    rf"^(add\s+classifier-map\s+NAT_DATI\s+\d+\s+permit\s+anyprot\s+){old_net_esc}\s+\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{new_net} {new_wild}",
                    result,
                    flags=re.IGNORECASE | re.MULTILINE,
                )
                result = re.sub(
                    rf"^(add\s+napt\s+\S+\s+MAP\s+){old_net_esc}\s+\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{new_net} {new_mask}",
                    result,
                    flags=re.IGNORECASE | re.MULTILINE,
                )

        elif summary.vendor == "Huawei":
            lan_if = re.escape(summary.lan_iface or "Vlanif30")
            # Sostituisce l'IP dentro il blocco interface Vlanif30 (o Vlanif1)
            result = re.sub(
                rf"(interface\s+{lan_if}\b[\s\S]{{0,240}}?ip\s+address\s+)\d+\.\d+\.\d+\.\d+\s+\d+\.\d+\.\d+\.\d+",
                rf"\g<1>{lan_ip_clean} {new_mask}",
                result,
                count=1,
                flags=re.IGNORECASE,
            )
            if update_dhcp:
                def _patch_pool(m: re.Match[str]) -> str:
                    blk = m.group(0)
                    blk = re.sub(
                        r"(network\s+)\d+\.\d+\.\d+\.\d+(\s+mask\s+)\d+\.\d+\.\d+\.\d+",
                        rf"\g<1>{new_net}\g<2>{new_mask}",
                        blk,
                        flags=re.IGNORECASE,
                    )
                    blk = re.sub(
                        r"(gateway-list\s+)\d+\.\d+\.\d+\.\d+",
                        rf"\g<1>{lan_ip_clean}",
                        blk,
                        flags=re.IGNORECASE,
                    )
                    return blk

                result = re.sub(
                    r"ip\s+pool\s+pool_dati\b(?:\r?\n[ \t]+[^\r\n]*)+",
                    _patch_pool,
                    result,
                    flags=re.IGNORECASE,
                )
            if update_nat and summary.lan_network:
                old_net_esc = re.escape(summary.lan_network)

                def _patch_acl2002(m: re.Match[str]) -> str:
                    return re.sub(
                        rf"(permit\s+source\s+){old_net_esc}\s+\d+\.\d+\.\d+\.\d+",
                        rf"\g<1>{new_net} {new_wild}",
                        m.group(0),
                        flags=re.IGNORECASE,
                    )

                result = re.sub(
                    r"acl\s+number\s+2002\b(?:\r?\n[ \t]+[^\r\n]*)+",
                    _patch_acl2002,
                    result,
                    flags=re.IGNORECASE,
                )
                if summary.lan_ip:
                    old_ip_esc = re.escape(summary.lan_ip)

                    def _patch_link_check(m: re.Match[str]) -> str:
                        return re.sub(
                            rf"(permit\s+icmp\s+source\s+){old_ip_esc}\b",
                            rf"\g<1>{lan_ip_clean}",
                            m.group(0),
                            flags=re.IGNORECASE,
                        )

                    result = re.sub(
                        r"acl\s+name\s+DATA_LINK_CHECK\b[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)+",
                        _patch_link_check,
                        result,
                        flags=re.IGNORECASE,
                    )
        else:
            # Cisco / Generico
            if summary.lan_ip:
                result = re.sub(
                    rf"(ip\s+address\s+){re.escape(summary.lan_ip)}\s+\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{lan_ip_clean} {new_mask}",
                    result,
                    count=1,
                    flags=re.IGNORECASE,
                )
            if update_dhcp and summary.lan_network:
                result = re.sub(
                    rf"(network\s+){re.escape(summary.lan_network)}\s+\d+\.\d+\.\d+\.\d+",
                    rf"\g<1>{new_net} {new_mask}",
                    result,
                    flags=re.IGNORECASE,
                )
                if summary.lan_ip:
                    result = re.sub(
                        rf"(default-router\s+){re.escape(summary.lan_ip)}\b",
                        rf"\g<1>{lan_ip_clean}",
                        result,
                        flags=re.IGNORECASE,
                    )

    # DNS DHCP opzionale
    dns_clean = new_dhcp_dns.strip()
    if dns_clean and update_dhcp:
        if summary.vendor == "Aethra":
            lan_if = re.escape(summary.lan_iface or "lan_dati")
            result = re.sub(
                rf"^(set\s+dhcpserver\s+{lan_if}\s+dns1\s+)\d+\.\d+\.\d+\.\d+",
                rf"\g<1>{dns_clean}",
                result,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        elif summary.vendor == "Huawei":
            result = re.sub(
                r"(ip\s+pool\s+pool_dati\b[\s\S]{0,200}?dns-list\s+)\d+\.\d+\.\d+\.\d+",
                rf"\g<1>{dns_clean}",
                result,
                flags=re.IGNORECASE,
            )

    # Wi-Fi SSID e Password
    ssid_clean = new_wifi_ssid.strip()
    wifi_pass_clean = new_wifi_password.strip()
    if ssid_clean:
        if summary.vendor == "Aethra":
            w_if = re.escape(summary.wifi_iface or "wlan0")
            result = re.sub(
                rf"^(set\s+{w_if}\s+ssid\s+).+$",
                rf"\g<1>{ssid_clean}",
                result,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        elif summary.vendor == "Huawei":
            result = re.sub(
                r"^(\s*ssid\s+).+$",
                rf"\g<1>{ssid_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        else:
            result = re.sub(
                r"^(dot11\s+ssid\s+).+$",
                rf"\g<1>{ssid_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )

    if wifi_pass_clean:
        if summary.vendor == "Aethra":
            w_if = re.escape(summary.wifi_iface or "wlan0")
            result = re.sub(
                rf"^(set\s+{w_if}\s+security\s+wpa\s+key-value\s+).+$",
                rf"\g<1>{wifi_pass_clean}",
                result,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        elif summary.vendor == "Huawei":
            result = re.sub(
                r"^(\s*security\s+wpa2\s+psk\s+pass-phrase\s+)\S+",
                rf"\g<1>{wifi_pass_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )
        else:
            result = re.sub(
                r"^(\s*wpa-psk\s+ascii\s+)\S+",
                rf"\g<1>{wifi_pass_clean}",
                result,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE,
            )

    return result
