"""Test per la generazione dei comandi CLI (USB, Wi-Fi, IP LAN, Access/Trunk, placeholder)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.command_builder import (
    CommandBuildError,
    apply_minimal_network_params,
    build_lan_ip_commands,
    build_lan_vlan_commands,
    build_port_forward_commands,
    build_port_mode_commands,
    build_post_operation_reboot_commands,
    build_reset_commands,
    build_tftp_config_commands,
    build_tftp_lan_setup_commands,
    build_usb_config_copy_commands,
    build_usb_config_list_commands,
    build_usb_list_commands,
    build_usb_update_commands,
    build_wifi_commands,
    detect_minimal_network_params,
    extract_placeholders,
    normalize_config_filename_for_profile,
    parse_ipv4_and_mask,
    prepare_config_lines,
    render_placeholders,
    resolve_tftp_config_filename,
)
from app.models import (
    LanIpRequest,
    LanVlanRequest,
    PortForwardRequest,
    PortModeRequest,
    TftpConfigRequest,
    UsbConfigCopyRequest,
    UsbUpdateRequest,
    WifiConfigRequest,
)
from app.profile_manager import ProfileManager
from app.settings_manager import get_builtin_profiles_dir


class TestCommandBuilder(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.pm = ProfileManager(
            builtin_dir=get_builtin_profiles_dir(),
            user_dir=Path(self.tmp_dir.name),
        )
        self.cisco = self.pm.get("cisco_ios")
        self.mikrotik = self.pm.get("mikrotik_routeros")
        self.huawei = self.pm.get("huawei_vrp")
        self.aethra = self.pm.get("aethra_atos")
        self.adb = self.pm.get("adb_router")
        self.generic = self.pm.get("generic_cli")
        assert self.cisco and self.mikrotik and self.huawei and self.aethra and self.adb and self.generic

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_ipv4_mask_and_cidr_parsing(self) -> None:
        ip, mask, cidr, net = parse_ipv4_and_mask("192.168.10.1", "255.255.255.0")
        self.assertEqual((ip, mask, cidr, net), ("192.168.10.1", "255.255.255.0", 24, "192.168.10.0"))

        ip2, mask2, cidr2, net2 = parse_ipv4_and_mask("10.0.5.1", "/16")
        self.assertEqual((ip2, mask2, cidr2, net2), ("10.0.5.1", "255.255.0.0", 16, "10.0.0.0"))

        with self.assertRaises(CommandBuildError):
            parse_ipv4_and_mask("999.1.1.1", "255.255.255.0")

    def test_usb_update_commands_cisco_and_huawei(self) -> None:
        list_cmds = build_usb_list_commands(self.cisco, "usbflash0:")
        self.assertEqual(list_cmds, ["dir usbflash0:"])

        cmds = build_usb_update_commands(
            self.cisco,
            UsbUpdateRequest(
                usb_path="usbflash0:",
                firmware_file="c1100-universalk9.bin",
                mode="copy_and_boot",
                include_reload=True,
            ),
        )
        self.assertIn("copy usbflash0:c1100-universalk9.bin flash:c1100-universalk9.bin", cmds)
        self.assertIn("boot system flash:c1100-universalk9.bin", cmds)
        self.assertIn("reload", cmds)

        huawei_direct = build_usb_update_commands(
            self.huawei,
            UsbUpdateRequest(
                usb_path="usb0:/",
                firmware_file="ar2200.cc",
                mode="direct",
                include_reload=False,
            ),
        )
        self.assertIn("startup system-software usb0:/ar2200.cc", huawei_direct)

    def test_usb_full_config_copy_per_vendor(self) -> None:
        # Huawei: copy usb0:/ -> flash:/ + startup saved-configuration + reboot fast
        self.assertEqual(build_usb_config_list_commands(self.huawei, "usb0:/"), ["dir usb0:/"])
        hw_cmds = build_usb_config_copy_commands(
            self.huawei,
            UsbConfigCopyRequest(usb_path="usb0:/", config_file="13143700.cfg", mode="startup", include_reload=True),
        )
        self.assertIn("copy usb0:/13143700.cfg flash:/13143700.cfg", hw_cmds)
        self.assertIn("startup saved-configuration flash:/13143700.cfg", hw_cmds)
        self.assertEqual(hw_cmds[-1:], ["reboot fast"])

        # Aethra: download from-disk f:cliente.usr userconf + restart no-save-conf
        ae_cmds = build_usb_config_copy_commands(
            self.aethra,
            UsbConfigCopyRequest(usb_path="f:", config_file="cliente.usr", mode="startup", include_reload=True),
        )
        self.assertIn("download from-disk f:cliente.usr userconf", ae_cmds)
        self.assertIn("restart no-save-conf", ae_cmds)

        ae_direct = build_usb_config_copy_commands(
            self.aethra,
            UsbConfigCopyRequest(usb_path="f:", config_file="cliente.cfg", mode="direct", include_reload=True),
        )
        self.assertIn("download from-disk f:cliente.cfg defaultconf", ae_direct)
        self.assertIn("restart restore-default-conf", ae_direct)

        # Cisco: startup-config vs running-config
        ci_startup = build_usb_config_copy_commands(
            self.cisco,
            UsbConfigCopyRequest(usb_path="usbflash0:", config_file="cpe.cfg", mode="startup", include_reload=True),
        )
        self.assertIn("copy usbflash0:cpe.cfg nvram:startup-config", ci_startup)
        self.assertIn("reload", ci_startup)

        ci_running = build_usb_config_copy_commands(
            self.cisco,
            UsbConfigCopyRequest(usb_path="usbflash0:", config_file="cpe.cfg", mode="direct", include_reload=False),
        )
        self.assertIn("copy usbflash0:cpe.cfg system:running-config", ci_running)
        self.assertIn("write memory", ci_running)

        # ADB e MikroTik
        adb_cmds = build_usb_config_copy_commands(
            self.adb,
            UsbConfigCopyRequest(usb_path="/mnt/usb/", config_file="adb.cfg", mode="startup"),
        )
        self.assertIn("configuration load /mnt/usb/adb.cfg", adb_cmds)

        mt_cmds = build_usb_config_copy_commands(
            self.mikrotik,
            UsbConfigCopyRequest(usb_path="usb1/", config_file="sede.rsc", mode="startup"),
        )
        self.assertIn("/import file-name=usb1/sede.rsc", mt_cmds)

    def test_huawei_txt_auto_rename_and_tftp_full_config_per_vendor(self) -> None:
        # Normalizzazione nome file: .txt -> .cfg solo su Huawei (case-insensitive)
        self.assertEqual(normalize_config_filename_for_profile(self.huawei, "13143700.txt"), "13143700.cfg")
        self.assertEqual(normalize_config_filename_for_profile(self.huawei, "CLIENTE.TXT"), "CLIENTE.cfg")
        self.assertEqual(normalize_config_filename_for_profile(self.huawei, "vrpcfg.cfg"), "vrpcfg.cfg")
        self.assertEqual(normalize_config_filename_for_profile(self.cisco, "cliente.txt"), "cliente.txt")
        self.assertEqual(normalize_config_filename_for_profile(self.aethra, "cliente.txt"), "cliente.txt")
        self.assertEqual(
            resolve_tftp_config_filename(self.huawei, "/tmp/617 FTTH 1.txt"),
            "617_FTTH_1.cfg",
        )

        # USB Huawei con file .txt: copia in flash rinominando in .cfg e in direct esegue rename
        hw_usb_txt = build_usb_config_copy_commands(
            self.huawei,
            UsbConfigCopyRequest(usb_path="usb0:/", config_file="13143700.txt", mode="startup", include_reload=False),
        )
        self.assertIn("copy usb0:/13143700.txt flash:/13143700.cfg", hw_usb_txt)
        self.assertIn("startup saved-configuration flash:/13143700.cfg", hw_usb_txt)

        hw_usb_direct_txt = build_usb_config_copy_commands(
            self.huawei,
            UsbConfigCopyRequest(usb_path="usb0:/", config_file="13143700.txt", mode="direct", include_reload=False),
        )
        self.assertEqual(hw_usb_direct_txt[0], "rename usb0:/13143700.txt usb0:/13143700.cfg")
        self.assertIn("startup saved-configuration usb0:/13143700.cfg", hw_usb_direct_txt)

        # TFTP Config Completa su Huawei con file .txt -> rinominato in .cfg
        hw_tftp = build_tftp_config_commands(
            self.huawei,
            TftpConfigRequest(pc_ip="192.168.1.2", config_file="C:\\configs\\cliente.txt", mode="startup", include_reload=True),
        )
        self.assertEqual(
            hw_tftp,
            [
                "tftp 192.168.1.2 get cliente.cfg",
                "startup saved-configuration cliente.cfg",
                "display startup",
                "reboot fast",
            ],
        )

        # TFTP Config Completa su Cisco (startup vs direct)
        ci_tftp_startup = build_tftp_config_commands(
            self.cisco,
            TftpConfigRequest(pc_ip="192.168.1.2", config_file="cpe.txt", mode="startup", include_reload=False),
        )
        self.assertIn("copy tftp://192.168.1.2/cpe.txt nvram:startup-config", ci_tftp_startup)

        ci_tftp_direct = build_tftp_config_commands(
            self.cisco,
            TftpConfigRequest(pc_ip="192.168.1.2", config_file="cpe.txt", mode="direct", include_reload=False),
        )
        self.assertIn("copy tftp://192.168.1.2/cpe.txt system:running-config", ci_tftp_direct)
        self.assertIn("write memory", ci_tftp_direct)

        # TFTP Config Completa su Aethra (userconf vs defaultconf)
        ae_tftp_user = build_tftp_config_commands(
            self.aethra,
            TftpConfigRequest(pc_ip="192.168.1.2", config_file="cliente.usr", mode="startup", include_reload=True),
        )
        self.assertIn("download tftp cliente.usr 192.168.1.2 userconf", ae_tftp_user)
        self.assertIn("restart no-save-conf", ae_tftp_user)

        ae_tftp_def = build_tftp_config_commands(
            self.aethra,
            TftpConfigRequest(pc_ip="192.168.1.2", config_file="cliente.txt", mode="direct", include_reload=True),
        )
        self.assertIn("download tftp cliente.txt 192.168.1.2 defaultconf", ae_tftp_def)
        self.assertIn("restart restore-default-conf", ae_tftp_def)
        self.assertEqual(
            build_post_operation_reboot_commands(self.aethra, "tftp_config_direct"),
            ["restart restore-default-conf"],
        )

        # TFTP Config Completa su ADB e Generico
        adb_tftp = build_tftp_config_commands(
            self.adb,
            TftpConfigRequest(pc_ip="192.168.1.10", config_file="adb.cfg", mode="startup"),
        )
        self.assertIn("loadConfigScript tftp://192.168.1.10/adb.cfg", adb_tftp)

        gen_tftp = build_tftp_config_commands(
            self.generic,
            TftpConfigRequest(pc_ip="192.168.1.10", config_file="router.cfg", mode="startup"),
        )
        self.assertIn("copy tftp://192.168.1.10/router.cfg startup-config", gen_tftp)

    def test_factory_reset_and_reboot_commands_per_vendor(self) -> None:
        self.assertEqual(
            build_reset_commands(self.huawei, "factory"),
            ["reset saved-configuration", "Y", "reboot fast"],
        )
        self.assertEqual(build_reset_commands(self.huawei, "reboot"), ["reboot fast"])
        self.assertEqual(build_post_operation_reboot_commands(self.huawei, "usb_firmware"), ["reboot fast"])
        self.assertEqual(build_post_operation_reboot_commands(self.huawei, "tftp_config"), ["reboot fast"])
        self.assertEqual(build_post_operation_reboot_commands(self.huawei, "config"), ["reboot fast"])
        self.assertIn("restart restore-default-conf", build_reset_commands(self.aethra, "factory"))
        self.assertEqual(build_post_operation_reboot_commands(self.aethra, "usb_config"), ["restart no-save-conf"])
        self.assertEqual(
            build_post_operation_reboot_commands(self.aethra, "usb_config_direct"),
            ["restart restore-default-conf"],
        )
        self.assertIn("write erase", build_reset_commands(self.cisco, "factory"))
        self.assertIn("reload", build_reset_commands(self.cisco, "reboot"))
        self.assertEqual(build_post_operation_reboot_commands(self.cisco, "tftp_firmware"), ["reload", ""])
        self.assertTrue(any("reset-configuration" in c for c in build_reset_commands(self.mikrotik, "factory")))
        self.assertEqual(build_reset_commands(self.adb, "reboot"), ["system", "reboot"])
        self.assertEqual(build_reset_commands(self.adb, "factory"), ["system", "restore defaultSettings"])

    def test_tftp_temporary_lan_dhcp_setup_for_huawei_cisco_aethra(self) -> None:
        hw = build_tftp_lan_setup_commands(self.huawei, router_ip="192.168.1.1", mask_or_cidr="/24", enable_dhcp=True)
        self.assertIn("dhcp enable", hw)
        self.assertIn("interface GigabitEthernet0/0/0", hw)
        self.assertIn("ip address 192.168.1.1 255.255.255.0", hw)
        self.assertIn("dhcp select interface", hw)

        ci = build_tftp_lan_setup_commands(self.cisco, router_ip="192.168.1.1", mask_or_cidr="/24", enable_dhcp=True)
        self.assertIn("service dhcp", ci)
        self.assertIn("ip dhcp pool TFTP_TEMP", ci)
        self.assertIn("ip tftp source-interface GigabitEthernet0/0/0", ci)

        ae = build_tftp_lan_setup_commands(self.aethra, router_ip="192.168.1.1", mask_or_cidr="/24", enable_dhcp=True)
        self.assertIn("set interfaces eth0 ip address 192.168.1.1/24", ae)
        self.assertIn("add dhcpserver IFC eth0", ae)
        self.assertIn("set dhcpserver eth0 startaddress 192.168.1.2", ae)
        self.assertIn("set dhcpserver eth0 defaultrouter 192.168.1.1", ae)

    def test_lan_ip_change_across_vendors(self) -> None:
        req = LanIpRequest(
            interface="Vlan1",
            ip_address="192.168.50.1",
            subnet_mask="/24",
            configure_dhcp=True,
            dns_server="1.1.1.1",
            save_after=True,
        )
        cisco_cmds = build_lan_ip_commands(self.cisco, req)
        self.assertIn("ip address 192.168.50.1 255.255.255.0", cisco_cmds)
        self.assertIn("network 192.168.50.0 255.255.255.0", cisco_cmds)
        self.assertIn("write memory", cisco_cmds)

        mt_req = LanIpRequest(interface="bridge", ip_address="192.168.88.1", subnet_mask="255.255.255.0", save_after=False)
        mt_cmds = build_lan_ip_commands(self.mikrotik, mt_req)
        self.assertTrue(any("192.168.88.1/24" in c for c in mt_cmds))

    def test_port_access_and_trunk_commands(self) -> None:
        access_cmds = build_port_mode_commands(
            self.cisco,
            PortModeRequest(
                interface="GigabitEthernet0/1",
                mode="access",
                description="Postazione Reception",
                access_vlan="20",
                voice_vlan="30",
                admin_up=True,
                save_after=True,
            ),
        )
        self.assertIn("switchport mode access", access_cmds)
        self.assertIn("switchport access vlan 20", access_cmds)
        self.assertIn("switchport voice vlan 30", access_cmds)
        self.assertIn("no shutdown", access_cmds)

        trunk_cmds = build_port_mode_commands(
            self.huawei,
            PortModeRequest(
                interface="GigabitEthernet0/0/24",
                mode="trunk",
                description="Uplink Core",
                native_vlan="10",
                allowed_vlans="10,20,30",
                admin_up=False,
                save_after=False,
            ),
        )
        self.assertIn("port link-type trunk", trunk_cmds)
        self.assertIn("port trunk pvid vlan 10", trunk_cmds)
        self.assertIn("port trunk allow-pass vlan 10 20 30", trunk_cmds)
        self.assertIn("shutdown", trunk_cmds)

    def test_wifi_add_and_modify(self) -> None:
        add_cmds = build_wifi_commands(
            self.cisco,
            WifiConfigRequest(
                action="add",
                radio_interface="Dot11Radio0",
                ssid="Azienda-WiFi",
                password="PasswordSicura123",
                vlan_id="40",
                enabled=True,
                save_after=True,
            ),
        )
        self.assertIn("dot11 ssid Azienda-WiFi", add_cmds)
        self.assertIn("wpa-psk ascii PasswordSicura123", add_cmds)
        self.assertIn("vlan 40", add_cmds)

        with self.assertRaises(CommandBuildError):
            build_wifi_commands(
                self.cisco,
                WifiConfigRequest(action="add", ssid="Test", password="short"),
            )

    def test_aethra_and_adb_profiles(self) -> None:
        aethra_usb = build_usb_update_commands(
            self.aethra,
            UsbUpdateRequest(usb_path="f:", firmware_file="bg8544e_7_2_12.atosnt.p", mode="copy_and_boot", include_reload=True),
        )
        self.assertIn("download from-disk f:bg8544e_7_2_12.atosnt.p package", aethra_usb)
        self.assertIn("restart no-save-conf", aethra_usb)

        # Huawei .pat patch rilevata automaticamente
        hw_patch = build_usb_update_commands(
            self.huawei,
            UsbUpdateRequest(usb_path="usb0:/", firmware_file="AR610_V300R022SPH281.pat", mode="copy_and_boot", include_reload=False),
        )
        self.assertIn("startup patch AR610_V300R022SPH281.pat", hw_patch)
        self.assertIn("patch load AR610_V300R022SPH281.pat all run", hw_patch)

        aethra_wifi = build_wifi_commands(
            self.aethra,
            WifiConfigRequest(
                action="add",
                radio_interface="wlan0",
                ssid="Ufficio-Aethra",
                password="Password1234",
                vlan_id="10",
            ),
        )
        self.assertIn("set wlan0 ssid Ufficio-Aethra", aethra_wifi)
        self.assertIn("set wlan0 security wpa key-value Password1234", aethra_wifi)
        self.assertIn("save", aethra_wifi)

        # ADB VM B8802 Wi-Fi Dual Band (Radio 1 SSID1 + Radio 2 SSID2)
        adb_dual = build_wifi_commands(
            self.adb,
            WifiConfigRequest(
                action="modify",
                radio_interface="Wi-Fi Radio 1 + 2 | SSID1 + SSID2 (2.4GHz + 5GHz)",
                ssid="ADB-A3174A",
                password="3(mwJD6&fM2qFa?e",
                enabled=True,
                save_after=True,
            ),
        )
        self.assertEqual(adb_dual[:2], ["configure", "interface"])
        self.assertIn('wifi "Wi-Fi Radio 1"', adb_dual)
        self.assertIn("ssid SSID1", adb_dual)
        self.assertIn('wifi "Wi-Fi Radio 2"', adb_dual)
        self.assertIn("ssid SSID2", adb_dual)
        self.assertIn("ssidName ADB-A3174A", adb_dual)
        self.assertIn("mode WPA2-Personal", adb_dual)
        self.assertIn("encryptionMode AES", adb_dual)
        self.assertIn("keyPassphrase 3(mwJD6&fM2qFa?e", adb_dual)
        self.assertIn("saePassphrase 3(mwJD6&fM2qFa?e", adb_dual)
        self.assertEqual(adb_dual[-3:], ["exit", "exit", "configSave"])

        # ADB VM B8802 singolo Guest 5GHz (Radio 2 / SSID4 disabilitato + SSID con spazi)
        adb_guest = build_wifi_commands(
            self.adb,
            WifiConfigRequest(
                action="add",
                radio_interface="Wi-Fi Radio 2 | SSID4 (5GHz Guest)",
                ssid="Ospiti Ufficio",
                password="GuestPass2026",
                enabled=False,
                save_after=False,
            ),
        )
        self.assertEqual(adb_guest[:2], ["configure", "interface"])
        self.assertIn('wifi "Wi-Fi Radio 2"', adb_guest)
        self.assertNotIn('wifi "Wi-Fi Radio 1"', adb_guest)
        self.assertIn("ssid SSID4", adb_guest)
        self.assertIn("disable", adb_guest)
        self.assertIn('ssidName "Ospiti Ufficio"', adb_guest)
        self.assertIn("ssidBcast enable", adb_guest)
        self.assertEqual(adb_guest[-2:], ["exit", "exit"])

    def test_lan_vlan_add_and_port_forward(self) -> None:
        # Nuova VLAN LAN su Huawei (con DHCP, NAT ACL 2002 e porte)
        hw_vlan = build_lan_vlan_commands(
            self.huawei,
            LanVlanRequest(
                vlan_id="40",
                vlan_name="LAN_OSPITI",
                ip_address="192.168.40.1",
                subnet_mask="/24",
                configure_dhcp=True,
                enable_nat=True,
                assign_ports="GigabitEthernet0/0/1, GigabitEthernet0/0/2",
                save_after=True,
            ),
        )
        self.assertIn("vlan 40", hw_vlan)
        self.assertIn("interface Vlanif40", hw_vlan)
        self.assertIn("ip address 192.168.40.1 255.255.255.0", hw_vlan)
        self.assertIn("ip pool pool_vlan40", hw_vlan)
        self.assertIn("rule permit source 192.168.40.0 0.0.0.255", hw_vlan)
        self.assertIn("port default vlan 40", hw_vlan)

        # Nuova VLAN LAN su Aethra (bridge2 + lan_ospiti + eth0-4 + NAT_DATI)
        ae_vlan = build_lan_vlan_commands(
            self.aethra,
            LanVlanRequest(
                vlan_id="40",
                vlan_name="OSPITI",
                ip_address="192.168.40.1",
                subnet_mask="255.255.255.0",
                configure_dhcp=True,
                enable_nat=True,
                assign_ports="eth0-4",
                bridge_id="2",
                save_after=True,
            ),
        )
        self.assertIn("add bridges BRIDGE 2", ae_vlan)
        self.assertIn("set interfaces lan_ospiti ip address 192.168.40.1/24", ae_vlan)
        self.assertIn("set eth0-4 native-vid 40", ae_vlan)
        self.assertIn("add classifier-map NAT_DATI 40 permit anyprot 192.168.40.0 0.0.0.255 any", ae_vlan)

        # Port Forwarding TCP+UDP su Huawei e Aethra
        hw_pf = build_port_forward_commands(
            self.huawei,
            PortForwardRequest(
                protocol="both",
                wan_interface="Ethernet0/0/0.1036",
                public_ip="93.145.149.253",
                external_port="8080",
                internal_ip="192.168.1.150",
                internal_port="8080",
                save_after=False,
            ),
        )
        self.assertIn("nat server protocol tcp global 93.145.149.253 8080 inside 192.168.1.150 8080", hw_pf)
        self.assertIn("nat server protocol udp global 93.145.149.253 8080 inside 192.168.1.150 8080", hw_pf)

        ae_pf = build_port_forward_commands(
            self.aethra,
            PortForwardRequest(
                protocol="tcp",
                wan_interface="vcc2",
                external_port="3389",
                internal_ip="10.100.0.10",
                internal_port="3389",
                save_after=False,
            ),
        )
        self.assertIn("add napt vcc2 PROXY-INOUT 3389 10.100.0.10 3389 tcp", ae_pf)

        adb_lan = build_lan_ip_commands(
            self.adb,
            LanIpRequest(interface="Bridge1", ip_address="192.168.20.1", subnet_mask="255.255.255.0"),
        )
        self.assertIn("bridging", adb_lan)
        self.assertIn("bridge Bridge1", adb_lan)
        self.assertIn("address 192.168.20.1/24", adb_lan)
        self.assertIn("configSave", adb_lan)

        adb_pf = build_port_forward_commands(
            self.adb,
            PortForwardRequest(
                protocol="tcp",
                external_port="8080",
                internal_ip="192.168.1.50",
                internal_port="8080",
                description="DVR",
            ),
        )
        self.assertIn("nat", adb_pf)
        self.assertIn("add portmapping PF_TCP_8080", adb_pf)
        self.assertIn("host new 192.168.1.50", adb_pf)

        adb_trunk = build_port_mode_commands(
            self.adb,
            PortModeRequest(
                interface="Ethernet.Interface1",
                mode="trunk",
                native_vlan="30",
                allowed_vlans="30",
            ),
        )
        self.assertIn("bridging", adb_trunk)
        self.assertIn("vlanID new 30", adb_trunk)
        self.assertIn("untagged disable", adb_trunk)

    def test_placeholders_and_prepare_lines(self) -> None:
        raw = "! Commento\nhostname {{HOSTNAME}}\nip address {{LAN_IP}} {{LAN_MASK}}\n\n# Altro\n"
        self.assertEqual(extract_placeholders(raw), ["HOSTNAME", "LAN_IP", "LAN_MASK"])
        rendered = render_placeholders(raw, {"HOSTNAME": "RTR-MILANO", "LAN_IP": "10.10.1.1"})
        self.assertIn("hostname RTR-MILANO", rendered)
        self.assertIn("{{LAN_MASK}}", rendered)

        lines = prepare_config_lines(
            rendered,
            profile=self.cisco,
            skip_comments=True,
            skip_empty=True,
            wrap_with_config_mode=True,
            save_after=True,
        )
        self.assertEqual(lines[0], "configure terminal")
        self.assertEqual(lines[-2], "end")
        self.assertEqual(lines[-1], "write memory")
        self.assertFalse(any(l.startswith("!") for l in lines))

        # Verifica ADB auto-wrap 'configure' e 'configSave' senza duplicarli se già presenti
        adb_no_cfg = prepare_config_lines(
            "hostname ADB-TEST\ninterface Bridge0\n ip address 192.168.1.1 255.255.255.0\n",
            profile=self.adb,
            wrap_with_config_mode=True,
            save_after=True,
        )
        self.assertEqual(adb_no_cfg[0], "configure")
        self.assertEqual(adb_no_cfg[-1], "configSave")

        adb_with_cfg = prepare_config_lines(
            "configure\nhostname ADB-TEST\nexit\nconfigSave\n",
            profile=self.adb,
            wrap_with_config_mode=True,
            save_after=True,
        )
        self.assertEqual(adb_with_cfg.count("configure"), 1)
        self.assertEqual(adb_with_cfg.count("configSave"), 1)

    def test_minimal_network_params_with_placeholders(self) -> None:
        tpl = (
            "hostname {{HOSTNAME}}\n"
            "interface GigabitEthernet0/0.{{VLAN}}\n"
            " encapsulation dot1Q {{VLAN}}\n"
            " ip address {{IP_CPE}} {{CPE_MASK}}\n"
            "ip route 0.0.0.0 0.0.0.0 {{IP_POP}}\n"
        )
        out = apply_minimal_network_params(
            tpl,
            ip_cpe="10.50.60.2",
            cpe_mask_or_cidr="/30",
            ip_pop="10.50.60.1",
            vlan="835",
            hostname="CPE-ROMA-01",
        )
        self.assertIn("hostname CPE-ROMA-01", out)
        self.assertIn("interface GigabitEthernet0/0.835", out)
        self.assertIn("encapsulation dot1Q 835", out)
        self.assertIn("ip address 10.50.60.2 255.255.255.252", out)
        self.assertIn("ip route 0.0.0.0 0.0.0.0 10.50.60.1", out)

    def test_minimal_network_params_on_raw_config_without_placeholders(self) -> None:
        raw_cisco = (
            "hostname OLD-CPE\n"
            "interface GigabitEthernet0/0.100\n"
            " encapsulation dot1Q 100\n"
            " ip address 10.10.10.2 255.255.255.252\n"
            "ip route 0.0.0.0 0.0.0.0 10.10.10.1\n"
        )
        detected = detect_minimal_network_params(raw_cisco)
        self.assertEqual(detected["ip_cpe"], "10.10.10.2")
        self.assertEqual(detected["cpe_mask"], "255.255.255.252")
        self.assertEqual(detected["cpe_cidr"], "30")
        self.assertEqual(detected["ip_pop"], "10.10.10.1")
        self.assertEqual(detected["vlan"], "100")
        self.assertEqual(detected["hostname"], "OLD-CPE")

        updated = apply_minimal_network_params(
            raw_cisco,
            ip_cpe="172.16.88.6",
            cpe_mask_or_cidr="255.255.255.248",
            ip_pop="172.16.88.1",
            vlan="835",
            hostname="NEW-CPE",
        )
        self.assertIn("hostname NEW-CPE", updated)
        self.assertIn("interface GigabitEthernet0/0.835", updated)
        self.assertIn("encapsulation dot1Q 835", updated)
        self.assertIn("ip address 172.16.88.6 255.255.255.248", updated)
        self.assertIn("ip route 0.0.0.0 0.0.0.0 172.16.88.1", updated)
        self.assertNotIn("10.10.10.2", updated)
        self.assertNotIn("10.10.10.1", updated)

    def test_real_fastweb_and_vodafone_templates(self) -> None:
        from app.command_builder import extract_template_variables
        from app.settings_manager import get_builtin_minime_dir

        minime = get_builtin_minime_dir()

        # 1) Fastweb Huawei GPON (<vlan>, <ip cpe/mask>, <ip pe>)
        fw_gpon = (minime / "Fastweb/TEMPLATE HUAWEI/GPON/minima_Gpon.txt").read_text(encoding="utf-8")
        out_fw = apply_minimal_network_params(
            fw_gpon,
            ip_cpe="10.20.30.2",
            cpe_mask_or_cidr="255.255.255.252",
            ip_pop="10.20.30.1",
            vlan="835",
        )
        self.assertIn("GigabitEthernet0/0/X.835", out_fw)
        self.assertIn("dot1q termination vid 835", out_fw)
        self.assertIn("10.20.30.2/30", out_fw)
        self.assertIn("ip route-static 0.0.0.0 0.0.0.0 10.20.30.1", out_fw)

        # 2) Fastweb Aethra VULA FTTH (deve preservare <empty>!)
        fw_aethra = (minime / "Fastweb/TEMPLATE AETHRA/VULA_FTTH/VULA_FTTH-Aethra.txt").read_text(encoding="utf-8")
        self.assertNotIn("<empty>", extract_template_variables(fw_aethra))
        out_aethra = apply_minimal_network_params(
            fw_aethra,
            ip_cpe="10.99.1.2",
            cpe_mask_or_cidr="/30",
            ip_pop="10.99.1.1",
            vlan="90",
        )
        self.assertIn("802.1QP 90 eth1_dati", out_aethra)
        self.assertIn("ip address 10.99.1.2/30", out_aethra)
        self.assertIn("ip defaultrouter 10.99.1.1", out_aethra)
        self.assertIn("add ip route default 10.99.1.1", out_aethra)
        self.assertIn("system password ADMIN <empty> entity entity", out_aethra)

        # 3) Vodafone Aethra SV6044 FTTH (Dati + Voce, CIDR dopo '/')
        vf_aethra = (minime / "Vodafone/Nuovi Template Aethra/muletto_SV6044_ftth.txt").read_text(encoding="utf-8")
        det_vf = detect_minimal_network_params(vf_aethra)
        self.assertEqual(det_vf["has_voce"], "1")
        out_vf = apply_minimal_network_params(
            vf_aethra,
            ip_cpe="2.42.100.10",
            cpe_mask_or_cidr="255.255.255.128",
            ip_pop="2.42.100.1",
            vlan="1036",
            ip_voce="1.244.10.20",
            voce_mask_or_cidr="255.255.240.0",
            ip_bng_voce="1.244.0.1",
        )
        self.assertIn("set interfaces vcc1 ip address 1.244.10.20/20", out_vf)
        self.assertIn("set interfaces vcc1 ip defaultrouter 1.244.0.1", out_vf)
        self.assertIn("add interfaces IFC eth1 802.1QP 1036 vcc2", out_vf)
        self.assertIn("set interfaces vcc2 ip address 2.42.100.10/25", out_vf)
        self.assertIn("set interfaces vcc2 ip defaultrouter 2.42.100.1", out_vf)

        # 4) Vodafone Huawei 617 FTTH (IP concreti: deve rilevare WAN .1036 e non LAN 192.168.1.1!)
        vf_hw = (minime / "Vodafone/Nuovi Template Huawei/617 FTTH 1.txt").read_text(encoding="utf-8")
        det_hw = detect_minimal_network_params(vf_hw)
        self.assertEqual(det_hw["ip_cpe"], "37.182.253.213")
        self.assertEqual(det_hw["ip_pop"], "37.182.253.129")
        self.assertEqual(det_hw["vlan"], "1036")
        self.assertEqual(det_hw["ip_voce"], "1.11.32.71")
        self.assertEqual(det_hw["ip_bng_voce"], "1.11.32.1")
        out_hw = apply_minimal_network_params(
            vf_hw,
            ip_cpe="37.200.1.50",
            cpe_mask_or_cidr="/25",
            ip_pop="37.200.1.1",
            vlan="1037",
            ip_voce="1.20.30.40",
            voce_mask_or_cidr="/20",
            ip_bng_voce="1.20.16.1",
        )
        self.assertIn("ip address 192.168.1.1 255.255.255.0", out_hw)  # LAN preservata!
        self.assertIn("GigabitEthernet0/0/4.1037", out_hw)
        self.assertIn("dot1q termination vid 1037", out_hw)
        self.assertIn("ip address 37.200.1.50 255.255.255.128", out_hw)
        self.assertIn("ip route-static 0.0.0.0 0.0.0.0 37.200.1.1", out_hw)
        self.assertIn("ip address 1.20.30.40 255.255.240.0", out_hw)
        self.assertIn("ip route-static 91.80.33.0 255.255.255.128 1.20.16.1", out_hw)


if __name__ == "__main__":
    unittest.main()
