"""Test per CloudMinimalClient (cartella cloud locale, server HTTP, auth, cache offline)."""

from __future__ import annotations

import http.server
import json
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from app.cloud_client import CloudMinimalClient
from app.models import AppSettings
from app.settings_manager import get_example_cloud_dir


class _AuthTestHandler(http.server.BaseHTTPRequestHandler):
    expected_auth: str = ""
    files: dict[str, str] = {}

    def do_GET(self) -> None:
        if self.expected_auth and self.headers.get("Authorization") != self.expected_auth:
            self.send_response(401)
            self.end_headers()
            return
        content = self.files.get(self.path)
        if content is None:
            self.send_response(404)
            self.end_headers()
            return
        data = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if self.path.endswith(".json") else "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


class TestCloudClient(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self.tmp_dir.name) / "cache"
        self.client = CloudMinimalClient(cache_dir=self.cache_dir, timeout=5.0)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_local_example_folder_with_index(self) -> None:
        settings = AppSettings(
            cloud_source_type="local_folder",
            cloud_local_dir=str(get_example_cloud_dir()),
        )
        items, from_cache = self.client.list_minimal_configs(settings)
        self.assertFalse(from_cache)
        self.assertGreaterEqual(len(items), 3)

        cisco_item = next(i for i in items if i.id == "cisco-minima-base")
        content, content_cached = self.client.fetch_config_content(cisco_item, settings)
        self.assertFalse(content_cached)
        self.assertIn("hostname {{HOSTNAME}}", content)

    def test_local_folder_autoscan_without_index(self) -> None:
        folder = Path(self.tmp_dir.name) / "sync_cloud"
        folder.mkdir()
        (folder / "cisco_sede_nord.cfg").write_text("hostname SEDE-NORD\n", encoding="utf-8")
        (folder / "mikrotik_base.rsc").write_text("/system identity set name=MT\n", encoding="utf-8")

        settings = AppSettings(cloud_source_type="local_folder", cloud_local_dir=str(folder))
        items, _ = self.client.list_minimal_configs(settings)
        self.assertEqual(len(items), 2)
        vendors = {i.vendor for i in items}
        self.assertEqual(vendors, {"Cisco", "MikroTik"})

    def test_http_index_with_bearer_auth_and_offline_cache(self) -> None:
        index_payload = {
            "name": "Cloud Minime Test",
            "configs": [
                {
                    "id": "minima-1",
                    "name": "Minima Test HTTP",
                    "vendor": "Cisco",
                    "profile_id": "cisco_ios",
                    "url": "files/minima1.cfg",
                }
            ],
        }
        _AuthTestHandler.expected_auth = "Bearer segreto-123"
        _AuthTestHandler.files = {
            "/index.json": json.dumps(index_payload),
            "/files/minima1.cfg": "enable\nconfigure terminal\nhostname {{HOSTNAME}}\nend\n",
        }

        server = socketserver.TCPServer(("127.0.0.1", 0), _AuthTestHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            settings = AppSettings(
                cloud_source_type="http_index",
                cloud_url=f"http://127.0.0.1:{port}/index.json",
                cloud_auth_type="bearer",
                cloud_token="segreto-123",
            )
            items, from_cache = self.client.list_minimal_configs(settings)
            self.assertFalse(from_cache)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].url, f"http://127.0.0.1:{port}/files/minima1.cfg")

            content, c_cached = self.client.fetch_config_content(items[0], settings)
            self.assertFalse(c_cached)
            self.assertIn("hostname {{HOSTNAME}}", content)
        finally:
            server.shutdown()
            server.server_close()

        # Ora il server è spento: verifica il fallback automatico in cache offline!
        items_cached, is_cached = self.client.list_minimal_configs(settings)
        self.assertTrue(is_cached)
        self.assertEqual(len(items_cached), 1)

        content_cached, is_content_cached = self.client.fetch_config_content(items_cached[0], settings)
        self.assertTrue(is_content_cached)
        self.assertIn("hostname {{HOSTNAME}}", content_cached)

    def test_builtin_fastweb_and_vodafone_library_recursive_scan(self) -> None:
        from app.settings_manager import get_builtin_minime_dir

        settings = AppSettings(
            cloud_source_type="local_folder",
            cloud_local_dir=str(get_builtin_minime_dir()),
        )
        items, from_cache = self.client.list_minimal_configs(settings)
        self.assertFalse(from_cache)
        self.assertGreaterEqual(len(items), 150)
        operators = {i.operator for i in items}
        self.assertIn("Fastweb", operators)
        self.assertIn("Vodafone", operators)
        vendors = {i.vendor for i in items}
        self.assertTrue({"Huawei", "Aethra", "Cisco"}.issubset(vendors))


if __name__ == "__main__":
    unittest.main()
