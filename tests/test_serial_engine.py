"""Test per SerialConsoleEngine usando il Simulatore Console Virtuale integrato."""

from __future__ import annotations

import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app.models import ConnectionSettings, SerialSettings
from app.serial_engine import (
    SerialConsoleEngine,
    TELNET_DO,
    TELNET_IAC,
    VIRTUAL_PORT_ID,
    strip_ansi,
)


class TestSerialEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.received_chunks: list[str] = []
        self.engine = SerialConsoleEngine(on_data=self.received_chunks.append)

    def tearDown(self) -> None:
        self.engine.disconnect()
        self.tmp_dir.cleanup()

    def test_strip_ansi(self) -> None:
        self.assertEqual(strip_ansi("\x1b[32mRouter#\x1b[0m"), "Router#")

    def test_connect_send_commands_and_log_file(self) -> None:
        log_dir = Path(self.tmp_dir.name) / "logs"
        settings = SerialSettings(port=VIRTUAL_PORT_ID, baudrate=9600, line_delay_ms=10)
        self.engine.connect(settings, log_dir=log_dir)
        self.assertTrue(self.engine.is_connected)

        done_event = threading.Event()
        progress_calls: list[tuple[int, int, str]] = []
        result_holder: list[tuple[bool, str]] = []

        def on_progress(cur: int, total: int, line: str) -> None:
            progress_calls.append((cur, total, line))

        def on_finished(ok: bool, msg: str) -> None:
            result_holder.append((ok, msg))
            done_event.set()

        script = [
            "enable",
            "dir usbflash0:",
            "configure terminal",
            "hostname Router-Sede1",
            "end",
            "write memory",
        ]
        self.engine.send_script(script, delay_ms=10, on_progress=on_progress, on_finished=on_finished)
        self.assertTrue(done_event.wait(timeout=5.0))
        time.sleep(0.2)

        self.assertEqual(len(progress_calls), len(script))
        self.assertTrue(result_holder[0][0])

        full_log = self.engine.get_session_log()
        self.assertIn("router-os-v17.9.4a.bin", full_log)
        self.assertIn("Router-Sede1#", full_log)
        self.assertIn("Building configuration... [OK]", full_log)

        log_files = list(log_dir.glob("*.log"))
        self.assertEqual(len(log_files), 1)
        self.assertIn("Router-Sede1#", log_files[0].read_text(encoding="utf-8"))

    def test_cancel_running_script(self) -> None:
        settings = SerialSettings(port=VIRTUAL_PORT_ID, baudrate=9600, line_delay_ms=150)
        self.engine.connect(settings)

        finished_event = threading.Event()
        result: list[tuple[bool, str]] = []

        def on_finished(ok: bool, msg: str) -> None:
            result.append((ok, msg))
            finished_event.set()

        long_script = [f"cmd_{i}" for i in range(20)]
        self.engine.send_script(long_script, delay_ms=120, on_finished=on_finished)
        time.sleep(0.18)
        self.engine.cancel_script()

        self.assertTrue(finished_event.wait(timeout=3.0))
        self.assertFalse(result[0][0])
        self.assertIn("interrotto", result[0][1].lower())

    def test_telnet_lan_transport_auto_login_and_commands(self) -> None:
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", 0))
        port = server_sock.getsockname()[1]
        server_sock.listen(1)
        received_from_client: list[str] = []

        def _read_line(conn: socket.socket) -> str:
            buf = bytearray()
            while True:
                chunk = conn.recv(256)
                if not chunk:
                    break
                buf.extend(chunk)
                if b"\n" in buf:
                    break
            # Ignora eventuali 3 byte di risposta Telnet IAC WONT/DONT prima della riga
            clean = bytes(b for b in buf if b < 128)
            return clean.decode("utf-8", errors="ignore").strip()

        def _mock_telnet_server() -> None:
            conn, _ = server_sock.accept()
            conn.settimeout(2.0)
            try:
                # Invia negoziazione Telnet IAC + prompt login
                conn.sendall(bytes([TELNET_IAC, TELNET_DO, 1]) + b"ADB CLI\r\nUsername: ")
                received_from_client.append(_read_line(conn))
                conn.sendall(b"Password: ")
                received_from_client.append(_read_line(conn))
                conn.sendall(b"\r\nADB# ")
                received_from_client.append(_read_line(conn))
                conn.sendall(b"interface Bridge0 OK\r\nADB# ")
                time.sleep(0.3)
            finally:
                conn.close()
                server_sock.close()

        t = threading.Thread(target=_mock_telnet_server, daemon=True)
        t.start()

        conn_settings = ConnectionSettings(
            mode="telnet",
            host="127.0.0.1",
            tcp_port=port,
            username="admin",
            password="adbpassword",
            line_delay_ms=20,
        )
        self.engine.connect(conn_settings)
        time.sleep(0.3)
        self.engine.send_line("show ip interface")
        time.sleep(0.3)
        t.join(timeout=2.0)

        log = self.engine.get_session_log()
        self.assertIn("ADB#", log)
        self.assertIn("interface Bridge0 OK", log)
        joined_sent = "".join(received_from_client)
        self.assertIn("admin", joined_sent)
        self.assertIn("adbpassword", joined_sent)
        self.assertIn("show ip interface", joined_sent)


if __name__ == "__main__":
    unittest.main()
