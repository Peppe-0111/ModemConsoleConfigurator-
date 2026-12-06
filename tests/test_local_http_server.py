"""Test per il server HTTP locale singolo-file usato per l'upgrade ADB via SSH (firmwareFromHttp)."""

from __future__ import annotations

import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from app.local_http_server import SingleFileHttpServer


class TestLocalHttpServer(unittest.TestCase):
    def test_serves_only_selected_sig_file_with_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fw = Path(tmp) / "vmb8802_fw_v1.2.sig"
            payload = b"ADB_VMB8802_SIG_DATA_" * 4096
            fw.write_bytes(payload)

            logs: list[str] = []
            progress: list[tuple[int, int]] = []
            completed: list[str] = []
            completed_ev = threading.Event()

            def _on_completed(client_ip: str) -> None:
                completed.append(client_ip)
                completed_ev.set()

            srv = SingleFileHttpServer(
                file_path=fw,
                port=0,
                bind_host="127.0.0.1",
                on_log=logs.append,
                on_progress=lambda s, t: progress.append((s, t)),
                on_completed=_on_completed,
            )
            port = srv.start()
            self.assertGreater(port, 0)
            self.assertTrue(srv.is_running)

            try:
                url = srv.build_url("127.0.0.1")
                self.assertEqual(url, f"http://127.0.0.1:{port}/vmb8802_fw_v1.2.sig")

                # HEAD restituisce Content-Length esatto
                req_head = urllib.request.Request(url, method="HEAD")
                with urllib.request.urlopen(req_head, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(int(resp.headers["Content-Length"]), len(payload))

                # GET scarica esattamente il file .sig
                with urllib.request.urlopen(url, timeout=5) as resp:
                    data = resp.read()
                self.assertEqual(data, payload)
                self.assertTrue(completed_ev.wait(timeout=2.0))
                self.assertTrue(progress)
                self.assertEqual(progress[-1], (len(payload), len(payload)))
                self.assertEqual(completed, ["127.0.0.1"])

                # Qualsiasi altro percorso deve restituire 404 (sicurezza)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/etc/passwd", timeout=5)
                self.assertEqual(ctx.exception.code, 404)
            finally:
                srv.stop()

            self.assertFalse(srv.is_running)


if __name__ == "__main__":
    unittest.main()
