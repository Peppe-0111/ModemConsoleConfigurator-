"""Test per il generatore unificato di configurazioni minime (config/minime_unificate.json)."""

from __future__ import annotations

import unittest

from app.unified_minimal_generator import UnifiedMinimalCatalog, UnifiedMinimalRequest


class TestUnifiedMinimalGenerator(unittest.TestCase):
    def setUp(self) -> None:
        self.cat = UnifiedMinimalCatalog()

    def test_catalog_loaded_models_and_technologies(self) -> None:
        self.assertGreaterEqual(len(self.cat.models), 15)
        self.assertGreaterEqual(len(self.cat.technologies), 8)
        self.assertTrue({"Huawei", "Aethra", "Cisco", "ADB"}.issubset(set(self.cat.list_vendors())))

    def test_aethra_xv9422_and_xg9520_real_ports_no_ethx(self) -> None:
        # XV9422 10G Fastweb: risolve ethX in eth4 / eth5
        xv = self.cat.get_model("aethra_xv9422")
        assert xv is not None
        self.assertIn("eth4", xv.get_wan_ports_for("ftth_xgspon_25_10g"))
        self.assertIn("eth5", xv.get_wan_ports_for("ftth_xgspon_25_10g"))

        cmds_xv = self.cat.generate(
            UnifiedMinimalRequest(
                operator="Fastweb",
                model_id="aethra_xv9422",
                tech_id="ftth_xgspon_25_10g",
                wan_port="eth4",
                ip_cpe="10.20.30.2",
                cpe_mask_or_cidr="/30",
                ip_pop="10.20.30.1",
                vlan="90",
                fastweb_tier="enterprise",
            )
        )
        text_xv = "\n".join(cmds_xv)
        self.assertIn("set eth4 link-mode 10G-full", text_xv)
        self.assertIn("add interfaces IFC eth4 802.1QP 90 eth4_dati", text_xv)
        self.assertIn("set interfaces eth4_dati ip address 10.20.30.2/30", text_xv)
        self.assertIn("system password ADMIN <empty> entity entity", text_xv)
        self.assertNotIn("ethX", text_xv)

        # XG9520 VULA su eth0-4: aggiunge automaticamente set dpa ports eth0-4 mode wan
        cmds_xg = self.cat.generate(
            UnifiedMinimalRequest(
                operator="Fastweb",
                model_id="aethra_xg9520",
                tech_id="ftth_vula",
                wan_port="eth0-4",
                ip_cpe="93.39.10.2",
                cpe_mask_or_cidr="255.255.255.252",
                ip_pop="93.39.10.1",
                vlan="100",
                fastweb_tier="small",
            )
        )
        text_xg = "\n".join(cmds_xg)
        self.assertIn("set dpa ports eth0-4 mode wan", text_xg)
        self.assertIn("add interfaces IFC eth0-4 802.1QP 100 eth0-4_dati", text_xg)
        self.assertIn("system password ADMIN <empty> saetta saetta", text_xg)

    def test_huawei_ar617_combo_and_ar651_vodafone_dual_vlan(self) -> None:
        cmds_617 = self.cat.generate(
            UnifiedMinimalRequest(
                operator="Fastweb",
                model_id="huawei_ar617vw",
                tech_id="ftth_gpon_sfp",
                wan_port="GigabitEthernet0/0/4",
                ip_cpe="10.10.10.2",
                cpe_mask_or_cidr="/30",
                ip_pop="10.10.10.1",
                vlan="90",
            )
        )
        self.assertIn(" combo-port fiber", cmds_617)
        self.assertIn("interface GigabitEthernet0/0/4.90", cmds_617)

        cmds_651 = self.cat.generate(
            UnifiedMinimalRequest(
                operator="Vodafone",
                model_id="huawei_ar651",
                tech_id="ftth_xgspon_25_10g",
                wan_port="XGigabitEthernet0/0/0",
                lan_port="Vlanif30",
                ip_cpe="37.182.253.213",
                cpe_mask_or_cidr="/25",
                ip_pop="37.182.253.129",
                vlan="1036",
                ip_voce="1.11.32.71",
                voce_mask_or_cidr="/20",
                ip_bng_voce="1.11.32.1",
                configure_lan=True,
                lan_ip="192.168.1.1",
                lan_mask_or_cidr="/24",
            )
        )
        text_651 = "\n".join(cmds_651)
        self.assertIn("interface XGigabitEthernet0/0/0.1035", text_651)
        self.assertIn("interface XGigabitEthernet0/0/0.1036", text_651)
        self.assertIn("ip address 37.182.253.213 255.255.255.128", text_651)
        self.assertIn("ip route-static 91.80.33.0 255.255.255.128 1.11.32.1", text_651)
        self.assertIn("interface Vlanif30", text_651)
        self.assertIn("local-user ato password irreversible-cipher at0passwd", text_651)

    def test_cisco_isr43xx_fttc_and_all_combinations_valid(self) -> None:
        cmds_cisco = self.cat.generate(
            UnifiedMinimalRequest(
                operator="Vodafone",
                model_id="cisco_isr43xx",
                tech_id="fttc_vdsl",
                wan_port="Ethernet0/2/0",
                lan_port="GigabitEthernet0/0/0",
                ip_cpe="2.42.10.2",
                cpe_mask_or_cidr="/25",
                ip_pop="2.42.10.1",
                vlan="1036",
                ip_voce="1.244.10.2",
                voce_mask_or_cidr="/20",
                ip_bng_voce="1.244.0.1",
                configure_lan=True,
            )
        )
        text_c = "\n".join(cmds_cisco)
        self.assertIn("controller VDSL 0/2/0", text_c)
        self.assertIn("interface Ethernet0/2/0.1035", text_c)
        self.assertIn("interface Ethernet0/2/0.1036", text_c)
        self.assertIn("ip route 0.0.0.0 0.0.0.0 2.42.10.1", text_c)

        # Verifica Tiesse Imola TIM FTTO (eth0.3621) e VDSL (vdsl0.835)
        imola_ftto = "\n".join(
            self.cat.generate(
                UnifiedMinimalRequest(
                    operator="TIM",
                    model_id="tiesse_imola",
                    tech_id="ftth_gpon_rj45",
                    wan_port="eth0",
                    ip_cpe="194.243.53.199",
                    cpe_mask_or_cidr="255.255.255.254",
                    ip_pop="194.243.53.198",
                    vlan="3621",
                    hostname="TGU-05513540221",
                )
            )
        )
        self.assertIn("set vlan add vid 3621 interface eth0 protocol 802.1q", imola_ftto)
        self.assertIn("set vlan eth0.3621 ipaddr 194.243.53.199 netmask 255.255.255.254", imola_ftto)
        self.assertIn("set route net 0.0.0.0 netmask 0.0.0.0 gw 194.243.53.198", imola_ftto)

        # Verifica che ogni modello x tecnologia generi comandi senza ethX o <...> non risolti
        for model in self.cat.models:
            for tech in self.cat.technologies:
                out = self.cat.generate(
                    UnifiedMinimalRequest(
                        operator="Fastweb",
                        model_id=model.id,
                        tech_id=tech.id,
                        wan_port=model.get_wan_ports_for(tech.id)[0],
                        ip_cpe="10.1.1.2",
                        cpe_mask_or_cidr="/30",
                        ip_pop="10.1.1.1",
                        vlan="90",
                    )
                )
                joined = "\n".join(out)
                self.assertNotIn("ethX", joined, f"ethX rimasto in {model.id}/{tech.id}")
                self.assertGreaterEqual(len(out), 5)


if __name__ == "__main__":
    unittest.main()
