"""Motore console multi-trasporto: Cavo Console Seriale (COM), LAN Telnet, LAN SSH e Simulatore."""

from __future__ import annotations

import queue
import re
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol

from app.auto_login import ConsoleAutoLogin
from app.credentials_manager import CredentialEntry
from app.models import ConnectionSettings

try:
    import serial
    import serial.tools.list_ports
    PYSERIAL_AVAILABLE = True
except ImportError:
    serial = None  # type: ignore[assignment]
    PYSERIAL_AVAILABLE = False

try:
    import paramiko
    PARAMIKO_AVAILABLE = True
except ImportError:
    paramiko = None  # type: ignore[assignment]
    PARAMIKO_AVAILABLE = False

VIRTUAL_PORT_ID = "SIMULATOR://VIRTUAL-CONSOLE"

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

# Costanti protocollo Telnet (RFC 854)
TELNET_IAC = 255
TELNET_DONT = 254
TELNET_DO = 253
TELNET_WONT = 252
TELNET_WILL = 251
TELNET_SB = 250
TELNET_SE = 240


@dataclass
class PortInfo:
    device: str
    description: str
    hwid: str = ""

    @property
    def label(self) -> str:
        if self.device == VIRTUAL_PORT_ID:
            return "SIMULATORE - Console Router Virtuale (Modalità Test)"
        if self.description and self.description.lower() != "n/a":
            return f"{self.device} - {self.description}"
        return self.device


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def list_available_ports(include_simulator: bool = True) -> list[PortInfo]:
    """Elenca le porte seriali COM (Windows) / ttyUSB (Linux) rilevate dal sistema."""
    ports: list[PortInfo] = []
    if PYSERIAL_AVAILABLE:
        for port in sorted(serial.tools.list_ports.comports(), key=lambda p: p.device):
            ports.append(
                PortInfo(
                    device=port.device,
                    description=port.description or "",
                    hwid=port.hwid or "",
                )
            )
    if include_simulator:
        ports.append(
            PortInfo(
                device=VIRTUAL_PORT_ID,
                description="Console Router Virtuale (Test senza cavo)",
                hwid="VIRTUAL",
            )
        )
    return ports


class ConsoleTransport(Protocol):
    is_open: bool

    def read(self, size: int = 1) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    def close(self) -> None: ...
    @property
    def in_waiting(self) -> int: ...


class TelnetTransport:
    """Trasporto Telnet puro Python (socket) per CLI via cavo LAN (es. modem/router ADB)."""

    def __init__(
        self,
        host: str,
        port: int = 23,
        timeout: float = 5.0,
        username: str = "",
        password: str = "",
        auto_login: bool = True,
    ) -> None:
        self.host = host
        self.port = port
        self._username = username
        self._password = password
        self._auto_login = auto_login
        self._sent_user = False
        self._sent_pass = False
        self._sock = socket.create_connection((host, int(port)), timeout=timeout)
        self._sock.settimeout(0.15)
        self.is_open = True

    @property
    def in_waiting(self) -> int:
        return 1

    def _filter_telnet_iac(self, raw: bytes) -> bytes:
        """Gestisce le sequenze di negoziazione Telnet IAC rifiutando opzioni non richieste."""
        out = bytearray()
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b == TELNET_IAC and i + 1 < n:
                cmd = raw[i + 1]
                if cmd == TELNET_IAC:
                    out.append(TELNET_IAC)
                    i += 2
                    continue
                if cmd in (TELNET_DO, TELNET_DONT, TELNET_WILL, TELNET_WONT) and i + 2 < n:
                    opt = raw[i + 2]
                    # Risponde WONT a DO, e DONT a WILL per mantenere sessione raw pulita
                    try:
                        if cmd == TELNET_DO:
                            self._sock.sendall(bytes([TELNET_IAC, TELNET_WONT, opt]))
                        elif cmd == TELNET_WILL:
                            self._sock.sendall(bytes([TELNET_IAC, TELNET_DONT, opt]))
                    except OSError:
                        pass
                    i += 3
                    continue
                if cmd == TELNET_SB:
                    # Salta sub-negoziazione fino a IAC SE
                    j = i + 2
                    while j + 1 < n and not (raw[j] == TELNET_IAC and raw[j + 1] == TELNET_SE):
                        j += 1
                    i = j + 2 if j + 1 < n else n
                    continue
                i += 2
                continue
            out.append(b)
            i += 1
        return bytes(out)

    def _maybe_auto_login(self, clean_bytes: bytes) -> None:
        if not self._username and not self._password:
            return
        low = clean_bytes.decode("utf-8", errors="ignore").lower()
        if not self._sent_user and self._username and any(
            tok in low for tok in ("login:", "username:", "user:")
        ):
            self._sent_user = True
            self.write(f"{self._username}\r\n".encode("utf-8"))
        elif not self._sent_pass and self._password and "password:" in low:
            self._sent_pass = True
            self.write(f"{self._password}\r\n".encode("utf-8"))

    def read(self, size: int = 4096) -> bytes:
        if not self.is_open:
            return b""
        try:
            raw = self._sock.recv(max(1024, size))
            if raw == b"":
                self.is_open = False
                return b""
            clean = self._filter_telnet_iac(raw)
            if clean and self._auto_login:
                self._maybe_auto_login(clean)
            return clean
        except socket.timeout:
            return b""
        except OSError:
            self.is_open = False
            raise

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError("Sessione Telnet chiusa.")
        self._sock.sendall(data)
        return len(data)

    def close(self) -> None:
        self.is_open = False
        try:
            self._sock.close()
        except OSError:
            pass


