"""Test per app/web_upgrader.py (URL WebGUI, verifica raggiungibilità, upload multipart firmware)."""

from __future__ import annotations

import http.server
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from app.web_upgrader import (
    WebUpgradeTarget,
    check_web_reachable,
    upload_firmware_http,
)


class _MockRouterWebHandler(http.server.BaseHTTPRequestHandler):
    last_upload_body: bytes = b""
    last_content_type: str = ""

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body>ADB Router WebGUI</body></html>")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        _MockRouterWebHandler.last_upload_body = self.rfile.read(length)
        _MockRouterWebHandler.last_content_type = self.headers.get("Content-Type", "")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Firmware uploaded successfully. Rebooting...")

    def log_message(self, format: str, *args: object) -> None:
        return


class TestWebUpgrader(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.server = socketserver.TCPServer(("127.0.0.1", 0), _MockRouterWebHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp_dir.cleanup()

    def test_url_building(self) -> None:
        target = WebUpgradeTarget(host="192.168.1.1", scheme="http", port=80, page_path="/upgrade.html")
        self.assertEqual(target.build_page_url(), "http://192.168.1.1/upgrade.html")

        target_custom = WebUpgradeTarget(host="192.168.1.1", scheme="https", port=8443, page_path="admin")
        self.assertEqual(target_custom.build_page_url(), "https://192.168.1.1:8443/admin")

    def test_check_reachable_and_multipart_upload(self) -> None:
        target = WebUpgradeTarget(
            host="127.0.0.1",
            scheme="http",
            port=self.port,
            page_path="/",
            upload_path="/cgi-bin/firmware_upgrade",
            file_field="firmware",
            username="admin",
            password="secret",
        )
        ok, msg = check_web_reachable(target)
        self.assertTrue(ok)
        self.assertIn("200", msg)

        fw = Path(self.tmp_dir.name) / "adb_vv5822_fw.bin"
        fw.write_bytes(b"FAKE-FIRMWARE-BINARY-PAYLOAD-123456")

        status, response_text = upload_firmware_http(target, fw)
        self.assertEqual(status, 200)
        self.assertIn("Firmware uploaded successfully", response_text)
        self.assertIn("multipart/form-data", _MockRouterWebHandler.last_content_type)
        self.assertIn(b'name="firmware"; filename="adb_vv5822_fw.bin"', _MockRouterWebHandler.last_upload_body)
        self.assertIn(b"FAKE-FIRMWARE-BINARY-PAYLOAD-123456", _MockRouterWebHandler.last_upload_body)

    def test_adb_epicentro_cookie_login_csrf_and_auto_form_discovery(self) -> None:
        """Simula una vera WebGUI ADB epiCentro con login form, cookie di sessione, CSRF e auto-rilevamento form."""
        captured: dict[str, object] = {}

        class _MockAdbEpicentroHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                cookie = self.headers.get("Cookie", "")
                if "SID=adb_valid_session" not in cookie:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(
                        b'<html><body><form method="POST" action="/ui/login">'
                        b'<input type="hidden" name="login_nonce" value="NONCE42"/>'
                        b'<input type="text" name="userName"/>'
                        b'<input type="password" name="userPass"/>'
                        b'<input type="submit" name="btn" value="Login"/>'
                        b"</form></body></html>"
                    )
                    return

                if self.path == "/ui/dboard/system/upgrade":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(
                        b'<html><body><form method="POST" enctype="multipart/form-data" action="/ui/dboard/system/upgrade/apply">'
                        b'<input type="hidden" name="csrf_token" value="CSRF999"/>'
                        b'<input type="file" name="fwfile"/>'
                        b"</form></body></html>"
                    )
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body>Dashboard ADB</body></html>")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if self.path == "/ui/login":
                    text = body.decode("utf-8", errors="ignore")
                    if "userName=admin" in text and "userPass=adbpass" in text and "login_nonce=NONCE42" in text:
                        self.send_response(200)
                        self.send_header("Set-Cookie", "SID=adb_valid_session; Path=/")
                        self.send_header("Content-Type", "text/html")
                        self.end_headers()
                        self.wfile.write(b"<html><body>Welcome Dashboard</body></html>")
                    else:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.end_headers()
                        self.wfile.write(
                            b'<html><body>Invalid login <form method="POST" action="/ui/login">'
                            b'<input type="text" name="userName"/><input type="password" name="userPass"/></form></body></html>'
                        )
                    return

                if self.path == "/ui/dboard/system/upgrade/apply":
                    if "SID=adb_valid_session" not in self.headers.get("Cookie", ""):
                        self.send_response(403)
                        self.end_headers()
                        return
                    captured["body"] = body
                    captured["referer"] = self.headers.get("Referer", "")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"ADB Upgrade Started OK")
                    return

                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        srv = socketserver.TCPServer(("127.0.0.1", 0), _MockAdbEpicentroHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            fw = Path(self.tmp_dir.name) / "adb_real.img"
            fw.write_bytes(b"ADB-REAL-FIRMWARE-BYTES")
            logs: list[str] = []
            # Upload_path vuoto -> auto-discovery + fallback password dal file credenziali!
            target = WebUpgradeTarget(
                host="127.0.0.1",
                scheme="http",
                port=port,
                page_path="/",
                upload_path="",
                username="admin",
                password="wrong",
            )
            status, resp = upload_firmware_http(
                target,
                fw,
                on_log=logs.append,
                fallback_credentials=[("admin", "adbpass")],
            )
            self.assertEqual(status, 200)
            self.assertIn("ADB Upgrade Started OK", resp)
            body_bytes = captured["body"]
            assert isinstance(body_bytes, bytes)
            self.assertIn(b'name="csrf_token"\r\n\r\nCSRF999', body_bytes)
            self.assertIn(b'name="fwfile"; filename="adb_real.img"', body_bytes)
            self.assertIn(b"ADB-REAL-FIRMWARE-BYTES", body_bytes)
            self.assertIn("/ui/dboard/system/upgrade", str(captured["referer"]))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
