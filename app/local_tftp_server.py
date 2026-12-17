"""Server TFTP locale temporaneo (singolo file, RFC 1350 + RFC 2347/2348 blksize/tsize) per Huawei, Cisco, Aethra, Imola e TP-Link."""

from __future__ import annotations

import socket
import struct
import threading
from pathlib import Path
from typing import Callable

OP_RRQ = 1
OP_WRQ = 2
OP_DATA = 3
OP_ACK = 4
OP_ERROR = 5
OP_OACK = 6


def _build_tftp_error(code: int, message: str) -> bytes:
    return struct.pack("!HH", OP_ERROR, code) + message.encode("ascii", errors="replace") + b"\x00"


def _parse_rrq(packet: bytes) -> tuple[str, str, dict[str, str]]:
    """Analizza un pacchetto RRQ TFTP restituendo (filename, mode, options)."""
    parts = packet[2:].split(b"\x00")
    if len(parts) < 2:
        raise ValueError("Pacchetto RRQ TFTP non valido.")
    filename = parts[0].decode("utf-8", errors="replace")
    mode = parts[1].decode("ascii", errors="replace").lower()
    options: dict[str, str] = {}
    idx = 2
    while idx + 1 < len(parts) and parts[idx]:
        k = parts[idx].decode("ascii", errors="replace").lower()
        v = parts[idx + 1].decode("ascii", errors="replace")
        options[k] = v
        idx += 2
    return filename, mode, options