class SshTransport:
    """Trasporto SSH interattivo (paramiko) per CLI via cavo LAN (ADB / Cisco / Huawei / Aethra)."""

    def __init__(
        self,
        host: str,
        port: int = 22,
        username: str = "admin",
        password: str = "",
        timeout: float = 8.0,
    ) -> None:
        if not PARAMIKO_AVAILABLE:
            raise RuntimeError(
                "Libreria 'paramiko' non installata per SSH via LAN. Eseguire: pip install paramiko"
            )
        self._client = paramiko.SSHClient()
        self._client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self._client.connect(
            hostname=host,
            port=int(port),
            username=username,
            password=password,
            timeout=timeout,
            allow_agent=False,
            look_for_keys=False,
        )
        self._channel = self._client.invoke_shell(term="vt100", width=160, height=48)
        self._channel.settimeout(0.15)
        self.is_open = True

    @property
    def in_waiting(self) -> int:
        return 1 if self._channel.recv_ready() else 0

    def read(self, size: int = 4096) -> bytes:
        if not self.is_open:
            return b""
        if self._channel.closed or self._channel.exit_status_ready():
            self.is_open = False
            return b""
        try:
            if self._channel.recv_ready():
                return self._channel.recv(max(1024, size))
            time.sleep(0.03)
            return b""
        except socket.timeout:
            return b""

    def write(self, data: bytes) -> int:
        if not self.is_open or self._channel.closed:
            raise OSError("Sessione SSH chiusa.")
        self._channel.sendall(data)
        return len(data)

    def close(self) -> None:
        self.is_open = False
        try:
            self._channel.close()
        except Exception:
            pass
        try:
            self._client.close()
        except Exception:
            pass


