"""Test unitari per il sistema di auto-aggiornamento via GitHub Releases."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from app.auto_updater import (
    ReleaseInfo,
    UpdateError,
    build_clean_relaunch_env,
    build_windows_updater_script,
    check_for_update,
    consume_update_notice,
    download_release_exe,
    is_newer_version,
    normalize_github_repo,
    parse_version,
    write_update_notice,
)


class _MockGitHubServer:
    """Server HTTP locale per simulare API GitHub Releases e download .exe/.sha256."""

    def __init__(self, routes: dict[str, tuple[int, bytes, str]]) -> None:
        self.routes = routes
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def __enter__(self) -> "_MockGitHubServer":
        routes = self.routes

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                entry = routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                code, body, ctype = entry
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)


class TestAutoUpdater(unittest.TestCase):
    def test_version_parsing_and_comparison(self) -> None:
        self.assertEqual(parse_version("v1.0.0"), (1,))
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("V2.10.0-beta1"), (2, 10))
        self.assertTrue(is_newer_version("v1.0.1", "1.0.0"))
        self.assertTrue(is_newer_version("1.10.0", "1.2.9"))
        self.assertFalse(is_newer_version("v1.0.0", "1.0.0"))
        self.assertFalse(is_newer_version("0.9.9", "1.0.0"))

    def test_normalize_github_repo(self) -> None:
        self.assertEqual(normalize_github_repo("peppe/ModemConsoleConfigurator"), "peppe/ModemConsoleConfigurator")
        self.assertEqual(
            normalize_github_repo("https://github.com/peppe/ModemConsoleConfigurator.git"),
            "peppe/ModemConsoleConfigurator",
        )
        self.assertEqual(
            normalize_github_repo("https://github.com/peppe/ModemConsoleConfigurator/releases"),
            "peppe/ModemConsoleConfigurator",
        )
        self.assertEqual(normalize_github_repo("invalid_only_one_part"), "")
        self.assertEqual(normalize_github_repo(""), "")

    def test_update_notice_consume_once_and_reject_failed_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            write_update_notice("1.0.0", "1.0.1", "Corretto auto-login", user_data_dir=data_dir)

            # Se è ripartita la vecchia versione 1.0.0, non deve mostrare il popup di successo
            self.assertIsNone(consume_update_notice(current_version="1.0.0", user_data_dir=data_dir))
            # E il marker stantio deve essere stato ripulito
            self.assertIsNone(consume_update_notice(current_version="1.0.1", user_data_dir=data_dir))

            # Ora scriviamo di nuovo e simuliamo il riavvio con la versione 1.0.1
            write_update_notice("1.0.0", "1.0.1", "Corretto auto-login", user_data_dir=data_dir)
            notice = consume_update_notice(current_version="1.0.1", user_data_dir=data_dir)
            self.assertIsNotNone(notice)
            assert notice is not None
            self.assertEqual(notice.from_version, "1.0.0")
            self.assertEqual(notice.to_version, "1.0.1")
            self.assertEqual(notice.release_notes, "Corretto auto-login")

            # Alla seconda apertura non deve ripetersi
            self.assertIsNone(consume_update_notice(current_version="1.0.1", user_data_dir=data_dir))

    def test_check_for_update_and_download_verified(self) -> None:
        fake_exe = b"MZ" + (b"\x90" * 4096)
        exe_sha = hashlib.sha256(fake_exe).hexdigest()
        sha_body = f"{exe_sha}  ModemConsoleConfigurator.exe\n".encode("utf-8")

        routes: dict[str, tuple[int, bytes, str]] = {}
        with _MockGitHubServer(routes) as srv:
            release_payload = {
                "tag_name": "v1.2.0",
                "draft": False,
                "prerelease": False,
                "body": "- Nuovo supporto auto-update",
                "html_url": "https://github.com/peppe/ModemConsoleConfigurator/releases/tag/v1.2.0",
                "assets": [
                    {
                        "name": "ModemConsoleConfigurator.exe",
                        "size": len(fake_exe),
                        "browser_download_url": f"{srv.base_url}/dl/ModemConsoleConfigurator.exe",
                    },
                    {
                        "name": "ModemConsoleConfigurator.exe.sha256",
                        "size": len(sha_body),
                        "browser_download_url": f"{srv.base_url}/dl/ModemConsoleConfigurator.exe.sha256",
                    },
                ],
            }
            routes["/repos/peppe/ModemConsoleConfigurator/releases/latest"] = (
                200,
                json.dumps(release_payload).encode("utf-8"),
                "application/json",
            )
            routes["/dl/ModemConsoleConfigurator.exe"] = (200, fake_exe, "application/octet-stream")
            routes["/dl/ModemConsoleConfigurator.exe.sha256"] = (200, sha_body, "text/plain")

            # Versione corrente 1.0.0 -> trova v1.2.0
            rel = check_for_update(
                "peppe/ModemConsoleConfigurator",
                current_version="1.0.0",
                api_base=srv.base_url,
            )
            self.assertIsNotNone(rel)
            assert rel is not None
            self.assertEqual(rel.version, "1.2.0")
            self.assertEqual(rel.asset_name, "ModemConsoleConfigurator.exe")
            self.assertTrue(rel.sha256_url.endswith(".sha256"))

            # Versione corrente 1.2.0 -> già aggiornata
            self.assertIsNone(
                check_for_update(
                    "peppe/ModemConsoleConfigurator",
                    current_version="1.2.0",
                    api_base=srv.base_url,
                )
            )

            # Download e verifica header MZ + SHA-256
            progress_events: list[tuple[int, int]] = []
            with tempfile.TemporaryDirectory() as tmp:
                saved = download_release_exe(
                    rel,
                    destination_dir=Path(tmp),
                    progress_callback=lambda done, tot: progress_events.append((done, tot)),
                )
                self.assertTrue(saved.exists())
                self.assertEqual(saved.read_bytes(), fake_exe)
                self.assertGreaterEqual(len(progress_events), 1)
                self.assertEqual(progress_events[-1][0], len(fake_exe))

    def test_download_rejects_invalid_pe_and_bad_sha256(self) -> None:
        routes: dict[str, tuple[int, bytes, str]] = {}
        with _MockGitHubServer(routes) as srv:
            routes["/dl/bad_html.exe"] = (200, b"<html>404 Error</html>" * 100, "text/html")
            fake_exe = b"MZ" + (b"\x00" * 2048)
            routes["/dl/good_pe.exe"] = (200, fake_exe, "application/octet-stream")
            routes["/dl/wrong.sha256"] = (200, (b"0" * 64) + b"  ModemConsoleConfigurator.exe\n", "text/plain")

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                rel_html = ReleaseInfo(
                    version="1.1.0",
                    tag_name="v1.1.0",
                    download_url=f"{srv.base_url}/dl/bad_html.exe",
                    asset_name="ModemConsoleConfigurator.exe",
                )
                with self.assertRaises(UpdateError):
                    download_release_exe(rel_html, destination_dir=tmp_path)
                self.assertEqual(list(tmp_path.glob("*")), [])

                rel_bad_sha = ReleaseInfo(
                    version="1.1.1",
                    tag_name="v1.1.1",
                    download_url=f"{srv.base_url}/dl/good_pe.exe",
                    asset_name="ModemConsoleConfigurator.exe",
                    sha256_url=f"{srv.base_url}/dl/wrong.sha256",
                )
                with self.assertRaises(UpdateError):
                    download_release_exe(rel_bad_sha, destination_dir=tmp_path)
                self.assertEqual(list(tmp_path.glob("*")), [])

    def test_private_repo_token_and_cross_host_redirect_strips_auth(self) -> None:
        fake_exe = b"MZ" + (b"\x42" * 4096)
        exe_sha = hashlib.sha256(fake_exe).hexdigest()
        sha_body = f"{exe_sha}  ModemConsoleConfigurator.exe\n".encode("utf-8")
        expected_token = "github_pat_test_readonly_12345"

        # Server 2 (simula objects.githubusercontent.com): rifiuta se riceve Authorization!
        class StorageHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Authorization"):
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Authorization header must not be forwarded")
                    return
                if self.path == "/signed/exe":
                    data, ctype = fake_exe, "application/octet-stream"
                elif self.path == "/signed/sha":
                    data, ctype = sha_body, "text/plain"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        storage_srv = HTTPServer(("127.0.0.1", 0), StorageHandler)
        storage_port = storage_srv.server_address[1]
        storage_thread = threading.Thread(target=storage_srv.serve_forever, daemon=True)
        storage_thread.start()

        # Server 1 (simula api.github.com): richiede Bearer token e fa redirect 302 su Server 2
        api_srv_ref: list[HTTPServer] = []

        class ApiHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != f"Bearer {expected_token}":
                    self.send_response(404)
                    self.end_headers()
                    return
                api_port = api_srv_ref[0].server_address[1]
                if self.path == "/repos/peppe/ModemPrivate/releases/latest":
                    payload = {
                        "tag_name": "v2.0.0",
                        "draft": False,
                        "prerelease": False,
                        "body": "Release privata",
                        "assets": [
                            {
                                "name": "ModemConsoleConfigurator.exe",
                                "size": len(fake_exe),
                                "url": f"http://127.0.0.1:{api_port}/repos/peppe/ModemPrivate/releases/assets/101",
                                "browser_download_url": "https://github.com/peppe/ModemPrivate/releases/download/v2.0.0/ModemConsoleConfigurator.exe",
                            },
                            {
                                "name": "ModemConsoleConfigurator.exe.sha256",
                                "size": len(sha_body),
                                "url": f"http://127.0.0.1:{api_port}/repos/peppe/ModemPrivate/releases/assets/102",
                                "browser_download_url": "https://github.com/peppe/ModemPrivate/releases/download/v2.0.0/ModemConsoleConfigurator.exe.sha256",
                            },
                        ],
                    }
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/repos/peppe/ModemPrivate/releases/assets/101":
                    if self.headers.get("Accept") != "application/octet-stream":
                        self.send_response(406)
                        self.end_headers()
                        return
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{storage_port}/signed/exe")
                    self.end_headers()
                    return
                if self.path == "/repos/peppe/ModemPrivate/releases/assets/102":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{storage_port}/signed/sha")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        api_srv = HTTPServer(("127.0.0.1", 0), ApiHandler)
        api_srv_ref.append(api_srv)
        api_port = api_srv.server_address[1]
        api_thread = threading.Thread(target=api_srv.serve_forever, daemon=True)
        api_thread.start()

        try:
            api_base = f"http://127.0.0.1:{api_port}"
            # Senza token -> 404 (None)
            self.assertIsNone(
                check_for_update("peppe/ModemPrivate", current_version="1.0.0", api_base=api_base)
            )
            # Con token -> usa API asset url
            rel = check_for_update(
                "peppe/ModemPrivate",
                current_version="1.0.0",
                api_base=api_base,
                github_token=expected_token,
            )
            self.assertIsNotNone(rel)
            assert rel is not None
            self.assertTrue(rel.use_api_asset_download)
            self.assertIn("/releases/assets/101", rel.download_url)

            with tempfile.TemporaryDirectory() as tmp:
                saved = download_release_exe(
                    rel,
                    destination_dir=Path(tmp),
                    github_token=expected_token,
                )
                self.assertEqual(saved.read_bytes(), fake_exe)
        finally:
            api_srv.shutdown()
            api_srv.server_close()
            storage_srv.shutdown()
            storage_srv.server_close()
            api_thread.join(timeout=2)
            storage_thread.join(timeout=2)

    def test_build_clean_relaunch_env_strips_pyinstaller_vars_and_path(self) -> None:
        raw_env = {
            "PATH": r"C:\Temp\_MEI12345;C:\Temp\_MEI12345\PySide6;C:\Windows\System32",
            "_MEIPASS2": r"C:\Temp\_MEI12345",
            "_PYI_ARCHIVE_FILE": r"C:\Tools\ModemConsoleConfigurator.exe",
            "_PYI_APPLICATION_HOME_DIR": r"C:\Temp\_MEI12345",
            "_PYI_PARENT_PROCESS_LEVEL": "1",
            "QT_PLUGIN_PATH": r"C:\Temp\_MEI12345\PySide6\plugins",
            "SYSTEMROOT": r"C:\Windows",
        }
        cleaned = build_clean_relaunch_env(base_env=raw_env, meipass=r"C:\Temp\_MEI12345")
        self.assertNotIn("_MEIPASS2", cleaned)
        self.assertNotIn("_PYI_ARCHIVE_FILE", cleaned)
        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", cleaned)
        self.assertNotIn("_PYI_PARENT_PROCESS_LEVEL", cleaned)
        self.assertNotIn("QT_PLUGIN_PATH", cleaned)
        self.assertEqual(cleaned["SYSTEMROOT"], r"C:\Windows")
        self.assertNotIn("_MEI12345", cleaned["PATH"])
        self.assertIn(r"C:\Windows\System32", cleaned["PATH"])

    def test_build_windows_updater_script_contents(self) -> None:
        target = Path("C:/Tools/ModemConsoleConfigurator.exe")
        staged = Path("C:/Users/Peppe/AppData/Roaming/ModemConsoleConfigurator/updates/new.exe")
        log_path = Path("C:/Users/Peppe/AppData/Roaming/ModemConsoleConfigurator/updates/updater.log")
        script = build_windows_updater_script(
            pid=4321,
            target_exe=target,
            staged_exe=staged,
            log_file=log_path,
        )
        self.assertIn("chcp 65001 >NUL 2>&1", script)
        self.assertIn("set PID=4321", script)
        self.assertNotIn("findstr", script)
        self.assertIn(f'set "TARGET={target}"', script)
        self.assertIn('copy /Y /B "%STAGED%" "%TARGET%"', script)
        self.assertIn('start "" /D "%TARGET_DIR%" "%TARGET%"', script)
        self.assertIn(f'set "LOG={log_path}"', script)


if __name__ == "__main__":
    unittest.main()
