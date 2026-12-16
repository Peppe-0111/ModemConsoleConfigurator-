"""Motore console multi-trasporto: Cavo Console Seriale (COM), LAN Telnet, LAN SSH e Simulatore."""

from __future__ import annotations

import codecs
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

# Regex e helper per il rilevamento del prompt CLI e conferme interattive (Huawei/Cisco/Aethra/ADB/Imola/MikroTik/TP-Link)
_NON_PROMPT_TOKENS = {
    "[ok]",
    "[done]",
    "[confirm]",
    "[y/n]",
    "[yes/no]",
    "[fail]",
    "[failed]",
    "[error]",
    "<empty>",
}

CLI_PROMPT_RE = re.compile(
    r"^(?:"
    r"<[A-Za-z0-9][A-Za-z0-9_.\-@/()]{0,62}>"
    r"|\[~?[A-Za-z0-9][A-Za-z0-9_.\-@/()]{0,62}\]"
    r"|\[[A-Za-z0-9_.\-@/()]{1,62}\]\s*>"
    r"|[A-Za-z0-9][A-Za-z0-9_.\-@/()~:$]{0,62}[>#]"
    r")$"
)

YES_NO_PROMPT_RE = re.compile(
    r"(?:\[y/n\]|\(y/n\)|\[yes/no\]|\(yes/no\))\s*:?\s*$",
    re.IGNORECASE,
)
CONFIRM_ENTER_PROMPT_RE = re.compile(
    r"(?:\[confirm\]"
    r"|destination\s+filename\s*\[[^\]]*\]\s*\?"
    r"|address\s+or\s+name\s+of\s+remote\s+host\s*\[[^\]]*\]\s*\?"
    r"|source\s+filename\s*\[[^\]]*\]\s*\?)\s*$",
    re.IGNORECASE,
)

TRANSFER_COMMAND_PREFIXES = (
    "copy ",
    "tftp ",
    "download ",
    "archive download-sw",
    "firmware upgrade",
    "firmwarefromhttp",
    "firmwarefromtftp",
    "configurationfromhttp",
    "configuration load",
    "loadconfigscript",
    "/import ",
    "/system backup load",
)

LONG_APPLY_COMMAND_PREFIXES = (
    "startup system-software",
    "startup patch",
    "startup saved-configuration",
    "patch load",
    "patch active",
    "patch run",
    "boot system",
    "/system routerboard upgrade",
    "reset saved-configuration",
)

TRANSFER_ERROR_PATTERNS = (
    "error: failed",
    "error: the file",
    "error: no enough",
    "error: not enough",
    "error: tftp",
    "error: invalid",
    "error: open",
    "error: can't",
    "error: cannot",
    "tftp: timeout",
    "tftp failed",
    "transfer failed",
    "failed to transfer",
    "failed to copy",
    "%error opening",
    "%error copying",
    "%error reading",
    "%error writing",
    "not enough space",
    "no space left",
    "file not found",
    "no such file",
    "download failed",
    "connection timed out",
)


def is_confirmation_line(line: str) -> bool:
    """Riconosce risposte brevi di conferma in uno script (Y/N/Yes/No o Invio vuoto)."""
    return line.strip().lower() in ("", "y", "yes", "n", "no")


def is_transfer_command(line: str) -> bool:
    """Restituisce True se il comando avvia un trasferimento file (USB/TFTP/HTTP/download)."""
    low = line.strip().lower()
    return any(low.startswith(p) for p in TRANSFER_COMMAND_PREFIXES)


def is_transfer_or_long_command(line: str) -> bool:
    """Restituisce True se il comando richiede attesa del ritorno del prompt CLI prima di proseguire."""
    low = line.strip().lower()
    if not low:
        return False
    if is_transfer_command(low):
        return True
    if any(low.startswith(p) for p in LONG_APPLY_COMMAND_PREFIXES):
        return True
    if low in ("save", "write", "wr", "write memory", "write mem", "write erase", "configsave", "display startup"):
        return True
    if low.startswith(("save ", "display startup ")):
        return True
    return False