class VirtualConsoleTransport:
    """Simula una console router realistica per testare flussi, script e UI senza hardware."""

    def __init__(
        self,
        hostname: str = "Router-Lab",
        require_login: bool = False,
        valid_users: dict[str, str] | None = None,
        enable_password: str = "",
        banner: str = "",
        initial_dialog: bool = False,
    ) -> None:
        self.hostname = hostname
        self.mode = "user"  # user | priv | config
        self.is_open = True
        self._rx_queue: queue.Queue[bytes] = queue.Queue()
        self._line_buf = ""
        self._require_login = require_login
        self._valid_users = dict(valid_users or {"admin": "admin"})
        self._enable_password = enable_password
        self._auth_state = "authenticated"
        self._pending_user = ""
        self._enable_attempts = 0

        if initial_dialog:
            self._auth_state = "initial_dialog"
            self._enqueue(
                f"\r\n{banner}\r\n"
                "Would you like to enter the initial configuration dialog? [yes/no]: "
            )
        elif require_login:
            self._auth_state = "wait_user"
            header = f"\r\n{banner}\r\n" if banner else "\r\nUser Access Verification\r\n"
            self._enqueue(f"{header}Username: ")
        else:
            self._enqueue(
                f"\r\n*** Modalità Simulazione Console Attiva ({self.hostname}) ***\r\n"
                f"Pronto a ricevere comandi.\r\n{self._prompt()}"
            )

    def _prompt(self) -> str:
        if self.mode == "config":
            return f"{self.hostname}(config)# "
        if self.mode == "priv":
            return f"{self.hostname}# "
        return f"{self.hostname}> "

    def _enqueue(self, text: str) -> None:
        self._rx_queue.put(text.encode("utf-8"))

    @property
    def in_waiting(self) -> int:
        return 0 if self._rx_queue.empty() else 1

    def read(self, size: int = 1) -> bytes:
        if not self.is_open:
            return b""
        try:
            return self._rx_queue.get(timeout=0.05)
        except queue.Empty:
            return b""

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError("Porta virtuale chiusa.")
        text = data.decode("utf-8", errors="replace")
        for ch in text:
            if ch in ("\r", "\n"):
                cmd = self._line_buf.strip()
                self._line_buf = ""
                if cmd or ch == "\r":
                    self._handle_command(cmd)
            elif ch == "\x03":
                self._line_buf = ""
                self.mode = "priv" if self.mode == "config" else self.mode
                self._enqueue(f"^C\r\n{self._prompt()}")
            else:
                self._line_buf += ch
        return len(data)

    def _handle_command(self, cmd: str) -> None:
        if self._auth_state == "initial_dialog":
            if cmd.lower() in ("no", "n"):
                self._auth_state = "wait_user" if self._require_login else "authenticated"
                if self._require_login:
                    self._enqueue("no\r\nUsername: ")
                else:
                    self._enqueue(f"no\r\n{self._prompt()}")
            else:
                self._enqueue(f"{cmd}\r\nWould you like to enter the initial configuration dialog? [yes/no]: ")
            return

        if self._auth_state == "wait_user":
            self._pending_user = cmd
            self._auth_state = "wait_pass"
            self._enqueue(f"{cmd}\r\nPassword: ")
            return

        if self._auth_state == "wait_pass":
            expected = self._valid_users.get(self._pending_user)
            if expected is not None and cmd == expected:
                self._auth_state = "authenticated"
                self._enqueue(f"\r\n{self._prompt()}")
            else:
                self._auth_state = "wait_user"
                self._enqueue("\r\n% Authentication failed\r\n\r\nUsername: ")
            return

        if self._auth_state == "wait_enable_pass":
            if cmd == self._enable_password:
                self._auth_state = "authenticated"
                self._enable_attempts = 0
                self.mode = "priv"
                self._enqueue(f"\r\n{self._prompt()}")
            else:
                self._enable_attempts += 1
                if self._enable_attempts >= 3:
                    self._enable_attempts = 0
                    self._auth_state = "authenticated"
                    self._enqueue(f"\r\n% Bad secrets\r\n{self._prompt()}")
                else:
                    self._enqueue("\r\nPassword: ")
            return

        low = cmd.lower()
        out_lines: list[str] = [cmd]

        if low in ("enable", "en"):
            if self._enable_password and self.mode == "user":
                self._auth_state = "wait_enable_pass"
                self._enable_attempts = 0
                self._enqueue(f"{cmd}\r\nPassword: ")
                return
            self.mode = "priv"
        elif low in ("configure terminal", "conf t", "system-view", "configure"):
            self.mode = "config"
            out_lines.append("Enter configuration commands, one per line. End with CNTL/Z.")
        elif low in ("end", "return"):
            self.mode = "priv"
        elif low == "exit":
            self.mode = "priv" if self.mode == "config" else "user"
        elif low.startswith("hostname ") or low.startswith("sysname "):
            parts = cmd.split(maxsplit=1)
            if len(parts) == 2 and parts[1].strip():
                self.hostname = parts[1].strip()
        elif low.startswith("dir ") or low.startswith("/file print") or low.startswith("show storage"):
            out_lines.extend([
                "Directory of usbflash0:/",
                "    1  -rw-    48291840  Dec 02 2026 10:15:00  router-os-v17.9.4a.bin",
                "    2  -rw-    12450112  Nov 20 2026 09:00:00  firmware-update-latest.bin",
                "1945000000 bytes total (1884258048 bytes free)",
            ])
        elif low.startswith(("copy ", "archive ", "startup ", "firmware ", "system upgrade")):
            out_lines.extend([
                "Avvio trasferimento/aggiornamento da USB...",
                "!!!!!!!!!!!!!!!!!!!!!!!! [OK - 48291840 bytes]",
                "Verifica checksum immagine: SUPERATA.",
            ])
        elif low in ("write memory", "wr", "save", "commit") or low.startswith("/system backup"):
            out_lines.append("Building configuration... [OK]")
        elif low in ("reload", "reboot", "/system reboot"):
            out_lines.append("Richiesta di riavvio ricevuta (simulazione).")
        elif low.startswith(("show running-config", "display current-configuration", "/export")):
            out_lines.extend([
                "!",
                f"hostname {self.hostname}",
                "interface Vlan1",
                " ip address 192.168.1.1 255.255.255.0",
                "!",
                "end",
            ])
        elif cmd:
            out_lines.append(f"[OK] Applicato: {cmd}")

        self._enqueue("\r\n".join(out_lines) + "\r\n" + self._prompt())

    def close(self) -> None:
        self.is_open = False


