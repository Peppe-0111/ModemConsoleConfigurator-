"""Test per FullConfigAnalyzer (analisi e modifica coordinata LAN + DHCP + NAT + Wi-Fi)."""

from __future__ import annotations

import unittest

from app.full_config_analyzer import analyze_full_config, apply_full_config_edits


SAMPLE_AETHRA = """top
set system name 0696LUCPE1
set eth0-1 native-vid 20
set eth0-1 switchport on
set eth0-3 native-vid 30
set eth0-3 switchport on
set wlan0 RF-mode b-g-n
set wlan0 ssid HOTEL-BACCO-II
set wlan0 security mode wpa-psk
set wlan0 security wpa version wpa2
set wlan0 security wpa key-value OldSecret123
add interfaces IFC bridge0 lan_dati
set interfaces lan_voce ip address 192.168.2.1/24
set interfaces lan_dati ip address 10.100.0.240/24
add dhcpserver IFC lan_dati
set dhcpserver lan_dati startaddress 10.100.0.1
set dhcpserver lan_dati endaddress 10.100.0.254
set dhcpserver lan_dati netmask 255.255.255.0
set dhcpserver lan_dati defaultrouter 10.100.0.240
set dhcpserver lan_dati dns1 91.80.35.166
add classifier-map NAT_DATI 10 permit anyprot 10.100.0.0 0.0.0.255 any
add napt vcc2 MAP 10.100.0.0 255.255.255.0 93.147.153.24
"""

SAMPLE_HUAWEI = """sysname 13143700_CPE
acl number 2002
    rule 0 permit source 192.168.1.0 0.0.0.255
acl name DATA_LINK_CHECK 3151
    rule 10 permit icmp source 192.168.1.1 0 destination 2.42.217.129 0
ip pool pool_dati
    network 192.168.1.0 mask 255.255.255.0
    gateway-list 192.168.1.1
    dns-list 91.80.35.166 91.80.35.134
interface Vlanif20
    ip address 192.168.2.1 255.255.255.0
interface Vlanif30
    description *** VLAN TRAFFICO DATI ***
    ip address 192.168.1.1 255.255.255.0
    dhcp select global
interface GigabitEthernet0/0/0
    port link-type access
    port default vlan 30
interface Ethernet0/0/0.1036
    nat server protocol tcp global 93.145.149.253 8080 inside 192.168.1.150 8080
"""


class TestFullConfigAnalyzer(unittest.TestCase):
    def test_aethra_analyze_and_coordinated_edit(self) -> None:
        s = analyze_full_config(SAMPLE_AETHRA)
        self.assertEqual(s.vendor, "Aethra")
        self.assertEqual(s.hostname, "0696LUCPE1")
        self.assertEqual(s.lan_ip, "10.100.0.240")
        self.assertEqual(s.lan_cidr, "24")
        self.assertEqual(s.wifi_ssid, "HOTEL-BACCO-II")
        self.assertIn("eth0-3:V30", s.ports)

        edited = apply_full_config_edits(
            SAMPLE_AETHRA,
            new_hostname="CPE-CLIENTE-NEW",
            new_lan_ip="192.168.50.1",
            new_lan_mask_or_cidr="/24",
            new_dhcp_dns="8.8.8.8",
            new_wifi_ssid="UfficioWiFi",
            new_wifi_password="NuovaPassword2026",
        )
        self.assertIn("set system name CPE-CLIENTE-NEW", edited)
        self.assertIn("set interfaces lan_dati ip address 192.168.50.1/24", edited)
        self.assertIn("set dhcpserver lan_dati defaultrouter 192.168.50.1", edited)
        self.assertIn("set dhcpserver lan_dati startaddress 192.168.50.2", edited)
        self.assertIn("set dhcpserver lan_dati dns1 8.8.8.8", edited)
        self.assertIn("add classifier-map NAT_DATI 10 permit anyprot 192.168.50.0 0.0.0.255 any", edited)
        self.assertIn("add napt vcc2 MAP 192.168.50.0 255.255.255.0 93.147.153.24", edited)
        self.assertIn("set wlan0 ssid UfficioWiFi", edited)
        self.assertIn("set wlan0 security wpa key-value NuovaPassword2026", edited)
        # Voce non deve essere stata toccata!
        self.assertIn("set interfaces lan_voce ip address 192.168.2.1/24", edited)

    def test_huawei_analyze_and_coordinated_edit(self) -> None:
        s = analyze_full_config(SAMPLE_HUAWEI)
        self.assertEqual(s.vendor, "Huawei")
        self.assertEqual(s.lan_iface, "Vlanif30")
        self.assertEqual(s.lan_ip, "192.168.1.1")
        self.assertEqual(s.voce_lan_ip, "192.168.2.1/24")
        self.assertIn("Gi0/0/0:V30", s.ports)
        self.assertEqual(len(s.port_forwards), 1)

        edited = apply_full_config_edits(
            SAMPLE_HUAWEI,
            new_hostname="HW-CLIENTE-02",
            new_lan_ip="172.16.10.1",
            new_lan_mask_or_cidr="255.255.255.0",
            new_dhcp_dns="1.1.1.1",
        )
        self.assertIn("sysname HW-CLIENTE-02", edited)
        self.assertIn("ip address 172.16.10.1 255.255.255.0", edited)
        self.assertIn("network 172.16.10.0 mask 255.255.255.0", edited)
        self.assertIn("gateway-list 172.16.10.1", edited)
        self.assertIn("dns-list 1.1.1.1", edited)
        self.assertIn("rule 0 permit source 172.16.10.0 0.0.0.255", edited)
        self.assertIn("rule 10 permit icmp source 172.16.10.1 0", edited)
        # Vlanif20 Voce preservata!
        self.assertIn("interface Vlanif20\n    ip address 192.168.2.1 255.255.255.0", edited)

    def test_adb_vmb8802_wifi_detection(self) -> None:
        sample_adb = """
    wifi "Wi-Fi Radio 1"
        band 2.4GHz
        ssid SSID1
            enable
            ssidName ADB-A3174A
            security
                mode WPA2-Personal
                encryptionMode AES
                keyPassphrase 3(mwJD6&fM2qFa?e
                saePassphrase 3(mwJD6&fM2qFa?e
            exit
        exit
    exit
"""
        s = analyze_full_config(sample_adb)
        self.assertEqual(s.vendor, "ADB")
        self.assertEqual(s.wifi_iface, "Wi-Fi Radio 1/SSID1")
        self.assertEqual(s.wifi_ssid, "ADB-A3174A")


if __name__ == "__main__":
    unittest.main()
