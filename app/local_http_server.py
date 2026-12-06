"""Server HTTP locale temporaneo (singolo file) per aggiornamento firmware/config via SSH/CLI (es. ADB firmwareFromHttp)."""

from __future__ import annotations

import errno
import socket
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable


def detect_local_ip_for_target(target_host: str = "192.168.1.1") -> str:
    """Rileva l'indirizzo IP locale del PC sulla scheda di rete che raggiunge il modem."""
    host = (target_host or "192.168.1.1").strip()
    for probe in (host, "192.168.1.1", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.5)
                sock.connect((probe, 80))
                ip = sock.getsockname()[0]
                if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                    return ip
        except OSError:
            continue

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                return ip
    except OSError:
        pass

    return "192.168.1.10"


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class SingleFileHttpServer:
    """Espone in sola lettura un singolo file locale via HTTP per il download dal modem."""

    def __init__(
        self,
        file_path: Path,
        port: int = 8088,
        bind_host: str = "0.0.0.0",
        on_log: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        on_completed: Callable[[str], None] | None = None,
    ) -> None:
        self.file_path = Path(file_path)
        self.requested_port = int(port)
        self.bind_host = bind_host
        self.on_log = on_log
        self.on_progress = on_progress
        self.on_completed = on_completed

        self._httpd: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._actual_port: int = self.requested_port

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._httpd is not None

    @property
    def port(self) -> int:
        with self._lock:
            return self._actual_port

    def build_url(self, local_ip: str) -> str:
        ip = local_ip.strip() or "192.168.1.10"
        encoded_name = urllib.parse.quote(self.file_path.name)
        return f"http://{ip}:{self.port}/{encoded_name}"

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
        """Avvia il server HTTP locale in background e restituisce la porta effettiva in ascolto."""
        if not self.file_path.is_file():
            raise FileNotFoundError(f"File firmware non trovato: {self.file_path}")

        self.stop()

        parent = self
        file_path = self.file_path
        expected_name = file_path.name
        expected_encoded = urllib.parse.quote(expected_name)

        class _SingleFileHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def _is_allowed_path(self) -> bool:
                parsed = urllib.parse.urlsplit(self.path).path.lstrip("/")
                decoded = urllib.parse.unquote(parsed)
                return parsed in ("", expected_name, expected_encoded) or decoded == expected_name

            def do_HEAD(self) -> None:
                if not self._is_allowed_path():
                    self.send_error(HTTPStatus.NOT_FOUND, "File non trovato")
                    return
                size = file_path.stat().st_size
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Connection", "close")
                self.end_headers()
                parent._emit_log(f"Richiesta HEAD da {self.client_address[0]} ({expected_name}, {size} byte)")

            def do_GET(self) -> None:
                client_ip = self.client_address[0]
                if not self._is_allowed_path():
                    parent._emit_log(f"Richiesta ignorata (404) da {client_ip}: {self.path}")
                    self.send_error(HTTPStatus.NOT_FOUND, "File non trovato")
                    return

                size = file_path.stat().st_size
                parent._emit_log(
                    f"Modem {client_ip} connesso! Avvio invio '{expected_name}' ({size / (1024 * 1024):.2f} MB)..."
                )
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{expected_name}"')
                self.send_header("Content-Length", str(size))
                self.send_header("Connection", "close")
                self.end_headers()

                sent = 0
                last_pct = -10
                chunk_size = 64 * 1024
                try:
                    with file_path.open("rb") as fp:
                        while True:
                            chunk = fp.read(chunk_size)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            sent += len(chunk)
                            parent._emit_progress(sent, size)
                            if size > 0:
                                pct = int((sent * 100) / size)
                                if pct >= last_pct + 20 or pct == 100:
                                    last_pct = pct
                                    parent._emit_log(f"Trasferimento verso {client_ip}: {pct}% ({sent}/{size} byte)")
                    self.wfile.flush()
                    parent._emit_log(f"Download completato dal modem {client_ip}! Attendi verifica/riavvio del modem.")
                    parent._emit_completed(client_ip)
                except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                    parent._emit_log(f"Connessione chiusa dal modem {client_ip} a {sent}/{size} byte: {exc}")

        try:
            httpd = _QuietThreadingHTTPServer((self.bind_host, self.requested_port), _SingleFileHandler)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE and self.requested_port != 0:
                httpd = _QuietThreadingHTTPServer((self.bind_host, 0), _SingleFileHandler)
                self._emit_log(
                    f"Porta {self.requested_port} già occupata: assegnata automaticamente porta {httpd.server_address[1]}."
                )
            else:
                raise

        actual_port = int(httpd.server_address[1])
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.25},
            name="LocalFirmwareHttpServer",
            daemon=True,
        )
        with self._lock:
            self._httpd = httpd
            self._thread = thread
            self._actual_port = actual_port

        thread.start()
        return actual_port

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None

        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
