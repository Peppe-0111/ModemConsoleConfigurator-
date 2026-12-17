"""Modelli dati per configurazioni seriali/LAN, profili vendor, cloud e moduli rapidi."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class ConnectionSettings:
    mode: str = "serial"  # serial | telnet | ssh
    # Parametri seriali (COM)
    port: str = ""
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"  # N, E, O, M, S
    stopbits: float = 1
    xonxoff: bool = False
    rtscts: bool = False
    timeout: float = 0.2
    line_ending: str = "\r\n"
    line_delay_ms: int = 120
    # Parametri LAN (Telnet / SSH) e Auto-Login Console
    host: str = "192.168.1.1"
    tcp_port: int = 23
    username: str = ""
    password: str = ""
    enable_password: str = ""
    auto_login: bool = True
    device_state_hint: str = "auto"  # auto | configured | factory

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConnectionSettings":
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)


# Alias retrocompatibile
SerialSettings = ConnectionSettings


@dataclass
class DeviceProfile:
    id: str
    name: str
    vendor: str
    description: str = ""
    connection: dict[str, Any] = field(default_factory=dict)
    serial: dict[str, Any] = field(default_factory=dict)
    cli: dict[str, Any] = field(default_factory=dict)
    web_upgrade: dict[str, Any] = field(default_factory=dict)
    templates: dict[str, list[str]] = field(default_factory=dict)
    helpers: dict[str, str] = field(default_factory=dict)
    source_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "vendor": self.vendor,
            "description": self.description,
            "connection": self.connection,
            "serial": self.serial,
            "cli": self.cli,
            "web_upgrade": self.web_upgrade,
            "templates": self.templates,
            "helpers": self.helpers,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], source_path: str = "") -> "DeviceProfile":
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            vendor=str(data.get("vendor", "Generico")),
            description=str(data.get("description", "")),
            connection=dict(data.get("connection", {})),
            serial=dict(data.get("serial", {})),
            cli=dict(data.get("cli", {})),
            web_upgrade=dict(data.get("web_upgrade", {})),
            templates={k: list(v) for k, v in data.get("templates", {}).items()},
            helpers={k: str(v) for k, v in data.get("helpers", {}).items()},
            source_path=source_path,
        )

    def get_serial_settings(self, port: str = "") -> ConnectionSettings:
        merged = {**self.serial, **self.connection}
        settings = ConnectionSettings.from_dict(merged)
        if port:
            settings.port = port
        return settings

    @property
    def default_connection_mode(self) -> str:
        return str(self.connection.get("mode", "serial"))

    @property
    def default_upgrade_method(self) -> str:
        return str(self.web_upgrade.get("default_method", "usb"))


@dataclass
class CloudMinimalConfig:
    id: str
    name: str
    vendor: str
    profile_id: str
    url: str
    version: str = "1.0"
    description: str = ""
    tags: list[str] = field(default_factory=list)
    local_file: str = ""
    operator: str = ""
    category: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CloudMinimalConfig":
        return cls(
            id=str(data.get("id", data.get("name", "config"))),
            name=str(data.get("name", data.get("id", "Configurazione Minima"))),
            vendor=str(data.get("vendor", "Generico")),
            profile_id=str(data.get("profile_id", "")),
            url=str(data.get("url", "")),
            version=str(data.get("version", "1.0")),
            description=str(data.get("description", "")),
            tags=[str(t) for t in data.get("tags", [])],
            local_file=str(data.get("local_file", "")),
            operator=str(data.get("operator", "")),
            category=str(data.get("category", "")),
        )


@dataclass
class UsbUpdateRequest:
    usb_path: str
    firmware_file: str
    mode: str = "copy_and_boot"  # copy_and_boot | direct
    include_reload: bool = False
    custom_command: str = ""


@dataclass
class UsbConfigCopyRequest:
    usb_path: str
    config_file: str
    mode: str = "startup"  # startup (flash/startup/defaultconf) | direct (running/userconf/diretto)
    include_reload: bool = False
    custom_command: str = ""


@dataclass
class TftpConfigRequest:
    pc_ip: str
    config_file: str
    mode: str = "startup"  # startup (flash/startup/userconf) | direct (running/defaultconf)
    include_reload: bool = False
    custom_command: str = ""


@dataclass
class LanIpRequest:
    interface: str
    ip_address: str
    subnet_mask: str  # Accetta sia 255.255.255.0 sia /24 o 24
    configure_dhcp: bool = False
    dhcp_pool_name: str = "LAN_POOL"
    dhcp_exclude_start: str = ""
    dhcp_exclude_end: str = ""
    dns_server: str = "8.8.8.8"
    update_nat: bool = True
    save_after: bool = True


@dataclass
class LanVlanRequest:
    vlan_id: str
    vlan_name: str = "LAN_EXTRA"
    ip_address: str = ""
    subnet_mask: str = "255.255.255.0"
    configure_dhcp: bool = True
    dhcp_start: str = ""
    dhcp_end: str = ""
    dns_server: str = "8.8.8.8"
    enable_nat: bool = True
    assign_ports: str = ""  # es. "eth0-4" oppure "GigabitEthernet0/0/1, GigabitEthernet0/0/2"
    bridge_id: str = "2"  # usato su Aethra (bridge2, bridge3, ...)
    save_after: bool = True


@dataclass
class PortForwardRequest:
    protocol: str = "tcp"  # tcp | udp | both
    wan_interface: str = ""
    public_ip: str = ""
    external_port: str = ""
    internal_ip: str = ""
    internal_port: str = ""
    description: str = "Port Forward"
    save_after: bool = True


@dataclass
class PortModeRequest:
    interface: str
    mode: str = "access"  # access | trunk
    description: str = ""
    access_vlan: str = "10"
    voice_vlan: str = ""
    native_vlan: str = "1"
    allowed_vlans: str = "10,20,30"
    admin_up: bool = True
    save_after: bool = True


@dataclass
class WifiConfigRequest:
    action: str = "add"  # add | modify
    radio_interface: str = "Dot11Radio0"
    ssid: str = ""
    password: str = ""
    vlan_id: str = "10"
    security: str = "WPA2-PSK"
    band: str = "2.4GHz / 5GHz"
    enabled: bool = True
    save_after: bool = True


@dataclass
class AppSettings:
    cloud_source_type: str = "local_folder"  # http_index | local_folder | direct_url
    cloud_url: str = ""
    cloud_local_dir: str = ""
    cloud_auth_type: str = "none"  # none | bearer | basic
    cloud_token: str = ""
    cloud_username: str = ""
    cloud_password: str = ""
    default_profile_id: str = "cisco_ios"
    default_baudrate: int = 9600
    line_delay_ms: int = 120
    log_directory: str = ""
    auto_save_logs: bool = True
    credentials_file: str = ""
    auto_login_enabled: bool = True
    auto_update_enabled: bool = True
    update_github_repo: str = ""
    update_github_token: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppSettings":
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)
