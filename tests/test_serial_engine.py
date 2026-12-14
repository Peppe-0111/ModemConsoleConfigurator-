"""Test per SerialConsoleEngine usando il Simulatore Console Virtuale integrato."""

from __future__ import annotations

import queue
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
    detect_command_error,
    has_cli_prompt,
    is_reboot_command,
    is_safe_auto_confirm_prompt,
    is_transfer_or_long_command,
    script_contains_reboot,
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

    def test_prompt_and_command_classifiers(self) -> None:
        self.assertTrue(has_cli_prompt("Done.\r\n<Huawei>"))
        self.assertTrue(has_cli_prompt("ok\r\n[Huawei-GigabitEthernet0/0/0]"))
        self.assertTrue(has_cli_prompt("ok\r\nRouter# "))
        self.assertTrue(has_cli_prompt("ok\r\nATOS-NT>"))
        self.assertTrue(has_cli_prompt("ok\r\n[admin@MikroTik] > "))

        # Non devono attivare falsi positivi durante il trasferimento
        self.assertFalse(has_cli_prompt("Loading... [OK - 48291840 bytes]"))
        self.assertFalse(has_cli_prompt("done\r\n[OK]"))
        self.assertFalse(has_cli_prompt("Copy usb0:/a.cc to flash:/a.cc?[Y/N]:"))
        self.assertFalse(has_cli_prompt("progress\r\n-------->"))
        self.assertFalse(has_cli_prompt("<Huawei>"))  # nessun newline dopo il comando

        self.assertTrue(is_transfer_or_long_command("tftp 192.168.1.2 get ar617.cc"))
        self.assertTrue(is_transfer_or_long_command("copy usb0:/a.cc flash:/a.cc"))
        self.assertTrue(is_transfer_or_long_command("startup system-software ar617.cc"))
        self.assertTrue(is_transfer_or_long_command("startup patch ar610.pat"))
        self.assertTrue(is_transfer_or_long_command("startup saved-configuration flash:/c.cfg"))
        self.assertTrue(is_transfer_or_long_command("download from-disk f:fw.p package"))
        self.assertTrue(is_transfer_or_long_command("save"))
        self.assertFalse(is_transfer_or_long_command("interface GigabitEthernet0/0/0"))

        self.assertTrue(is_reboot_command("reboot fast"))
        self.assertTrue(is_reboot_command("reload"))
        self.assertTrue(is_reboot_command("restart no-save-conf"))
        self.assertTrue(script_contains_reboot(["display startup", "reboot fast"]))
        self.assertFalse(script_contains_reboot(["display startup"]))

        self.assertEqual(is_safe_auto_confirm_prompt("The file flash:/a.cc exists. Overwrite?[Y/N]:"), "Y")
        self.assertEqual(is_safe_auto_confirm_prompt("Destination filename [c1100.bin]?"), "")
        self.assertIsNone(is_safe_auto_confirm_prompt("Erase flash: before copying? [confirm]"))

        self.assertIsNotNone(detect_command_error("Error: Failed to transfer file.\r\n<Huawei>", is_transfer=True))
        self.assertIsNone(detect_command_error("Info: Succeeded in transferring file.\r\n<Huawei>", is_transfer=True))

    def test_wait_for_prompt_huawei_usb_transfer_before_startup(self) -> None:
        """Verifica che startup system-software venga inviato SOLO dopo il completamento del copy su Huawei."""

        class MockHuaweiTransport:
            def __init__(self) -> None:
                self.is_open = True
                self._rx: queue.Queue[bytes] = queue.Queue()
                self.events: list[tuple[str, float]] = []
                self._buf = ""
                self._awaiting_copy_yn = False

            @property
            def in_waiting(self) -> int:
                return 0 if self._rx.empty() else 1

            def read(self, size: int = 1) -> bytes:
                try:
                    return self._rx.get(timeout=0.05)
                except queue.Empty:
                    return b""

            def write(self, data: bytes) -> int:
                for ch in data.decode("utf-8", errors="replace"):
                    if ch in ("\r", "\n"):
                        cmd = self._buf.strip()
                        self._buf = ""
                        if cmd or ch == "\r":
                            self._handle(cmd)
                    else:
                        self._buf += ch
                return len(data)

            def _emit_delayed(self, delay_s: float, text: str, tag: str = "") -> None:
                def _run() -> None:
                    time.sleep(delay_s)
                    if tag:
                        self.events.append((tag, time.monotonic()))
                    self._rx.put(text.encode("utf-8"))

                threading.Thread(target=_run, daemon=True).start()

            def _handle(self, cmd: str) -> None:
                self.events.append((f"CMD:{cmd}", time.monotonic()))
                if cmd.startswith("copy "):
                    self._awaiting_copy_yn = True
                    self._emit_delayed(0.05, f"{cmd}\r\nCopy usb0:/ar617.cc to flash:/ar617.cc?[Y/N]:")
                elif self._awaiting_copy_yn and cmd.upper() == "Y":
                    self._awaiting_copy_yn = False
                    self._emit_delayed(0.05, "Y\r\n10%...50%...")
                    self._emit_delayed(0.35, "100%  complete\r\nInfo: Copied file ...Done.\r\n<Huawei>", "COPY_DONE")
                elif cmd.startswith("startup system-software"):
                    self._emit_delayed(0.05, f"{cmd}\r\nInfo: Operating, please wait...")
                    self._emit_delayed(0.25, "done.\r\nInfo: Succeeded in setting the software.\r\n<Huawei>", "STARTUP_DONE")
                elif cmd == "display startup":
                    self._emit_delayed(0.05, f"{cmd}\r\nNext startup system software: ar617.cc\r\n<Huawei>")
                elif cmd == "reboot fast":
                    self._emit_delayed(0.05, "reboot fast\r\nSystem will reboot! Continue?[Y/N]:")
                elif cmd.upper() == "Y":
                    self._emit_delayed(0.05, "Y\r\nInfo: System is rebooting...\r\n", "REBOOT_CONFIRMED")

            def close(self) -> None:
                self.is_open = False

        transport = MockHuaweiTransport()
        settings = ConnectionSettings(port="MOCK", line_delay_ms=10, auto_login=False)
        self.engine.connect(settings, custom_transport=transport)

        done = threading.Event()
        wait_states: list[tuple[bool, str]] = []
        result: list[tuple[bool, str]] = []

        script = [
            "copy usb0:/ar617.cc flash:/ar617.cc",
            "Y",
            "startup system-software ar617.cc",
            "display startup",
        ]
        self.engine.send_script(
            script,
            delay_ms=10,
            wait_for_prompt=True,
            settle_delay_s=0.08,
            on_wait_state=lambda w, m: wait_states.append((w, m)),
            on_finished=lambda ok, msg: (result.append((ok, msg)), done.set()),
        )
        self.assertTrue(done.wait(timeout=6.0))
        self.assertTrue(result[0][0], result[0][1])

        ev_map = {name: ts for name, ts in transport.events}
        self.assertIn("COPY_DONE", ev_map)
        self.assertIn("CMD:startup system-software ar617.cc", ev_map)
        self.assertIn("STARTUP_DONE", ev_map)
        self.assertIn("CMD:display startup", ev_map)
        # startup deve essere inviato DOPO COPY_DONE, e display startup DOPO STARTUP_DONE!
        self.assertGreater(ev_map["CMD:startup system-software ar617.cc"], ev_map["COPY_DONE"])
        self.assertGreater(ev_map["CMD:display startup"], ev_map["STARTUP_DONE"])
        self.assertTrue(any(w for w, _ in wait_states))
        self.assertFalse(wait_states[-1][0])

        # Verifica anche 'reboot fast' con conferma automatica [Y/N]
        done_rb = threading.Event()
        rb_res: list[tuple[bool, str]] = []
        self.engine.send_script(
            ["reboot fast"],
            delay_ms=10,
            wait_for_prompt=True,
            settle_delay_s=0.05,
            on_finished=lambda ok, msg: (rb_res.append((ok, msg)), done_rb.set()),
        )
        self.assertTrue(done_rb.wait(timeout=4.0))
        self.assertTrue(rb_res[0][0])
        self.assertTrue(any(name == "REBOOT_CONFIRMED" for name, _ in transport.events))

    def test_wait_for_prompt_aborts_on_tftp_transfer_error_and_handles_overwrite(self) -> None:
        """Verifica interruzione su errore TFTP prima di impostare startup e auto-conferma Overwrite."""

        class MockErrorTftpTransport:
            def __init__(self, fail: bool) -> None:
                self.is_open = True
                self.fail = fail
                self._rx: queue.Queue[bytes] = queue.Queue()
                self.cmds: list[str] = []
                self._buf = ""

            @property
            def in_waiting(self) -> int:
                return 0 if self._rx.empty() else 1

            def read(self, size: int = 1) -> bytes:
                try:
                    return self._rx.get(timeout=0.05)
                except queue.Empty:
                    return b""

            def write(self, data: bytes) -> int:
                for ch in data.decode("utf-8", errors="replace"):
                    if ch in ("\r", "\n"):
                        cmd = self._buf.strip()
                        self._buf = ""
                        if cmd or ch == "\r":
                            self._handle(cmd)
                    else:
                        self._buf += ch
                return len(data)

            def _handle(self, cmd: str) -> None:
                self.cmds.append(cmd)
                if cmd.startswith("tftp "):
                    if self.fail:
                        self._rx.put(b"tftp ...\r\nError: Failed to transfer file.\r\n<Huawei>")
                    else:
                        self._rx.put(b"tftp ...\r\nThe file flash:/p.pat exists. Overwrite?[Y/N]:")
                elif cmd.upper() == "Y":
                    self._rx.put(b"Y\r\nInfo: Succeeded in transferring file.\r\n<Huawei>")
                elif cmd.startswith("startup patch"):
                    self._rx.put(b"startup patch p.pat\r\nInfo: Succeeded.\r\n<Huawei>")

            def close(self) -> None:
                self.is_open = False

        # Caso 1: errore TFTP -> NON deve inviare 'startup system-software'
        t_err = MockErrorTftpTransport(fail=True)
        self.engine.connect(ConnectionSettings(port="MOCK", line_delay_ms=10, auto_login=False), custom_transport=t_err)
        done = threading.Event()
        res: list[tuple[bool, str]] = []
        self.engine.send_script(
            ["tftp 192.168.1.2 get ar617.cc", "startup system-software ar617.cc"],
            delay_ms=10,
            wait_for_prompt=True,
            settle_delay_s=0.05,
            on_finished=lambda ok, msg: (res.append((ok, msg)), done.set()),
        )
        self.assertTrue(done.wait(timeout=4.0))
        self.assertFalse(res[0][0])
        self.assertIn("errore rilevato dal modem", res[0][1].lower())
        self.assertEqual(t_err.cmds, ["tftp 192.168.1.2 get ar617.cc"])

        # Caso 2: overwrite prompt durante TFTP -> auto-invia Y e poi imposta 'startup patch'
        t_ow = MockErrorTftpTransport(fail=False)
        self.engine.connect(ConnectionSettings(port="MOCK", line_delay_ms=10, auto_login=False), custom_transport=t_ow)
        done2 = threading.Event()
        res2: list[tuple[bool, str]] = []
        self.engine.send_script(
            ["tftp 192.168.1.2 get p.pat", "startup patch p.pat"],
            delay_ms=10,
            wait_for_prompt=True,
            settle_delay_s=0.05,
            on_finished=lambda ok, msg: (res2.append((ok, msg)), done2.set()),
        )
        self.assertTrue(done2.wait(timeout=4.0))
        self.assertTrue(res2[0][0], res2[0][1])
        self.assertEqual(t_ow.cmds, ["tftp 192.168.1.2 get p.pat", "Y", "startup patch p.pat"])

    def test_force_continue_script_unblocks_waiting(self) -> None:
        class SilentTransport:
            def __init__(self) -> None:
                self.is_open = True
                self.cmds: list[str] = []
                self._buf = ""

            @property
            def in_waiting(self) -> int:
                return 0

            def read(self, size: int = 1) -> bytes:
                time.sleep(0.05)
                return b""

            def write(self, data: bytes) -> int:
                for ch in data.decode("utf-8", errors="replace"):
                    if ch in ("\r", "\n"):
                        cmd = self._buf.strip()
                        self._buf = ""
                        if cmd:
                            self.cmds.append(cmd)
                    else:
                        self._buf += ch
                return len(data)

            def close(self) -> None:
                self.is_open = False

        tr = SilentTransport()
        self.engine.connect(ConnectionSettings(port="MOCK", line_delay_ms=10, auto_login=False), custom_transport=tr)
        done = threading.Event()
        res: list[tuple[bool, str]] = []
        self.engine.send_script(
            ["tftp 192.168.1.2 get fw.bin", "display version"],
            delay_ms=10,
            wait_for_prompt=True,
            settle_delay_s=0.05,
            on_finished=lambda ok, msg: (res.append((ok, msg)), done.set()),
        )
        time.sleep(0.25)
        # Ancora bloccato in attesa del primo comando
        self.assertEqual(tr.cmds, ["tftp 192.168.1.2 get fw.bin"])
        self.engine.force_continue_script()
        self.assertTrue(done.wait(timeout=3.0))
        self.assertTrue(res[0][0])
        self.assertEqual(tr.cmds, ["tftp 192.168.1.2 get fw.bin", "display version"])


if __name__ == "__main__":
    unittest.main()
