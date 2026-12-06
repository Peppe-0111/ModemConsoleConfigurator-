"""Motore unificato di generazione configurazioni minime (Fastweb / Vodafone) per modello modem, tecnologia e porte."""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.command_builder import CommandBuildError, normalize_mask_and_cidr
from app.settings_manager import get_bundle_root


@dataclass
class TechSpec:
    id: str
    name: str
    fastweb_vlan: str = "90"
    vodafone_vlan: str = "1036"
    media: str = "copper"
    speed: str = "1000"


@dataclass
class ModemModelSpec:
    id: str
    vendor: str
    profile_id: str
    name: str
    hardware_notes: str = ""
    lan_ports: list[str] = field(default_factory=list)
    wan_ports: dict[str, list[str]] = field(default_factory=dict)
    has_combo_wan: bool = False
    dpa_wan_ports: list[str] = field(default_factory=list)
    supports_media_mode: bool = False
    supports_10g_link_mode: bool = False

    def get_wan_ports_for(self, tech_id: str) -> list[str]:
        ports = list(self.wan_ports.get(tech_id, []))
        if not ports:
            # Raccoglie tutte le porte WAN note del modello come fallback
            seen: list[str] = []
            for plist in self.wan_ports.values():
                for p in plist:
                    if p not in seen:
                        seen.append(p)
            return seen
        return ports


@dataclass
class UnifiedMinimalRequest:
    operator: str  # Fastweb | Vodafone
    model_id: str
    tech_id: str
    wan_port: str
    lan_port: str = ""
    ip_cpe: str = ""
    cpe_mask_or_cidr: str = "255.255.255.252"
    ip_pop: str = ""
    vlan: str = ""
    hostname: str = ""
    # Opzioni LAN
    configure_lan: bool = False
    lan_ip: str = "192.168.1.1"
    lan_mask_or_cidr: str = "255.255.255.0"
    # Opzioni Vodafone Voce
    ip_voce: str = ""
    voce_mask_or_cidr: str = "255.255.240.0"
    ip_bng_voce: str = ""
    vlan_voce: str = "1035"
    # Opzioni tecnologia specifiche
    link_speed_mode: str = "auto"  # auto | 1000 | 2500-full | 10G-full
    fastweb_tier: str = "enterprise"  # enterprise (entity) | small (saetta)
    vpi: str = "8"
    vci: str = "35"
    apn: str = "aziende.fastweb.it"
    include_operator_mgmt: bool = True
    save_after: bool = True


def get_unified_minime_path() -> Path:
    return get_bundle_root() / "config" / "minime_unificate.json"