def is_reboot_command(line: str) -> bool:
    """Restituisce True se il comando riavvia il modem/router."""
    low = line.strip().lower()
    if not low:
        return False
    return (
        low in ("reload", "reboot", "restart", "/system reboot")
        or low.startswith(("reload ", "reboot ", "restart "))
    )


def script_contains_reboot(lines: list[str]) -> bool:
    """Verifica se una lista di comandi contiene già un comando di riavvio."""
    return any(is_reboot_command(line) for line in lines)


def _last_line_tail(buf: str) -> str:
    if not buf:
        return ""
    return re.split(r"[\r\n]", buf)[-1].strip()


def has_cli_prompt(buf: str) -> bool:
    """Verifica se il buffer console termina su un prompt CLI pronto a ricevere un nuovo comando."""
    if not buf or ("\n" not in buf and "\r" not in buf):
        return False
    tail = _last_line_tail(buf)
    if not tail or len(tail) > 68:
        return False
    if tail.lower() in _NON_PROMPT_TOKENS:
        return False
    if ": " in tail:
        return False
    return bool(CLI_PROMPT_RE.match(tail))


def has_confirmation_prompt(buf: str) -> bool:
    """Verifica se il buffer console è in attesa di una conferma [Y/N] / [confirm] / Destination filename."""
    tail = _last_line_tail(buf)
    if not tail:
        return False
    return bool(YES_NO_PROMPT_RE.search(tail) or CONFIRM_ENTER_PROMPT_RE.search(tail))


def is_safe_auto_confirm_prompt(tail: str, cmd: str = "") -> str | None:
    """Restituisce la risposta sicura ('Y', 'yes', '') per prompt di sovrascrittura/conferma, o None."""
    if not tail:
        return None
    low = tail.lower()
    # Mai confermare automaticamente operazioni distruttive non esplicite (es. Erase flash Cisco)
    if any(danger in low for danger in ("erase", "format", "factory", "delete")):
        return None

    if YES_NO_PROMPT_RE.search(tail):
        safe_hints = (
            "overwrite",
            "over write",
            "already exists",
            "exist",
            "continue",
            "are you sure",
            "copy ",
            "patch",
            "save",
        )
        if any(h in low for h in safe_hints):
            return "yes" if ("yes/no" in low) else "Y"
        return None

    if CONFIRM_ENTER_PROMPT_RE.search(tail):
        if any(h in low for h in ("destination filename", "over write", "overwrite", "proceed")):
            return ""
        return None

    return None


def detect_command_error(buf: str, is_transfer: bool = False) -> str | None:
    """Rileva errori chiari del router durante un trasferimento/comando critico."""
    if not buf:
        return None
    low = buf.lower()
    patterns = TRANSFER_ERROR_PATTERNS
    if not is_transfer:
        patterns = (
            "error: failed",
            "error: the file",
            "error: invalid",
            "file not found",
            "no such file",
            "%error",
        )
    for pat in patterns:
        if pat in low:
            for line in buf.splitlines():
                if pat in line.lower():
                    return line.strip()
            return pat
    return None

