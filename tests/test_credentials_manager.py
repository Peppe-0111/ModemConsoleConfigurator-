"""Test per CredentialsManager (file password multi-modem, priorità e stati configurato/fabbrica)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.credentials_manager import CredentialEntry, CredentialsManager


class TestCredentialsManager(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.cred_file = Path(self.tmp_dir.name) / "credentials.json"
        self.mgr = CredentialsManager(file_path=self.cred_file)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_seeds_default_credentials_file(self) -> None:
        self.assertTrue(self.cred_file.exists())
        entries = self.mgr.load()
        self.assertGreaterEqual(len(entries), 5)
        self.assertTrue(any(e.profile_id == "cisco_ios" for e in entries))

    def test_candidate_ranking_by_profile_and_state_hint(self) -> None:
        self.mgr.save(
            [
                CredentialEntry(
                    name="Cisco Aziendale",
                    profile_id="cisco_ios",
                    vendor="Cisco",
                    state="configured",
                    username="admin",
                    password="corp_pass",
                    enable_password="corp_enable",
                    priority=10,
                ),
                CredentialEntry(
                    name="Cisco Fabbrica",
                    profile_id="cisco_ios",
                    vendor="Cisco",
                    state="factory",
                    username="cisco",
                    password="cisco",
                    enable_password="cisco",
                    priority=20,
                ),
                CredentialEntry(
                    name="Huawei Aziendale Vuota",
                    profile_id="huawei_vrp",
                    vendor="Huawei",
                    state="configured",
                    username="admin",
                    password="",
                    enable_password="",
                    priority=10,
                ),
                CredentialEntry(
                    name="Generico Fallback",
                    profile_id="*",
                    vendor="Tutti",
                    state="any",
                    username="root",
                    password="root",
                    priority=90,
                ),
            ]
        )

        # Con state_hint="configured", viene prima Cisco Aziendale poi Fabbrica poi Fallback
        cands_cfg = self.mgr.get_candidates(profile_id="cisco_ios", vendor="Cisco", state_hint="configured")
        self.assertEqual([c.name for c in cands_cfg], ["Cisco Aziendale", "Cisco Fabbrica", "Generico Fallback"])

        # Con state_hint="factory", viene prima Cisco Fabbrica poi Cisco Aziendale
        cands_fac = self.mgr.get_candidates(profile_id="cisco_ios", vendor="Cisco", state_hint="factory")
        self.assertEqual(cands_fac[0].name, "Cisco Fabbrica")
        self.assertEqual(cands_fac[1].name, "Cisco Aziendale")

        # Per Huawei, la voce aziendale vuota viene saltata e resta il fallback generico
        cands_hw = self.mgr.get_candidates(profile_id="huawei_vrp", vendor="Huawei", state_hint="auto")
        self.assertEqual([c.name for c in cands_hw], ["Generico Fallback"])

    def test_export_and_import(self) -> None:
        export_path = Path(self.tmp_dir.name) / "backup_creds.json"
        custom = [
            CredentialEntry(
                name="Cisco Test",
                profile_id="cisco_ios",
                vendor="Cisco",
                state="configured",
                username="noc",
                password="secret",
                enable_password="en_secret",
                priority=5,
            )
        ]
        self.mgr.export_to(export_path, custom)
        imported = self.mgr.import_from(export_path)
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0].enable_password, "en_secret")


if __name__ == "__main__":
    unittest.main()
