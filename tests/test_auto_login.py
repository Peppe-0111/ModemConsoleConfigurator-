"""Test per ConsoleAutoLogin e integrazione con SerialConsoleEngine (login multi-password + enable)."""

from __future__ import annotations

import time
import unittest

from app.auto_login import ConsoleAutoLogin
from app.credentials_manager import CredentialEntry
from app.models import ConnectionSettings
from app.serial_engine import SerialConsoleEngine, VirtualConsoleTransport


class TestConsoleAutoLogin(unittest.TestCase):
    def test_cisco_fallback_credentials_and_enable_password(self) -> None:
        """Simula un router Cisco che rifiuta la 1ª credenziale e la 1ª enable, accettando la 2ª."""
        candidates = [
            CredentialEntry(
                name="Cisco Vecchia",
                profile_id="cisco_ios",
                vendor="Cisco",
                state="configured",
                username="olduser",
                password="wrongpass",
                enable_password="wrong_enable",
                priority=10,
            ),
            CredentialEntry(
                name="Cisco Corretta",
                profile_id="cisco_ios",
                vendor="Cisco",
                state="configured",
                username="nocadmin",
                password="goodpass",
                enable_password="good_enable",
                priority=20,
            ),
        ]

        transport = VirtualConsoleTransport(
            hostname="Cisco-CPE1",
            require_login=True,
            valid_users={"nocadmin": "goodpass"},
            enable_password="good_enable",
            banner="Cisco IOS Software, C1111",
        )
        events: list[str] = []
        engine = SerialConsoleEngine(on_login_event=events.append)
        try:
            engine.connect(
                ConnectionSettings(mode="serial", auto_login=True),
                credentials_candidates=candidates,
                enter_privileged=["enable"],
                custom_transport=transport,
            )
            # Attende completamento sequenza login + fallback + enable
            deadline = time.time() + 4.0
            while time.time() < deadline and transport.mode != "priv":
                time.sleep(0.05)

            self.assertEqual(transport.mode, "priv")
            log = engine.get_session_log()
            self.assertIn("Cisco-CPE1#", log)
            self.assertTrue(any("enable" in e.lower() for e in events))
        finally:
            engine.disconnect()

    def test_factory_cisco_initial_dialog_skipped_and_auto_enable(self) -> None:
        """Simula un Cisco nuovo di fabbrica con wizard iniziale e senza password console."""
        transport = VirtualConsoleTransport(
            hostname="Router",
            require_login=False,
            enable_password="",
            banner="Cisco IOS Software",
            initial_dialog=True,
        )
        events: list[str] = []
        engine = SerialConsoleEngine(on_login_event=events.append)
        try:
            engine.connect(
                ConnectionSettings(mode="serial", auto_login=True),
                credentials_candidates=[],
                enter_privileged=["enable"],
                custom_transport=transport,
            )
            deadline = time.time() + 3.0
            while time.time() < deadline and transport.mode != "priv":
                time.sleep(0.05)

            self.assertEqual(transport.mode, "priv")
            self.assertIn("Router#", engine.get_session_log())
            self.assertTrue(any("wizard" in e.lower() for e in events))
        finally:
            engine.disconnect()

    def test_huawei_vrp_login_without_enable_and_split_chunks(self) -> None:
        """Verifica il rilevamento prompt anche se 'Username:' arriva spezzato in più chunk."""
        sent: list[str] = []
        events: list[str] = []
        candidates = [
            CredentialEntry(
                name="Huawei Aziendale",
                profile_id="huawei_vrp",
                vendor="Huawei",
                state="configured",
                username="huawei_adm",
                password="HwPassword123",
                priority=10,
            )
        ]
        al = ConsoleAutoLogin(
            candidates=candidates,
            enter_privileged=[],
            send_line=sent.append,
            on_event=events.append,
        )
        al.feed("Huawei Versatile Routing Platform\r\nUser")
        self.assertEqual(sent, [])
        al.feed("name: ")
        self.assertEqual(sent, ["huawei_adm"])
        al.feed("huawei_adm\r\nPass")
        self.assertEqual(sent, ["huawei_adm"])
        al.feed("word:")
        self.assertEqual(sent, ["huawei_adm", "HwPassword123"])
        al.feed("\r\n<Huawei-AR1220>")
        self.assertTrue(al.is_authenticated)
        self.assertFalse(al.is_active)

    def test_console_password_only_without_username_prompt(self) -> None:
        """Simula Cisco line con 0 con sola richiesta Password: (senza Username:)."""
        sent: list[str] = []
        candidates = [
            CredentialEntry(name="Pass 1", username="", password="p1", enable_password="en1", priority=10),
            CredentialEntry(name="Pass 2", username="", password="p2", enable_password="en2", priority=20),
        ]
        al = ConsoleAutoLogin(
            candidates=candidates,
            enter_privileged=["enable"],
            send_line=sent.append,
        )
        al.feed("User Access Verification\r\nPassword: ")
        self.assertEqual(sent, ["p1"])
        al.feed("\r\n% Bad passwords\r\nPassword: ")
        self.assertEqual(sent, ["p1", "p2"])
        al.feed("\r\nSwitch>")
        self.assertEqual(sent, ["p1", "p2", "enable"])
        al.feed("enable\r\nPassword: ")
        self.assertEqual(sent, ["p1", "p2", "enable", "en2"])
        al.feed("\r\nSwitch#")
        self.assertTrue(al.is_authenticated)
        self.assertFalse(al.is_active)


if __name__ == "__main__":
    unittest.main()