class SingleFileTftpServer:
    """Espone in sola lettura un singolo file locale via TFTP (UDP 69) per il download diretto dal router."""

    def __init__(
        self,
        file_path: Path,
        port: int = 69,
        bind_host: str = "0.0.0.0",
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        on_completed: Callable[[str], None] | None = None,
        served_filename: str | None = None,
    ) -> None:
        self.file_path = Path(file_path)
        self.served_filename = (
            Path(served_filename.replace("\\", "/")).name.strip()
            if served_filename and served_filename.strip()
            else self.file_path.name
        )
        self.requested_port = int(port)
        self.bind_host = bind_host
        self.on_log = on_log
        self.on_progress = on_progress
        self.on_completed = on_completed

        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._actual_port: int = self.requested_port

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._sock is not None

    @property
    def port(self) -> int:
        with self._lock:
            return self._actual_port

    def _emit_log(self, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(msg)
            except Exception:
                pass

    def _emit_progress(self, sent: int, total: int) -> None:
        if self.on_progress:
            try:
                self.on_progress(sent, total)
            except Exception:
                pass

    def _emit_completed(self, client_ip: str) -> None:
        if self.on_completed:
            try:
                self.on_completed(client_ip)
            except Exception:
                pass

    def start(self) -> int:
        """Avvia il server TFTP UDP in background e restituisce la porta effettiva."""
        if not self.file_path.is_file():
            raise FileNotFoundError(f"File non trovato: {self.file_path}")

        self.stop()
        self._stop_event.clear()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(0.35)
        try:
            sock.bind((self.bind_host, self.requested_port))
        except OSError as exc:
            sock.close()
            raise OSError(
                f"Impossibile aprire la porta UDP {self.requested_port} per TFTP: {exc}. "
                "Verifica che non ci sia già un altro server TFTP aperto (es. Tftpd64/3CDaemon) "
                "e su Linux/Windows esegui con i permessi necessari."
            ) from exc

        actual_port = int(sock.getsockname()[1])
        thread = threading.Thread(
            target=self._serve_loop,
            args=(sock,),
            name="LocalTftpServer",
            daemon=True,
        )
        with self._lock:
            self._sock = sock
            self._thread = thread
            self._actual_port = actual_port

        thread.start()
        return actual_port

    def _serve_loop(self, sock: socket.socket) -> None:
        expected_name = self.served_filename
        accepted_lower = {expected_name.lower(), self.file_path.name.lower()}

        while not self._stop_event.is_set():
            try:
                packet, client_addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break

            if len(packet) < 4:
                continue
            opcode = struct.unpack("!H", packet[:2])[0]
            if opcode != OP_RRQ:
                try:
                    sock.sendto(_build_tftp_error(4, "Solo download (RRQ) consentito"), client_addr)
                except OSError:
                    pass
                continue

            try:
                req_name, _mode, options = _parse_rrq(packet)
            except ValueError:
                continue

            clean_req = Path(req_name.replace("\\", "/")).name
            if clean_req.lower() not in accepted_lower:
                self._emit_log(
                    f"Richiesta TFTP da {client_addr[0]} per '{req_name}' ignorata (file attivo: '{expected_name}')."
                )
                try:
                    sock.sendto(_build_tftp_error(1, f"File non trovato: {req_name}"), client_addr)
                except OSError:
                    pass
                continue

            worker = threading.Thread(
                target=self._handle_rrq_session,
                args=(client_addr, options),
                name=f"TftpSession-{client_addr[0]}",
                daemon=True,
            )
            worker.start()

    def _handle_rrq_session(self, client_addr: tuple[str, int], options: dict[str, str]) -> None:
        client_ip = client_addr[0]
        total_size = self.file_path.stat().st_size
        blksize = 512
        timeout_s = 3.0
        oack_pairs: list[tuple[str, str]] = []

        if "blksize" in options:
            try:
                req_blk = int(options["blksize"])
                if 8 <= req_blk <= 1468:
                    blksize = req_blk
                    oack_pairs.append(("blksize", str(blksize)))
            except ValueError:
                pass
        if "tsize" in options:
            oack_pairs.append(("tsize", str(total_size)))
        if "timeout" in options:
            try:
                req_to = int(options["timeout"])
                if 1 <= req_to <= 25:
                    timeout_s = float(req_to)
                    oack_pairs.append(("timeout", str(req_to)))
            except ValueError:
                pass

        alias_note = (
            f" (da '{self.file_path.name}')"
            if self.served_filename.lower() != self.file_path.name.lower()
            else ""
        )
        self._emit_log(
            f"Router {client_ip} connesso in TFTP! Invio '{self.served_filename}'{alias_note} "
            f"({total_size / (1024 * 1024):.2f} MB, blksize={blksize})..."
        )

        sess = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sess.settimeout(timeout_s)
        try:
            sess.bind((self.bind_host, 0))

            # Se il client ha richiesto opzioni (blksize/tsize), invia OACK e attendi ACK(0)
            if oack_pairs:
                oack_pkt = struct.pack("!H", OP_OACK)
                for k, v in oack_pairs:
                    oack_pkt += k.encode("ascii") + b"\x00" + v.encode("ascii") + b"\x00"
                if not self._send_and_wait_ack(sess, client_addr, oack_pkt, expected_block=0):
                    self._emit_log(f"Timeout OACK TFTP con {client_ip}.")
                    return

            sent_bytes = 0
            block_num = 1
            last_pct = -10
            with self.file_path.open("rb") as fp:
                while not self._stop_event.is_set():
                    chunk = fp.read(blksize)
                    pkt = struct.pack("!HH", OP_DATA, block_num & 0xFFFF) + chunk
                    if not self._send_and_wait_ack(sess, client_addr, pkt, expected_block=block_num & 0xFFFF):
                        self._emit_log(f"Trasferimento TFTP interrotto con {client_ip} al blocco {block_num}.")
                        return

                    sent_bytes += len(chunk)
                    self._emit_progress(sent_bytes, total_size)
                    if total_size > 0:
                        pct = int((sent_bytes * 100) / total_size)
                        if pct >= last_pct + 20 or pct == 100:
                            last_pct = pct
                            self._emit_log(f"TFTP verso {client_ip}: {pct}% ({sent_bytes}/{total_size} byte)")

                    if len(chunk) < blksize:
                        break
                    block_num = (block_num + 1) & 0xFFFF

            self._emit_log(f"Download TFTP completato dal router {client_ip}!")
            self._emit_completed(client_ip)
        except OSError as exc:
            self._emit_log(f"Errore sessione TFTP con {client_ip}: {exc}")
        finally:
            try:
                sess.close()
            except OSError:
                pass

    def _send_and_wait_ack(
        self,
        sess: socket.socket,
        client_addr: tuple[str, int],
        packet: bytes,
        expected_block: int,
        max_retries: int = 6,
    ) -> bool:
        for _ in range(max_retries):
            if self._stop_event.is_set():
                return False
            sess.sendto(packet, client_addr)
            while not self._stop_event.is_set():
                try:
                    resp, addr = sess.recvfrom(512)
                except socket.timeout:
                    break
                if addr != client_addr or len(resp) < 4:
                    continue
                op, blk = struct.unpack("!HH", resp[:4])
                if op == OP_ACK and blk == expected_block:
                    return True
                if op == OP_ERROR:
                    return False
        return False

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            sock = self._sock
            thread = self._thread
            self._sock = None
            self._thread = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
