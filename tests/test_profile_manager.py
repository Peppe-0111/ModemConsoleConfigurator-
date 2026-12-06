"""Test per ProfileManager (caricamento, duplicazione, validazione, import/export)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.profile_manager import ProfileManager, ProfileValidationError
from app.settings_manager import get_builtin_profiles_dir


class TestProfileManager(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.user_dir = Path(self.tmp_dir.name) / "user_profiles"
        self.pm = ProfileManager(builtin_dir=get_builtin_profiles_dir(), user_dir=self.user_dir)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_builtin_profiles_loaded(self) -> None:
        profiles = self.pm.list_profiles()
        ids = {p.id for p in profiles}
        self.assertIn("huawei_vrp", ids)
        self.assertIn("aethra_atos", ids)
        self.assertIn("cisco_ios", ids)
        self.assertIn("adb_router", ids)
        self.assertIn("tplink_switch", ids)
        self.assertIn("tiesse_imola", ids)
        self.assertIn("mikrotik_routeros", ids)
        self.assertIn("generic_cli", ids)

    def test_duplicate_export_import_and_delete(self) -> None:
        dup = self.pm.duplicate_profile("cisco_ios", "Zyxel USG Test", "Zyxel USG Test")
        self.assertEqual(dup.id, "zyxel_usg_test")
        self.assertTrue(self.pm.is_user_override("zyxel_usg_test"))

        export_path = Path(self.tmp_dir.name) / "exported.json"
        self.pm.export_profile("zyxel_usg_test", export_path)
        self.assertTrue(export_path.exists())

        deleted = self.pm.delete_user_profile("zyxel_usg_test")
        self.assertTrue(deleted)
        self.assertIsNone(self.pm.get("zyxel_usg_test"))

        imported = self.pm.import_profile(export_path)
        self.assertEqual(imported.id, "zyxel_usg_test")
        self.assertIsNotNone(self.pm.get("zyxel_usg_test"))

    def test_invalid_json_rejected(self) -> None:
        with self.assertRaises(ProfileValidationError):
            self.pm.save_profile_from_json("{invalid json")
        with self.assertRaises(ProfileValidationError):
            self.pm.save_profile_from_json('{"name": "Senza ID"}')


if __name__ == "__main__":
    unittest.main()