class UnifiedMinimalCatalog:
    """Carica il file unico minime_unificate.json e genera script CLI puliti senza porte 'ethX' generiche."""

    def __init__(self, json_path: Path | None = None) -> None:
        self.json_path = json_path or get_unified_minime_path()
        self.technologies: list[TechSpec] = []
        self.models: list[ModemModelSpec] = []
        self.reload()

    def reload(self) -> None:
        data = json.loads(self.json_path.read_text(encoding="utf-8"))
        self.technologies = [
            TechSpec(
                id=str(t["id"]),
                name=str(t["name"]),
                fastweb_vlan=str(t.get("fastweb_vlan", "90")),
                vodafone_vlan=str(t.get("vodafone_vlan", "1036")),
                media=str(t.get("media", "copper")),
                speed=str(t.get("speed", "1000")),
            )
            for t in data.get("technologies", [])
        ]
        self.models = [
            ModemModelSpec(
                id=str(m["id"]),
                vendor=str(m["vendor"]),
                profile_id=str(m["profile_id"]),
                name=str(m["name"]),
                hardware_notes=str(m.get("hardware_notes", "")),
                lan_ports=list(m.get("lan_ports", [])),
                wan_ports={k: list(v) for k, v in m.get("wan_ports", {}).items()},
                has_combo_wan=bool(m.get("has_combo_wan", False)),
                dpa_wan_ports=list(m.get("dpa_wan_ports", [])),
                supports_media_mode=bool(m.get("supports_media_mode", False)),
                supports_10g_link_mode=bool(m.get("supports_10g_link_mode", False)),
            )
            for m in data.get("models", [])
        ]

    def list_vendors(self) -> list[str]:
        seen: list[str] = []
        for m in self.models:
            if m.vendor not in seen:
                seen.append(m.vendor)
        return seen

    def list_models(self, vendor: str = "") -> list[ModemModelSpec]:
        if not vendor:
            return list(self.models)
        v_low = vendor.strip().lower()
        return [m for m in self.models if m.vendor.lower() == v_low]

    def get_model(self, model_id: str) -> ModemModelSpec | None:
        for m in self.models:
            if m.id == model_id:
                return m
        return None

    def get_tech(self, tech_id: str) -> TechSpec | None:
        for t in self.technologies:
            if t.id == tech_id:
                return t
        return None

    def generate(self, req: UnifiedMinimalRequest) -> list[str]:
        model = self.get_model(req.model_id)
        if model is None:
            raise CommandBuildError(f"Modello modem non trovato nel catalogo: {req.model_id}")
        tech = self.get_tech(req.tech_id)
        if tech is None:
            raise CommandBuildError(f"Tecnologia non trovata nel catalogo: {req.tech_id}")

        wan_port = req.wan_port.strip()
        if not wan_port:
            suggested = model.get_wan_ports_for(tech.id)
            wan_port = suggested[0] if suggested else "eth1"
        lan_port = req.lan_port.strip() or (model.lan_ports[0] if model.lan_ports else "Vlan1")

        op = req.operator.strip() or "Fastweb"
        is_vodafone = op.lower() == "vodafone"

        # Validazione IP CPE / Mask / POP (non obbligatori solo per LTE con IP negoziato)
        is_lte = tech.id == "lte_4g_5g"
        ip_cpe = req.ip_cpe.strip()
        ip_pop = req.ip_pop.strip()
        cpe_mask, cpe_cidr = normalize_mask_and_cidr(req.cpe_mask_or_cidr or "255.255.255.252")
        if not is_lte:
            if not ip_cpe:
                raise CommandBuildError("Inserire l'indirizzo IP CPE (WAN Dati).")
            try:
                ipaddress.IPv4Address(ip_cpe)
            except ValueError as exc:
                raise CommandBuildError(f"IP CPE non valido: {ip_cpe}") from exc
            if not cpe_cidr:
                raise CommandBuildError("Inserire una Subnet Mask o CIDR valida per la WAN CPE (es. 255.255.255.252 o /30).")
            if not ip_pop:
                raise CommandBuildError("Inserire l'indirizzo IP POP / PE (Gateway).")
            try:
                ipaddress.IPv4Address(ip_pop)
            except ValueError as exc:
                raise CommandBuildError(f"IP POP / PE non valido: {ip_pop}") from exc

        vlan = req.vlan.strip() or (tech.vodafone_vlan if is_vodafone else tech.fastweb_vlan)
        vlan_voce = req.vlan_voce.strip() or "1035"
        hostname = req.hostname.strip() or ("muletto" if is_vodafone else "")

        # Voce Vodafone (opzionale)
        ip_voce = req.ip_voce.strip()
        ip_bng_voce = req.ip_bng_voce.strip()
        voce_mask, voce_cidr = normalize_mask_and_cidr(req.voce_mask_or_cidr or "255.255.240.0")
        has_voce = is_vodafone and bool(ip_voce)
        if has_voce:
            try:
                ipaddress.IPv4Address(ip_voce)
            except ValueError as exc:
                raise CommandBuildError(f"IP CPE Voce non valido: {ip_voce}") from exc
            if ip_bng_voce:
                try:
                    ipaddress.IPv4Address(ip_bng_voce)
                except ValueError as exc:
                    raise CommandBuildError(f"IP BNG Voce non valido: {ip_bng_voce}") from exc

        # LAN (opzionale)
        lan_ip = req.lan_ip.strip() or "192.168.1.1"
        lan_mask, lan_cidr = normalize_mask_and_cidr(req.lan_mask_or_cidr or "255.255.255.0")
        lan_net, lan_wild = "192.168.1.0", "0.0.0.255"
        if req.configure_lan:
            try:
                li = ipaddress.IPv4Interface(f"{lan_ip}/{lan_cidr or '24'}")
                lan_net = str(li.network.network_address)
                lan_wild = str(li.network.hostmask)
                lan_mask = str(li.netmask)
                lan_cidr = str(li.network.prefixlen)
            except ValueError as exc:
                raise CommandBuildError(f"IP LAN / Mask non validi: {exc}") from exc

        ctx: dict[str, Any] = {
            "operator": op,
            "is_vodafone": is_vodafone,
            "model": model,
            "tech": tech,
            "wan_port": wan_port,
            "lan_port": lan_port,
            "ip_cpe": ip_cpe,
            "cpe_mask": cpe_mask,
            "cpe_cidr": cpe_cidr,
            "ip_pop": ip_pop,
            "vlan": vlan,
            "hostname": hostname,
            "configure_lan": req.configure_lan,
            "lan_ip": lan_ip,
            "lan_mask": lan_mask,
            "lan_cidr": lan_cidr,
            "lan_net": lan_net,
            "lan_wild": lan_wild,
            "has_voce": has_voce,
            "ip_voce": ip_voce,
            "voce_mask": voce_mask or "255.255.240.0",
            "voce_cidr": voce_cidr or "20",
            "ip_bng_voce": ip_bng_voce,
            "vlan_voce": vlan_voce,
            "link_speed_mode": req.link_speed_mode,
            "fastweb_tier": req.fastweb_tier,
            "vpi": req.vpi.strip() or "8",
            "vci": req.vci.strip() or "35",
            "apn": req.apn.strip() or ("aziende.fastweb.it" if not is_vodafone else "web.omnitel.it"),
            "include_operator_mgmt": req.include_operator_mgmt,
            "save_after": req.save_after,
        }

        vendor = model.vendor.lower()
        if vendor == "huawei":
            return self._build_huawei(ctx)
        if vendor == "aethra":
            return self._build_aethra(ctx)
        if vendor == "cisco":
            return self._build_cisco(ctx)
        if "imola" in vendor or "tiesse" in vendor:
            return self._build_tiesse_imola(ctx)
        return self._build_adb(ctx)

    # ------------------------------------------------------------------ HUAWEI
    def _build_huawei(self, c: dict[str, Any]) -> list[str]:
        model: ModemModelSpec = c["model"]
        tech: TechSpec = c["tech"]
        wan = c["wan_port"]
        op = c["operator"]
        cmds: list[str] = [
            f"# Minima {op} - {model.name} - {tech.name}",
            "system-view",
        ]
        if c["hostname"]:
            cmds.append(f"sysname {c['hostname']}")

        if tech.id == "lte_4g_5g":
            cmds.extend([
                "apn profile DATA-PROFILE",
                f" apn {c['apn']}",
                "quit",
                f"interface {wan}",
                " mode lte auto",
                "quit",
                f"interface {wan}:1",
                f" description Canale 4G {op}",
                " dialer enable-circular",
                " apn-profile DATA-PROFILE",
                " dialer number *98*1#",
                " ip address negotiate",
                " undo shutdown",
                "quit",
            ])
        elif tech.id in ("adsl", "shdsl_atm"):
            cmds.extend([
                f"interface {wan}",
                f" description Collegamento {tech.name} {op}",
                " undo shutdown",
                "quit",
                f"interface {wan}.100",
                f" pvc {c['vpi']}/{c['vci']}",
                f" ip address {c['ip_cpe']} {c['cpe_mask']}",
                "quit",
                f"ip route-static 0.0.0.0 0.0.0.0 {c['ip_pop']}",
            ])
        else:
            # Interfaccia WAN fisica (FTTH/GPON/XGSPON/VULA/ETH/FTTC/EFM)
            cmds.append(f"interface {wan}")
            cmds.append(f" description Collegamento {tech.name} verso {op}")
            if not c["is_vodafone"]:
                cmds.append(" set flow-stat interval 30")
            if model.has_combo_wan and wan.lower().startswith("gigabitethernet"):
                if tech.media == "fiber":
                    cmds.append(" combo-port fiber")
                elif tech.media == "copper":
                    cmds.append(" combo-port copper")
            if tech.id == "ftth_gpon_rj45" and not c["is_vodafone"]:
                cmds.extend([" undo negotiation auto", " duplex full", " speed 1000"])
            elif tech.id == "eth_ngn_sdh" and not c["is_vodafone"]:
                cmds.append(" negotiation auto")
            cmds.extend([" undo shutdown", "quit"])

            # Sub-interfaccia Voce Vodafone (se compilata)
            if c["has_voce"]:
                cmds.extend([
                    f"interface {wan}.{c['vlan_voce']}",
                    " description *** Circuito WAN VOCE ***",
                    f" dot1q termination vid {c['vlan_voce']}",
                    f" ip address {c['ip_voce']} {c['voce_mask']}",
                    " arp broadcast enable",
                    "quit",
                ])

            # Sub-interfaccia Dati
            cmds.extend([
                f"interface {wan}.{c['vlan']}",
                f" description Collegamento WAN Dati {op} (VLAN {c['vlan']})",
                f" dot1q termination vid {c['vlan']}",
                f" ip address {c['ip_cpe']} {c['cpe_mask']}",
                " arp broadcast enable",
            ])
            if not c["is_vodafone"]:
                cmds.extend([" statistic enable inbound", " statistic enable outbound"])
            elif c["configure_lan"]:
                cmds.append(" nat outbound 2002")
            cmds.append("quit")

            # Rotte statiche
            cmds.append(f"ip route-static 0.0.0.0 0.0.0.0 {c['ip_pop']} preference 1")
            if c["has_voce"] and c["ip_bng_voce"]:
                cmds.extend([
                    f"ip route-static 91.80.33.0 255.255.255.128 {c['ip_bng_voce']}",
                    f"ip route-static 91.80.34.0 255.255.255.128 {c['ip_bng_voce']}",
                    f"ip route-static 91.80.37.0 255.255.255.128 {c['ip_bng_voce']}",
                ])

        # LAN opzionale
        if c["configure_lan"]:
            cmds.extend([
                f"interface {c['lan_port']}",
                " description *** LAN DATI CLIENTE ***",
                f" ip address {c['lan_ip']} {c['lan_mask']}",
                " undo shutdown",
                "quit",
                "acl number 2002",
                f" rule 0 permit source {c['lan_net']} {c['lan_wild']}",
                "quit",
            ])

        # Gestione AAA / Management Operatore
        if c["include_operator_mgmt"]:
            if c["is_vodafone"]:
                cmds.extend([
                    "aaa",
                    " local-user ato password irreversible-cipher at0passwd",
                    " local-user ato service-type terminal ssh",
                    " local-user ato privilege level 15",
                    "quit",
                    "acl number 2098",
                    " rule 0 permit source 91.80.33.0 0.0.0.127",
                    " rule 5 permit source 91.80.34.0 0.0.0.127",
                    " rule 10 permit source 91.80.37.0 0.0.0.255",
                    "quit",
                    "ssh server permit interface all",
                    "stelnet server enable",
                    "user-interface vty 0 4",
                    " acl 2098 inbound",
                    " authentication-mode aaa",
                    " protocol inbound ssh",
                    "quit",
                ])
            else:
                cmds.extend([
                    "aaa",
                    " local-user admin password simple admin",
                    " local-user admin service-type http",
                    " local-user original password cipher ready7GO! privilege level 15",
                    " local-user original service-type ftp telnet terminal ssh",
                    "quit",
                    "user-interface vty 0 4",
                    " authentication-mode aaa",
                    " protocol inbound telnet",
                    "quit",
                    f"telnet server permit interface {wan}",
                ])

        cmds.append("return")
        if c["save_after"]:
            cmds.extend(["save", "Y"])
        return cmds

    # ------------------------------------------------------------------ AETHRA
    def _build_aethra(self, c: dict[str, Any]) -> list[str]:
        model: ModemModelSpec = c["model"]
        tech: TechSpec = c["tech"]
        wan = c["wan_port"]
        op = c["operator"]
        wan_alias = "vcc2" if c["is_vodafone"] else f"{wan}_dati"

        cmds: list[str] = [
            f"! Minima {op} - {model.name} - {tech.name}",
            "top",
        ]
        if c["hostname"]:
            cmds.append(f"set system name {c['hostname']}")

        if tech.id == "fttc_vdsl":
            cmds.extend([
                "set xdsl0 mode vdsl2_over_pots",
                "add interfaces IFC ptm0 ptm0",
                f'set interfaces ptm0 description "Connessione VDSL verso {op}"',
            ])
            base_if = "ptm0"
            wan_alias = "vcc2" if c["is_vodafone"] else "ptm_dati"
        elif tech.id == "shdsl_efm":
            cmds.extend([
                "add shdsl0 PHY 0 pair1-2 efm",
                "add interfaces IFC ptm1 efm0",
            ])
            base_if = "ptm1"
            wan_alias = "vcc2" if c["is_vodafone"] else f"efm0.{c['vlan']}"
        elif tech.id in ("adsl", "shdsl_atm"):
            cmds.extend([
                f"add atm0 VCC 0 {c['vpi']} {c['vci']}",
                "add interfaces IFC atm0 vcc0",
                f"set interfaces vcc0 ip address {c['ip_cpe']}/{c['cpe_cidr']}",
                f"set interfaces vcc0 ip defaultrouter {c['ip_pop']}",
                "top",
                f"add ip route 0.0.0.0 0.0.0.0 {c['ip_pop']} 1",
            ])
            base_if = ""
        else:
            # Porte Ethernet / SFP / SFP+ (eth1, eth3, eth4, eth5, eth0-4, ecc.)
            if wan in model.dpa_wan_ports:
                cmds.append(f"set dpa ports {wan} mode wan")
            if model.supports_10g_link_mode:
                if c["link_speed_mode"] in ("10G-full", "2500-full"):
                    cmds.append(f"set {wan} link-mode {c['link_speed_mode']}")
                elif tech.id == "ftth_xgspon_25_10g":
                    cmds.append(f"set {wan} link-mode 10G-full")
            if model.supports_media_mode and wan == "eth1":
                if tech.media == "fiber":
                    cmds.append(f"set {wan} media-mode sfp")
                else:
                    cmds.append(f"set {wan} media-mode cat5")
                    cmds.append(f"set {wan} link-mode auto")
            cmds.extend([
                f"add interfaces IFC {wan} {wan}",
                f'set interfaces {wan} description "Connessione {tech.name} verso {op}"',
            ])
            base_if = wan

        if base_if:
            if c["has_voce"]:
                cmds.extend([
                    f"add interfaces IFC {base_if} 802.1QP {c['vlan_voce']} vcc1",
                    f"set interfaces vcc1 ip address {c['ip_voce']}/{c['voce_cidr']}",
                ])
                if c["ip_bng_voce"]:
                    cmds.append(f"set interfaces vcc1 ip defaultrouter {c['ip_bng_voce']}")

            cmds.extend([
                f"add interfaces IFC {base_if} 802.1QP {c['vlan']} {wan_alias}",
                f'set interfaces {wan_alias} description "WAN Dati {op} (VLAN {c["vlan"]})"',
                f"set interfaces {wan_alias} ip address {c['ip_cpe']}/{c['cpe_cidr']}",
                f"set interfaces {wan_alias} ip defaultrouter {c['ip_pop']}",
            ])
            if not c["is_vodafone"] and tech.id in ("ftth_vula", "ftth_xgspon_25_10g", "fttc_vdsl"):
                cmds.append(f"set interfaces {wan_alias} service-8021q priority 2")
            cmds.extend([
                "top",
                f"add ip route 0.0.0.0 0.0.0.0 {c['ip_pop']} 1",
            ])
            if c["has_voce"] and c["ip_bng_voce"]:
                cmds.extend([
                    f"add ip route 91.80.33.0 255.255.255.128 {c['ip_bng_voce']} 1",
                    f"add ip route 91.80.34.0 255.255.255.128 {c['ip_bng_voce']} 1",
                    f"add ip route 91.80.37.0 255.255.255.128 {c['ip_bng_voce']} 1",
                ])

        # LAN opzionale
        if c["configure_lan"]:
            lan_if = c["lan_port"]
            cmds.extend([
                "top",
                f"set interfaces {lan_if} ip address {c['lan_ip']}/{c['lan_cidr']}",
                f"add classifier-map NAT_DATI 10 permit anyprot {c['lan_net']} {c['lan_wild']} any",
            ])

        # Gestione operatore
        if c["include_operator_mgmt"]:
            cmds.append("top")
            if c["is_vodafone"]:
                cmds.extend([
                    "set system scroll-line 0",
                    "add aaa PROFILE LOCAL",
                    "add aaa RAC-ACCOUNT backup ato atopasswd ADMIN any",
                    "set aaa local account-group backup",
                    "set system aaa-profile LOCAL",
                ])
            else:
                pwd = "saetta" if c["fastweb_tier"] == "small" else "entity"
                cmds.append(f"system password ADMIN <empty> {pwd} {pwd}")

        if c["save_after"]:
            cmds.extend(["top", "save"])
        return cmds

    # ------------------------------------------------------------------ CISCO
    def _build_cisco(self, c: dict[str, Any]) -> list[str]:
        model: ModemModelSpec = c["model"]
        tech: TechSpec = c["tech"]
        wan = c["wan_port"]
        op = c["operator"]
        cmds: list[str] = [
            f"! Minima {op} - {model.name} - {tech.name}",
            "enable",
            "configure terminal",
        ]
        if c["hostname"]:
            cmds.append(f"hostname {c['hostname']}")
        cmds.append("no ip domain-lookup")

        if tech.id == "fttc_vdsl":
            ctrl_slot = "0/3/0" if "0/3/0" in wan else "0/2/0"
            cmds.append(f"controller VDSL {ctrl_slot}")
            cmds.append("exit")

        if tech.id in ("adsl", "shdsl_atm"):
            cmds.extend([
                f"interface {wan}",
                " no ip address",
                " no shutdown",
                "exit",
                f"interface {wan}.{c['vpi']} point-to-point",
                f" pvc {c['vpi']}/{c['vci']}",
                f" ip address {c['ip_cpe']} {c['cpe_mask']}",
                "exit",
            ])
        else:
            cmds.extend([
                f"interface {wan}",
                f" description *** WAN {tech.name} {op} ***",
                " no ip address",
                " no shutdown",
                "exit",
            ])
            if c["has_voce"]:
                cmds.extend([
                    f"interface {wan}.{c['vlan_voce']}",
                    " description *** WAN VOCE ***",
                    f" encapsulation dot1Q {c['vlan_voce']}",
                    f" ip address {c['ip_voce']} {c['voce_mask']}",
                    " no shutdown",
                    "exit",
                ])
            cmds.extend([
                f"interface {wan}.{c['vlan']}",
                f" description *** WAN DATI {op} (VLAN {c['vlan']}) ***",
                f" encapsulation dot1Q {c['vlan']}",
                f" ip address {c['ip_cpe']} {c['cpe_mask']}",
                " no shutdown",
                "exit",
            ])

        cmds.append(f"ip route 0.0.0.0 0.0.0.0 {c['ip_pop']}")
        if c["has_voce"] and c["ip_bng_voce"]:
            cmds.extend([
                f"ip route 91.80.33.0 255.255.255.128 {c['ip_bng_voce']}",
                f"ip route 91.80.34.0 255.255.255.128 {c['ip_bng_voce']}",
                f"ip route 91.80.37.0 255.255.255.128 {c['ip_bng_voce']}",
            ])

        if c["configure_lan"]:
            cmds.extend([
                f"interface {c['lan_port']}",
                " description *** LAN DATI CLIENTE ***",
                f" ip address {c['lan_ip']} {c['lan_mask']}",
                " no shutdown",
                "exit",
            ])

        if c["include_operator_mgmt"] and c["is_vodafone"]:
            cmds.extend([
                "ip domain-name ims.vodafone.it",
                "username ato privilege 15 password atopasswd",
                "access-list 98 permit 91.80.33.0 0.0.0.127",
                "access-list 98 permit 91.80.34.0 0.0.0.127",
                "access-list 98 permit 91.80.37.0 0.0.0.255",
                "line vty 0 4",
                " login local",
                " transport input ssh",
                " access-class 98 in",
                "exit",
            ])

        cmds.append("end")
        if c["save_after"]:
            cmds.append("write memory")
        return cmds

    # ------------------------------------------------------------------ ADB
    def _build_adb(self, c: dict[str, Any]) -> list[str]:
        model: ModemModelSpec = c["model"]
        tech: TechSpec = c["tech"]
        wan = c["wan_port"]
        op = c["operator"]
        cmds: list[str] = [
            f"! Minima {op} - {model.name} - {tech.name}",
            "configure",
        ]
        if c["hostname"]:
            cmds.extend([
                "management",
                "users",
                "user csadmin",
                f"cliPrompt {c['hostname']}",
                "return",
            ])
        cmds.extend([
            f"interface {wan}.{c['vlan']}",
            f" vlan {c['vlan']}",
            f" ip address {c['ip_cpe']} {c['cpe_mask']}",
            "return",
            f"ip route 0.0.0.0 0.0.0.0 {c['ip_pop']}",
        ])
        if c["configure_lan"]:
            lan_bridge = c["lan_port"] if c["lan_port"].lower().startswith("bridge") else "Bridge1"
            cmds.extend([
                "bridging",
                f"bridge {lan_bridge}",
                "ip",
                f"ipv4StaticAddr {lan_bridge}_IP",
                f"address {c['lan_ip']}/{c['lan_cidr']}",
                "enable",
                "return",
            ])
        if c["save_after"]:
            cmds.append("configSave")
        cmds.append("exit")
        return cmds

    # --------------------------------------------------------- TIESSE IMOLA
    def _build_tiesse_imola(self, c: dict[str, Any]) -> list[str]:
        model: ModemModelSpec = c["model"]
        tech: TechSpec = c["tech"]
        wan = c["wan_port"]
        op = c["operator"]
        vlan = c["vlan"]
        host_desc = c["hostname"] or "Accesso_FTTO"
        cmds: list[str] = [
            f"# Minima {op} - {model.name} - {tech.name}",
        ]
        if tech.id == "lte_4g_5g":
            cmds.extend([
                "gprs --poweron",
                "show interface gprs status",
                "show version",
                f"set route net 0.0.0.0 netmask 0.0.0.0 gw {c['ip_pop']}",
            ])
        else:
            if wan.startswith("eth"):
                cmds.extend([
                    f"set {wan} no-ipaddr",
                    f"set {wan} speed auto",
                    f"set {wan} on",
                ])
            cmds.extend([
                f"set vlan add vid {vlan} interface {wan} protocol 802.1q",
                f"set vlan {wan}.{vlan} description {host_desc}",
                f"set vlan {wan}.{vlan} qlen 256",
                f"set vlan {wan}.{vlan} ipaddr {c['ip_cpe']} netmask {c['cpe_mask']}",
                f"set route net 0.0.0.0 netmask 0.0.0.0 gw {c['ip_pop']}",
            ])
        if c["configure_lan"]:
            cmds.extend([
                f"set {c['lan_port']} ipaddr {c['lan_ip']} netmask {c['lan_mask']}",
                f"set {c['lan_port']} on",
            ])
        if c["save_after"]:
            cmds.append("save")
        return cmds