class SerialConsoleEngine:
    """Gestisce connessione (COM Seriale / LAN Telnet / LAN SSH), lettura asincrona, log e script."""

    def __init__(
        self,
        on_data: Callable[[str], None] | None = None,
        on_status: Callable[[bool, str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_login_event: Callable[[str], None] | None = None,
    ) -> None:
        self.on_data = on_data
        self.on_status = on_status
        self.on_error = on_error
        self.on_login_event = on_login_event

        self._transport: ConsoleTransport | None = None
        self._settings = ConnectionSettings()
        self._lock = threading.RLock()
        self._stop_read = threading.Event()
        self._reader_pause_req = threading.Event()
        self._reader_is_paused = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._auto_login: ConsoleAutoLogin | None = None
        self._received_any_data = threading.Event()

        self._script_thread: threading.Thread | None = None
        self._script_cancel = threading.Event()
        self._script_pause = threading.Event()
        self._script_pause.set()

        self._pager_prompts: list[str] = ["--More--", "-- More --", "---- More ----"]
        self._pager_key: str = " "
        self._auto_pager: bool = True

        self._log_buffer: list[str] = []
        self._log_file_path: Path | None = None

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._transport is not None and bool(self._transport.is_open)

    @property
    def is_sending_script(self) -> bool:
        return self._script_thread is not None and self._script_thread.is_alive()

    @property
    def current_settings(self) -> ConnectionSettings:
        return self._settings

    def set_pager_config(self, prompts: list[str], continue_key: str = " ", enabled: bool = True) -> None:
        self._pager_prompts = list(prompts)
        self._pager_key = continue_key
        self._auto_pager = enabled

    def connect(
        self,
        settings: ConnectionSettings,
        log_dir: Path | None = None,
        credentials_candidates: list[CredentialEntry] | None = None,
        all_credentials: list[CredentialEntry] | None = None,
        enter_privileged: list[str] | None = None,
        custom_transport: ConsoleTransport | None = None,
    ) -> None:
        if self.is_connected:
            self.disconnect()

        mode = (settings.mode or "serial").lower()
        transport: ConsoleTransport
        target_label: str
        log_tag: str

        # Prepara l'elenco credenziali (manuali + file password)
        effective_candidates: list[CredentialEntry] = list(credentials_candidates or [])
        if settings.username or settings.password or settings.enable_password:
            manual = CredentialEntry(
                name="Credenziali inserite manualmente",
                profile_id="*",
                vendor="Manuale",
                state="any",
                username=settings.username,
                password=settings.password,
                enable_password=settings.enable_password,
                priority=0,
            )
            key_m = (manual.username, manual.password, manual.enable_password)
            if not any((c.username, c.password, c.enable_password) == key_m for c in effective_candidates):
                effective_candidates.insert(0, manual)

        ssh_matched_cred: CredentialEntry | None = None

        if custom_transport is not None:
            transport = custom_transport
            target_label = "Console Personalizzata"
            log_tag = "custom"
        elif mode == "telnet":
            host = settings.host.strip()
            if not host:
                raise ValueError("Inserire l'indirizzo IP del router/modem per la connessione Telnet via LAN.")
            tcp_port = int(settings.tcp_port or 23)
            try:
                transport = TelnetTransport(
                    host=host,
                    port=tcp_port,
                    username=settings.username,
                    password=settings.password,
                    auto_login=False,  # Gestito da ConsoleAutoLogin unificato
                )
            except Exception as exc:
                raise RuntimeError(f"Impossibile connettersi via Telnet a {host}:{tcp_port}: {exc}") from exc
            target_label = f"LAN Telnet {host}:{tcp_port}"
            log_tag = f"telnet_{host}_{tcp_port}"

        elif mode == "ssh":
            host = settings.host.strip()
            if not host:
                raise ValueError("Inserire l'indirizzo IP del router/modem per la connessione SSH via LAN.")
            tcp_port = int(settings.tcp_port or 22)
            ssh_attempts = (
                effective_candidates
                if settings.auto_login and effective_candidates
                else [
                    CredentialEntry(
                        name="Manuale",
                        username=settings.username or "admin",
                        password=settings.password,
                        enable_password=settings.enable_password,
                    )
                ]
            )
            last_exc: Exception | None = None
            connected_ssh: SshTransport | None = None
            for idx, cand in enumerate(ssh_attempts, start=1):
                if self.on_login_event and len(ssh_attempts) > 1:
                    self.on_login_event(
                        f"Auto-Login SSH [{idx}/{len(ssh_attempts)}] ({cand.name}): tentativo utente '{cand.username}'..."
                    )
                try:
                    connected_ssh = SshTransport(
                        host=host,
                        port=tcp_port,
                        username=cand.username or "admin",
                        password=cand.password,
                    )
                    ssh_matched_cred = cand
                    break
                except Exception as exc:
                    last_exc = exc
                    # Se non è un errore di autenticazione (es. host irraggiungibile), interrompi subito
                    if PARAMIKO_AVAILABLE and not isinstance(exc, paramiko.AuthenticationException):
                        break
            if connected_ssh is None:
                raise RuntimeError(f"Impossibile connettersi via SSH a {host}:{tcp_port}: {last_exc}") from last_exc
            transport = connected_ssh
            used_user = ssh_matched_cred.username if ssh_matched_cred else settings.username
            target_label = f"LAN SSH {used_user}@{host}:{tcp_port}"
            log_tag = f"ssh_{host}_{tcp_port}"
            if self.on_login_event and ssh_matched_cred and len(ssh_attempts) > 1:
                self.on_login_event(f"Auto-Login SSH riuscito con '{ssh_matched_cred.name}'!")

        else:
            if not settings.port:
                raise ValueError("Selezionare una porta COM prima di connettersi.")
            if settings.port == VIRTUAL_PORT_ID:
                transport = VirtualConsoleTransport()
                target_label = "Simulatore Console Virtuale"
                log_tag = "simulator"
            else:
                if not PYSERIAL_AVAILABLE:
                    raise RuntimeError(
                        "Libreria 'pyserial' non installata. Eseguire: pip install pyserial"
                    )
                parity_map = {
                    "N": serial.PARITY_NONE,
                    "E": serial.PARITY_EVEN,
                    "O": serial.PARITY_ODD,
                    "M": serial.PARITY_MARK,
                    "S": serial.PARITY_SPACE,
                }
                stopbits_map = {
                    1: serial.STOPBITS_ONE,
                    1.5: serial.STOPBITS_ONE_POINT_FIVE,
                    2: serial.STOPBITS_TWO,
                }
                try:
                    transport = serial.Serial(
                        port=settings.port,
                        baudrate=int(settings.baudrate),
                        bytesize=int(settings.bytesize),
                        parity=parity_map.get(settings.parity.upper(), serial.PARITY_NONE),
                        stopbits=stopbits_map.get(settings.stopbits, serial.STOPBITS_ONE),
                        xonxoff=bool(settings.xonxoff),
                        rtscts=bool(settings.rtscts),
                        timeout=settings.timeout,
                        write_timeout=2.0,
                    )
                except Exception as exc:
                    raise RuntimeError(f"Impossibile aprire {settings.port}: {exc}") from exc
                target_label = f"{settings.port} ({settings.baudrate} baud)"
                log_tag = settings.port

        # Configura Auto-Login unificato (Serial COM, Telnet, SSH enable, Simulatore)
        auto_login_obj: ConsoleAutoLogin | None = None
        should_enable_auto_login = bool(settings.auto_login) and (
            bool(effective_candidates) or bool(enter_privileged)
        )
        # Non attivare sul simulatore standard senza login per non interferire coi test base,
        # a meno che non siano state passate credenziali o un trasporto custom.
        if settings.port == VIRTUAL_PORT_ID and custom_transport is None and not effective_candidates:
            should_enable_auto_login = False

        if should_enable_auto_login:
            if ssh_matched_cred is not None:
                effective_candidates = [ssh_matched_cred, *[c for c in effective_candidates if c != ssh_matched_cred]]
            auto_login_obj = ConsoleAutoLogin(
                candidates=effective_candidates,
                enter_privileged=enter_privileged,
                auto_enable=True,
                send_line=self._safe_auto_login_send,
                on_event=self.on_login_event,
                all_known_credentials=all_credentials or effective_candidates,
            )

        with self._lock:
            self._transport = transport
            self._settings = settings
            self._auto_login = auto_login_obj
            self._stop_read.clear()
            self._received_any_data.clear()
            self._log_buffer.clear()

            if log_dir:
                log_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                safe_tag = re.sub(r"[^A-Za-z0-9_-]+", "_", log_tag)
                self._log_file_path = log_dir / f"console_{safe_tag}_{stamp}.log"
            else:
                self._log_file_path = None

        self._reader_thread = threading.Thread(
            target=self._read_loop,
            name="ConsoleReaderThread",
            daemon=True,
        )
        self._reader_thread.start()

        # Su cavo console COM fisico, se il router resta silenzioso invia un Invio dopo 0.4s per risvegliare il prompt
        if mode == "serial" and settings.port != VIRTUAL_PORT_ID and custom_transport is None and settings.auto_login:
            threading.Thread(target=self._delayed_wakeup_enter, daemon=True).start()

        if self.on_status:
            self.on_status(True, f"Connesso a {target_label}")

    def _safe_auto_login_send(self, line: str) -> None:
        try:
            self.send_line(line)
        except Exception:
            pass

    def _delayed_wakeup_enter(self) -> None:
        if not self._received_any_data.wait(timeout=0.45):
            if self.is_connected and not self._stop_read.is_set():
                try:
                    self.send_enter()
                except Exception:
                    pass

    def trigger_auto_login(self) -> None:
        """Riattiva manualmente l'auto-login (es. dopo un riavvio del modem) e invia Invio."""
        with self._lock:
            auto_login = self._auto_login
        if auto_login is not None:
            auto_login.reset()
        if self.is_connected:
            self.send_enter()

    def disconnect(self) -> None:
        self.cancel_script()
        self._stop_read.set()
        with self._lock:
            transport = self._transport
            self._transport = None
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=1.0)
        self._reader_thread = None
        if self.on_status:
            self.on_status(False, "Disconnesso")

    def _read_loop(self) -> None:
        while not self._stop_read.is_set():
            if self._reader_pause_req.is_set():
                self._reader_is_paused.set()
                time.sleep(0.02)
                continue
            self._reader_is_paused.clear()
            with self._lock:
                transport = self._transport
            if transport is None or not transport.is_open:
                break
            try:
                waiting = getattr(transport, "in_waiting", 0)
                chunk = transport.read(max(1, min(waiting, 4096)))
                if chunk:
                    self._received_any_data.set()
                    text = strip_ansi(chunk.decode("utf-8", errors="replace"))
                    self._record_log(text)
                    if self.on_data:
                        self.on_data(text)
                    if self._auto_pager and any(p in text for p in self._pager_prompts):
                        self.send_raw(self._pager_key.encode("utf-8"))
                    with self._lock:
                        auto_login = self._auto_login
                    if auto_login is not None and auto_login.is_active:
                        auto_login.feed(text)
            except Exception as exc:
                if not self._stop_read.is_set():
                    if self.on_error:
                        self.on_error(f"Errore lettura console: {exc}")
                    self.disconnect()
                break

    def _record_log(self, text: str) -> None:
        self._log_buffer.append(text)
        if self._log_file_path:
            try:
                with self._log_file_path.open("a", encoding="utf-8") as fp:
                    fp.write(text)
            except OSError:
                pass

    def get_session_log(self) -> str:
        return "".join(self._log_buffer)

    def clear_session_log(self) -> None:
        self._log_buffer.clear()

    def send_raw(self, data: bytes) -> None:
        with self._lock:
            if self._transport is None or not self._transport.is_open:
                raise RuntimeError("Nessuna connessione console attiva.")
            self._transport.write(data)

    def send_line(self, line: str) -> None:
        ending = self._settings.line_ending or "\r\n"
        payload = f"{line}{ending}".encode("utf-8")
        self.send_raw(payload)

    def send_ctrl_c(self) -> None:
        self.send_raw(b"\x03")

    def send_enter(self) -> None:
        self.send_line("")

    def acquire_binary_transport(self) -> ConsoleTransport:
        """Sospende temporaneamente il lettore console e restituisce il trasporto raw per XMODEM."""
        with self._lock:
            transport = self._transport
        if transport is None or not transport.is_open:
            raise RuntimeError("Nessuna connessione console attiva. Connetti prima la porta COM.")
        self._reader_is_paused.clear()
        self._reader_pause_req.set()
        self._reader_is_paused.wait(timeout=0.6)
        return transport

    def release_binary_transport(self) -> None:
        """Ripristina la lettura normale del terminale dopo un trasferimento XMODEM."""
        self._reader_pause_req.clear()
        self._reader_is_paused.clear()

    def send_script(
        self,
        lines: list[str],
        delay_ms: int | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        on_finished: Callable[[bool, str], None] | None = None,
    ) -> None:
        """Invia una lista di comandi riga per riga in un thread dedicato."""
        if not self.is_connected:
            raise RuntimeError("Connettere prima il router (Cavo Console COM, LAN Telnet/SSH o Simulatore).")
        if self.is_sending_script:
            raise RuntimeError("È già in corso l'invio di un altro script. Attendere o interrompere.")

        effective_delay = self._settings.line_delay_ms if delay_ms is None else max(0, int(delay_ms))
        self._script_cancel.clear()
        self._script_pause.set()

        def _worker() -> None:
            total = len(lines)
            try:
                for idx, line in enumerate(lines, start=1):
                    while not self._script_pause.is_set():
                        if self._script_cancel.is_set():
                            break
                        time.sleep(0.05)

                    if self._script_cancel.is_set():
                        if on_finished:
                            on_finished(False, f"Invio interrotto dall'utente alla riga {idx - 1}/{total}.")
                        return

                    self.send_line(line)
                    if on_progress:
                        on_progress(idx, total, line)
                    if effective_delay > 0 and idx < total:
                        slept = 0.0
                        target = effective_delay / 1000.0
                        while slept < target and not self._script_cancel.is_set():
                            step = min(0.05, target - slept)
                            time.sleep(step)
                            slept += step

                if on_finished:
                    on_finished(True, f"Completato invio di {total} comandi.")
            except Exception as exc:
                if on_finished:
                    on_finished(False, f"Errore durante l'invio: {exc}")

        self._script_thread = threading.Thread(target=_worker, name="ConsoleScriptSender", daemon=True)
        self._script_thread.start()

    def pause_script(self) -> None:
        self._script_pause.clear()

    def resume_script(self) -> None:
        self._script_pause.set()

    def cancel_script(self) -> None:
        self._script_cancel.set()
        self._script_pause.set()