# Costanti protocollo Telnet (RFC 854)
TELNET_IAC = 255
TELNET_DONT = 254
TELNET_DO = 253
TELNET_WONT = 252
TELNET_WILL = 251
TELNET_SB = 250
TELNET_BRK = 243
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

    def send_break(self, duration: float = 0.25) -> None:
        if not self.is_open:
            raise OSError("Sessione Telnet chiusa.")
        self._sock.sendall(bytes([TELNET_IAC, TELNET_BRK]))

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

    def send_break(self, duration: float = 0.25) -> None:
        if not self.is_open or self._channel.closed:
            raise OSError("Sessione SSH chiusa.")
        self._channel.sendall(b"\x03")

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
        self._esc_buf = ""
        self._last_was_cr = False
        self._history: list[str] = []
        self._history_idx: int = 0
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

    def _is_password_mode(self) -> bool:
        return self._auth_state in ("wait_pass", "wait_enable_pass")

    def _replace_current_line(self, new_text: str) -> None:
        self._line_buf = new_text
        self._enqueue(f"\r{self._prompt()}{new_text}\x1b[K")

    def send_break(self, duration: float = 0.25) -> None:
        if not self.is_open:
            raise OSError("Porta virtuale chiusa.")
        self._line_buf = ""
        self._enqueue(f"\r\n[BREAK]\r\n{self._prompt()}")

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError("Porta virtuale chiusa.")
        text = data.decode("utf-8", errors="replace")
        echo_buf: list[str] = []

        def flush_echo() -> None:
            if echo_buf:
                self._enqueue("".join(echo_buf))
                echo_buf.clear()

        for ch in text:
            # Gestisce sequenze escape frecce Su/Giù (\x1b[A, \x1b[B) per cronologia live
            if self._esc_buf:
                self._esc_buf += ch
                if len(self._esc_buf) == 2 and ch != "[":
                    self._esc_buf = ""
                elif len(self._esc_buf) >= 3:
                    seq = self._esc_buf
                    self._esc_buf = ""
                    if not self._is_password_mode() and self._auth_state == "authenticated":
                        if seq == "\x1b[A" and self._history:
                            flush_echo()
                            self._history_idx = max(0, self._history_idx - 1)
                            self._replace_current_line(self._history[self._history_idx])
                        elif seq == "\x1b[B" and self._history:
                            flush_echo()
                            if self._history_idx < len(self._history) - 1:
                                self._history_idx += 1
                                self._replace_current_line(self._history[self._history_idx])
                            else:
                                self._history_idx = len(self._history)
                                self._replace_current_line("")
                continue

            if ch == "\x1b":
                self._esc_buf = "\x1b"
                continue

            if ch == "\r":
                flush_echo()
                self._last_was_cr = True
                cmd = self._line_buf.strip()
                self._line_buf = ""
                self._handle_command(cmd)
            elif ch == "\n":
                if self._last_was_cr:
                    self._last_was_cr = False
                    continue
                flush_echo()
                cmd = self._line_buf.strip()
                self._line_buf = ""
                self._handle_command(cmd)
            elif ch in ("\x08", "\x7f"):
                self._last_was_cr = False
                if self._line_buf:
                    self._line_buf = self._line_buf[:-1]
                    if not self._is_password_mode():
                        echo_buf.append("\x08 \x08")
            elif ch == "\x03":
                flush_echo()
                self._last_was_cr = False
                self._line_buf = ""
                self.mode = "priv" if self.mode == "config" else self.mode
                self._enqueue(f"^C\r\n{self._prompt()}")
            elif ch == "\x1a":
                flush_echo()
                self._last_was_cr = False
                self._line_buf = ""
                if self.mode == "config":
                    self.mode = "priv"
                self._enqueue(f"^Z\r\n{self._prompt()}")
            elif ch == "?" and self._auth_state == "authenticated":
                flush_echo()
                self._last_was_cr = False
                help_lines = (
                    "?\r\n"
                    "Comandi simulatore disponibili:\r\n"
                    "  enable               Modalità privilegiata\r\n"
                    "  configure terminal   Modalità configurazione\r\n"
                    "  hostname <nome>      Cambia hostname router\r\n"
                    "  show running-config  Mostra configurazione attiva\r\n"
                    "  dir usbflash0:       Elenca file su USB\r\n"
                    "  write memory / save  Salva configurazione\r\n"
                    "  end / exit           Esci dal contesto corrente\r\n"
                    "  reload / reboot      Simula riavvio\r\n"
                    f"{self._prompt()}{self._line_buf}"
                )
                self._enqueue(help_lines)
            elif ch == "\t" and self._auth_state == "authenticated":
                flush_echo()
                self._last_was_cr = False
                prefix = self._line_buf.lower()
                known = [
                    "enable",
                    "configure terminal",
                    "show running-config",
                    "display current-configuration",
                    "write memory",
                    "hostname ",
                    "dir usbflash0:",
                    "reload",
                    "reboot",
                    "exit",
                    "end",
                ]
                matches = [c for c in known if prefix and c.startswith(prefix)]
                if len(matches) == 1:
                    rest = matches[0][len(self._line_buf) :]
                    self._line_buf += rest
                    echo_buf.append(rest)
            else:
                self._last_was_cr = False
                if ord(ch) >= 32:
                    self._line_buf += ch
                    if not self._is_password_mode():
                        echo_buf.append(ch)
        flush_echo()
        return len(data)

    def _handle_command(self, cmd: str) -> None:
        if self._auth_state == "initial_dialog":
            if cmd.lower() in ("no", "n"):
                self._auth_state = "wait_user" if self._require_login else "authenticated"
                if self._require_login:
                    self._enqueue("\r\nUsername: ")
                else:
                    self._enqueue(f"\r\n{self._prompt()}")
            else:
                self._enqueue("\r\nWould you like to enter the initial configuration dialog? [yes/no]: ")
            return

        if self._auth_state == "wait_user":
            self._pending_user = cmd
            self._auth_state = "wait_pass"
            self._enqueue("\r\nPassword: ")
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

        if cmd and (not self._history or self._history[-1] != cmd):
            self._history.append(cmd)
        self._history_idx = len(self._history)

        low = cmd.lower()
        out_lines: list[str] = []

        if low in ("enable", "en"):
            if self._enable_password and self.mode == "user":
                self._auth_state = "wait_enable_pass"
                self._enable_attempts = 0
                self._enqueue("\r\nPassword: ")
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
        elif low.startswith(("copy ", "archive ", "startup ", "firmware ", "system upgrade", "tftp ", "download ", "patch ")):
            out_lines.extend([
                "Avvio trasferimento/aggiornamento...",
                "!!!!!!!!!!!!!!!!!!!!!!!! [OK - 48291840 bytes]",
                "Verifica checksum immagine: SUPERATA.",
            ])
        elif low in ("write memory", "wr", "save", "commit") or low.startswith("/system backup"):
            out_lines.append("Building configuration... [OK]")
        elif is_reboot_command(cmd):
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

        body = ("\r\n" + "\r\n".join(out_lines)) if out_lines else ""
        self._enqueue(f"{body}\r\n{self._prompt()}")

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
        on_raw_data: Callable[[str], None] | None = None,
    ) -> None:
        self.on_data = on_data
        self.on_raw_data = on_raw_data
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
        self._script_running: bool = False
        self._script_cancel = threading.Event()
        self._script_pause = threading.Event()
        self._script_pause.set()
        self._script_force_continue = threading.Event()
        self._rx_cond = threading.Condition()
        self._rx_wait_buf: str = ""
        self._rx_seq: int = 0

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
        with self._lock:
            return self._script_running

    @property
    def current_settings(self) -> ConnectionSettings:
        return self._settings

    def set_pager_config(self, prompts: list[str], continue_key: str = " ", enabled: bool = True) -> None:
        self._pager_prompts = list(prompts)
        self._pager_key = continue_key
        self._auto_pager = enabled

    def set_auto_pager(self, enabled: bool) -> None:
        self._auto_pager = bool(enabled)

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
        with self._rx_cond:
            self._rx_cond.notify_all()
        if self.on_status:
            self.on_status(False, "Disconnesso")

    def _read_loop(self) -> None:
        utf8_decoder = codecs.getincrementaldecoder("utf-8")("replace")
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
                    raw_text = utf8_decoder.decode(chunk, final=False)
                    if not raw_text:
                        continue
                    text = strip_ansi(raw_text)
                    self._record_log(text)
                    with self._rx_cond:
                        self._rx_wait_buf = (self._rx_wait_buf + text)[-8192:]
                        self._rx_seq += 1
                        self._rx_cond.notify_all()
                    if self.on_raw_data:
                        self.on_raw_data(raw_text)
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

    def send_break(self, duration: float = 0.25) -> None:
        """Invia un segnale Break RS-232 (COM) o Telnet BRK (stile Tera Term Alt+B)."""
        with self._lock:
            if self._transport is None or not self._transport.is_open:
                raise RuntimeError("Nessuna connessione console attiva.")
            if hasattr(self._transport, "send_break"):
                self._transport.send_break(duration)
            else:
                self._transport.write(b"\x03")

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

    def _clear_wait_buffer(self) -> None:
        with self._rx_cond:
            self._rx_wait_buf = ""

    def _sleep_cancellable(self, seconds: float) -> None:
        slept = 0.0
        while slept < seconds and not self._script_cancel.is_set():
            step = min(0.05, seconds - slept)
            time.sleep(step)
            slept += step

    def _wait_for_confirmation_or_prompt(self, timeout_s: float = 3.0) -> str:
        """Attende brevemente una richiesta [Y/N]/[confirm] oppure il ritorno diretto del prompt CLI.

        Restituisce: 'confirm' | 'prompt' | 'timeout' | 'cancelled'
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self._script_cancel.is_set() or not self.is_connected:
                return "cancelled"
            if self._script_force_continue.is_set():
                return "confirm"
            with self._rx_cond:
                buf = self._rx_wait_buf
                if has_confirmation_prompt(buf):
                    return "confirm"
                if has_cli_prompt(buf):
                    return "prompt"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._rx_cond.wait(timeout=min(0.15, remaining))
        return "timeout"

    def _wait_for_command_completion(
        self,
        cmd: str,
        is_transfer: bool,
        timeout_s: float,
        settle_delay_s: float,
        on_wait_state: Callable[[bool, str], None] | None,
    ) -> tuple[str, str]:
        """Attende che un comando lungo (copy/tftp/download/startup/save) termini e torni il prompt CLI.

        Gestisce automaticamente eventuali richieste sicure di sovrascrittura/conferma e rileva errori.
        Restituisce: ('ok' | 'error' | 'timeout' | 'cancelled', detail)
        """
        start_ts = time.monotonic()
        deadline = start_ts + max(5.0, timeout_s)
        self._script_force_continue.clear()
        kind_label = "trasferimento" if is_transfer else "operazione"

        if on_wait_state:
            on_wait_state(True, f"In attesa completamento {kind_label}: {cmd}")

        last_status_ts = start_ts
        try:
            while time.monotonic() < deadline:
                if self._script_cancel.is_set() or not self.is_connected:
                    return ("cancelled", "")
                if self._script_force_continue.is_set():
                    self._script_force_continue.clear()
                    return ("ok", "Proseguito manualmente dall'utente.")

                with self._rx_cond:
                    buf = self._rx_wait_buf
                    seq = self._rx_seq

                tail = _last_line_tail(buf)
                auto_ans = is_safe_auto_confirm_prompt(tail, cmd)
                if auto_ans is not None:
                    self._clear_wait_buffer()
                    self.send_line(auto_ans)
                    if on_wait_state:
                        ans_lbl = "<Invio>" if auto_ans == "" else auto_ans
                        on_wait_state(True, f"Conferma automatica '{ans_lbl}' inviata, attesa completamento: {cmd}")
                    continue

                if has_cli_prompt(buf):
                    # Attende un breve istante di assestamento per evitare falsi positivi durante lo streaming
                    settle_end = time.monotonic() + max(0.02, settle_delay_s)
                    settled = True
                    while time.monotonic() < settle_end:
                        if self._script_cancel.is_set() or not self.is_connected:
                            return ("cancelled", "")
                        if self._script_force_continue.is_set():
                            self._script_force_continue.clear()
                            return ("ok", "Proseguito manualmente dall'utente.")
                        with self._rx_cond:
                            if self._rx_seq != seq:
                                settled = False
                                break
                            rem = settle_end - time.monotonic()
                            if rem > 0:
                                self._rx_cond.wait(timeout=min(0.05, rem))
                    if settled:
                        with self._rx_cond:
                            final_buf = self._rx_wait_buf
                        if has_cli_prompt(final_buf):
                            err = detect_command_error(final_buf, is_transfer=is_transfer)
                            if err:
                                return ("error", err)
                            return ("ok", "")
                    continue

                now = time.monotonic()
                if on_wait_state and (now - last_status_ts) >= 3.0:
                    elapsed = int(now - start_ts)
                    last_status_ts = now
                    on_wait_state(True, f"In attesa completamento {kind_label} ({elapsed}s): {cmd}")

                with self._rx_cond:
                    if self._rx_seq == seq:
                        self._rx_cond.wait(timeout=0.25)

            return ("timeout", f"Timeout attesa completamento comando: {cmd}")
        finally:
            if on_wait_state:
                on_wait_state(False, "")

    def _wait_reboot_confirmations(self, cmd: str, timeout_s: float = 3.0) -> None:
        """Gestisce eventuali prompt interattivi dopo un comando di riavvio (es. Huawei reboot fast / Cisco reload)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self._script_cancel.is_set() or not self.is_connected:
                return
            with self._rx_cond:
                buf = self._rx_wait_buf
                seq = self._rx_seq
            recent_low = buf[-400:].lower()
            if any(
                tok in recent_low
                for tok in ("is rebooting", "system is rebooting", "restarting", "reloading", "richiesta di riavvio")
            ):
                return
            tail = _last_line_tail(buf)
            tail_low = tail.lower()
            if YES_NO_PROMPT_RE.search(tail):
                if any(tok in recent_low for tok in ("will be saved", "has been modified", "save?", "save ")):
                    ans = "no" if "yes/no" in tail_low else "N"
                    self._clear_wait_buffer()
                    self.send_line(ans)
                    deadline = time.monotonic() + 2.5
                    continue
                if any(tok in recent_low for tok in ("reboot", "reload", "restart", "continue")):
                    ans = "yes" if "yes/no" in tail_low else "Y"
                    self._clear_wait_buffer()
                    self.send_line(ans)
                    self._sleep_cancellable(0.25)
                    return
            elif CONFIRM_ENTER_PROMPT_RE.search(tail):
                if any(tok in recent_low for tok in ("reload", "reboot", "restart", "proceed")):
                    self._clear_wait_buffer()
                    self.send_line("")
                    self._sleep_cancellable(0.25)
                    return

            with self._rx_cond:
                if self._rx_seq == seq:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    self._rx_cond.wait(timeout=min(0.15, rem))

    def send_script(
        self,
        lines: list[str],
        delay_ms: int | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        on_finished: Callable[[bool, str], None] | None = None,
        wait_for_prompt: bool = False,
        on_wait_state: Callable[[bool, str], None] | None = None,
        prompt_timeout_s: float = 900.0,
        settle_delay_s: float = 0.30,
    ) -> None:
        """Invia una lista di comandi riga per riga in un thread dedicato.

        Se wait_for_prompt=True, attende il completamento sul modem (ritorno del prompt CLI)
        dopo trasferimenti (copy/tftp/download) e comandi lenti (startup/patch/save) prima
        di inviare i comandi successivi.
        """
        if not self.is_connected:
            raise RuntimeError("Connettere prima il router (Cavo Console COM, LAN Telnet/SSH o Simulatore).")
        with self._lock:
            if self._script_running:
                raise RuntimeError("È già in corso l'invio di un altro script. Attendere o interrompere.")
            self._script_running = True

        effective_delay = self._settings.line_delay_ms if delay_ms is None else max(0, int(delay_ms))
        self._script_cancel.clear()
        self._script_pause.set()
        self._script_force_continue.clear()

        def _worker() -> None:
            total = len(lines)
            finished_ok = True
            finished_msg = f"Completato invio di {total} comandi."
            try:
                idx = 0
                while idx < total:
                    while not self._script_pause.is_set():
                        if self._script_cancel.is_set():
                            break
                        time.sleep(0.05)

                    if self._script_cancel.is_set():
                        finished_ok = False
                        finished_msg = f"Invio interrotto dall'utente alla riga {idx}/{total}."
                        return

                    line = lines[idx]
                    long_cmd = wait_for_prompt and is_transfer_or_long_command(line)
                    reboot_cmd = wait_for_prompt and is_reboot_command(line)

                    if long_cmd or reboot_cmd:
                        self._clear_wait_buffer()
                        self.send_line(line)
                        if on_progress:
                            on_progress(idx + 1, total, line)

                        is_xfer = is_transfer_command(line)
                        cmd_timeout = prompt_timeout_s if is_xfer else min(prompt_timeout_s, 120.0)
                        already_at_prompt = False

                        # Se la riga successiva è una conferma esplicita (es. 'Y' o '' dopo copy/save/reload)
                        if idx + 1 < total and is_confirmation_line(lines[idx + 1]):
                            state = self._wait_for_confirmation_or_prompt(timeout_s=3.0)
                            if state == "cancelled":
                                finished_ok = False
                                finished_msg = f"Invio interrotto dall'utente alla riga {idx + 1}/{total}."
                                return
                            idx += 1
                            confirm_line = lines[idx]
                            if state == "prompt":
                                # Il dispositivo ha già completato senza chiedere conferma (es. simulatore o file diretto)
                                already_at_prompt = True
                                if on_progress:
                                    on_progress(idx + 1, total, confirm_line)
                            else:
                                self._clear_wait_buffer()
                                self.send_line(confirm_line)
                                if on_progress:
                                    on_progress(idx + 1, total, confirm_line)

                        if long_cmd:
                            if already_at_prompt:
                                with self._rx_cond:
                                    err = detect_command_error(self._rx_wait_buf, is_transfer=is_xfer)
                                if err:
                                    finished_ok = False
                                    finished_msg = (
                                        f"Errore rilevato dal modem durante '{line}': {err}. "
                                        "Operazione interrotta prima dei comandi successivi."
                                    )
                                    return
                            else:
                                status, detail = self._wait_for_command_completion(
                                    cmd=line,
                                    is_transfer=is_xfer,
                                    timeout_s=cmd_timeout,
                                    settle_delay_s=settle_delay_s,
                                    on_wait_state=on_wait_state,
                                )
                                if status == "cancelled":
                                    finished_ok = False
                                    finished_msg = f"Invio interrotto dall'utente durante '{line}'."
                                    return
                                if status == "error":
                                    finished_ok = False
                                    finished_msg = (
                                        f"Errore rilevato dal modem durante '{line}': {detail}. "
                                        "Operazione interrotta prima di impostare IOS/patch/configurazione."
                                    )
                                    return
                                if status == "timeout":
                                    finished_ok = False
                                    finished_msg = detail
                                    return
                        elif reboot_cmd and not already_at_prompt:
                            self._wait_reboot_confirmations(line, timeout_s=3.0)

                        idx += 1
                        if effective_delay > 0 and idx < total:
                            self._sleep_cancellable(effective_delay / 1000.0)
                        continue

                    self.send_line(line)
                    if on_progress:
                        on_progress(idx + 1, total, line)
                    idx += 1
                    if effective_delay > 0 and idx < total:
                        self._sleep_cancellable(effective_delay / 1000.0)
            except Exception as exc:
                if on_wait_state:
                    on_wait_state(False, "")
                finished_ok = False
                finished_msg = f"Errore durante l'invio: {exc}"
            finally:
                with self._lock:
                    self._script_running = False
                if on_finished:
                    on_finished(finished_ok, finished_msg)

        self._script_thread = threading.Thread(target=_worker, name="ConsoleScriptSender", daemon=True)
        self._script_thread.start()

    def pause_script(self) -> None:
        self._script_pause.clear()

    def resume_script(self) -> None:
        self._script_pause.set()

    def force_continue_script(self) -> None:
        """Forza il proseguimento immediato se lo script è in attesa del completamento/prompt del router."""
        self._script_force_continue.set()
        with self._rx_cond:
            self._rx_cond.notify_all()

    def cancel_script(self) -> None:
        self._script_cancel.set()
        self._script_pause.set()
        with self._rx_cond:
            self._rx_cond.notify_all()
