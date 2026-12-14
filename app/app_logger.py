"""Sistema centralizzato di logging diagnostico e rilevamento errori per Modem Console Configurator."""

from __future__ import annotations

import logging
import platform
import re
import sys
import threading
import traceback
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from app import __app_name__, __version__

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_LEVEL_RANK = {lvl: idx for idx, lvl in enumerate(LOG_LEVELS)}

LOG_CATEGORIES = (
    "APP",
    "CONNESSIONE",
    "MODEM",
    "SCRIPT",
    "AUTO-LOGIN",
    "AGGIORNAMENTO",
    "TFTP",
    "HTTP",
    "XMODEM",
    "WEB",
    "CLOUD",
    "CONFIG",
    "UPDATER",
    "QT",
    "CRASH",
)

# Pattern per riconoscere errori CLI dai vari modem/router (Huawei, Cisco, Aethra, ADB, MikroTik, TP-Link)
_MODEM_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Huawei VRP
    ("ERROR", re.compile(r"^\s*Error\s*:\s*.+", re.IGNORECASE)),
    ("ERROR", re.compile(r"\bUnrecognized command found at\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\bIncomplete command found at\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\bWrong parameter found at\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\bAmbiguous command found at\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\bToo many parameters found at\b", re.IGNORECASE)),
    # Cisco IOS / Aethra / Imola / TP-Link
    ("ERROR", re.compile(r"^\s*%\s*Invalid\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Incomplete command\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Ambiguous command\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Unknown command\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Error\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Bad\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Authorization failed\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Access denied\b.*", re.IGNORECASE)),
    ("ERROR", re.compile(r"^\s*%\s*Failed\b.*", re.IGNORECASE)),
    # ADB / Linux / MikroTik / generici CLI
    ("ERROR", re.compile(r"\b(?:syntax error|command not found|command rejected|bad command name)\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\b(?:transfer failed|download failed|tftp failed|tftp:\s*timeout|failed to copy|failed to transfer)\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\b(?:file not found|no such file|not enough space|no space left|permission denied)\b", re.IGNORECASE)),
    ("ERROR", re.compile(r"\b(?:connection timed out|connection refused|unreachable|checksum error|crc error|invalid image|corrupt)\b", re.IGNORECASE)),
    ("WARNING", re.compile(r"\b(?:authentication failed|login incorrect|bad secrets|invalid password|wrong password|access denied)\b", re.IGNORECASE)),
    ("WARNING", re.compile(r"^\s*Warning\s*:\s*.+", re.IGNORECASE)),
)

# Falsi positivi comuni negli output di stato dei router (contatori a zero, comandi show, ecc.)
_MODEM_ERROR_IGNORE_RE = re.compile(
    r"(?:"
    r"\b0\s+(?:input\s+|output\s+|crc\s+|frame\s+|packet\s+|line\s+)?errors?\b"
    r"|\berrors?\s*[:=]\s*0\b"
    r"|\bno\s+errors?\b"
    r"|\berror[-_\s]?(?:count|rate|free|recovery)\b"
    r"|\bshow\s+log"
    r"|\bdisplay\s+log"
    r"|\blogging\b"
    r")",
    re.IGNORECASE,
)


@dataclass(slots=True)
class LogEntry:
    """Singola voce del log diagnostico applicativo."""

    seq: int
    timestamp: str
    level: str
    category: str
    message: str
    details: str = ""

    def format_line(self) -> str:
        base = f"[{self.timestamp}] [{self.level:<8}] [{self.category}] {self.message}"
        if self.details:
            indented = "\n".join(f"    {line}" for line in self.details.splitlines())
            return f"{base}\n{indented}"
        return base

    @property
    def short_time(self) -> str:
        parts = self.timestamp.split(" ", 1)
        return parts[1] if len(parts) == 2 else self.timestamp


class ModemOutputErrorScanner:
    """Analizza lo stream di output del modem riga per riga e rileva errori/avvisi CLI."""

    def __init__(self, context_lines: int = 6) -> None:
        self._partial: str = ""
        self._recent_lines: deque[str] = deque(maxlen=max(2, context_lines))
        self._last_reported_key: str = ""

    def reset(self) -> None:
        self._partial = ""
        self._recent_lines.clear()
        self._last_reported_key = ""

    def feed(self, chunk: str) -> list[tuple[str, str, str]]:
        """Elabora un chunk di testo console e restituisce lista di (level, line, context)."""
        if not chunk:
            return []
        normalized = chunk.replace("\r\n", "\n").replace("\r", "\n")
        combined = self._partial + normalized
        lines = combined.split("\n")
        self._partial = lines.pop()

        findings: list[tuple[str, str, str]] = []
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            self._recent_lines.append(line)
            if line.startswith("[APP]"):
                continue
            if _MODEM_ERROR_IGNORE_RE.search(line):
                continue

            matched_level = self._match_line(line)
            if matched_level is None:
                continue

            # Evita spam ravvicinato della stessa identica riga
            dedup_key = f"{matched_level}:{line.lower()}"
            if dedup_key == self._last_reported_key:
                continue
            self._last_reported_key = dedup_key

            context = "\n".join(self._recent_lines)
            findings.append((matched_level, line, context))
        return findings

    @staticmethod
    def _match_line(line: str) -> str | None:
        for level, pattern in _MODEM_ERROR_PATTERNS:
            if pattern.search(line):
                return level
        return None


def level_at_least(level: str, min_level: str) -> bool:
    return _LEVEL_RANK.get(level.upper(), 1) >= _LEVEL_RANK.get(min_level.upper(), 0)


class AppLogger:
    """Logger centrale thread-safe con buffer in memoria, persistenza su file e listener live."""

    def __init__(self, max_entries: int = 5000, log_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._entries: deque[LogEntry] = deque(maxlen=max(100, max_entries))
        self._listeners: list[Callable[[LogEntry], None]] = []
        self._seq: int = 0
        self._log_dir: Path | None = None
        self._log_file_path: Path | None = None
        self._file_initialized: bool = False
        if log_dir is not None:
            self.set_log_directory(log_dir)

    @property
    def log_dir(self) -> Path | None:
        with self._lock:
            return self._log_dir

    @property
    def log_file_path(self) -> Path | None:
        with self._lock:
            return self._log_file_path

    def set_log_directory(self, log_dir: Path | None) -> Path | None:
        with self._lock:
            if log_dir is None:
                self._log_dir = None
                self._log_file_path = None
                self._file_initialized = False
                return None
            resolved = Path(log_dir)
            if self._log_dir == resolved and self._log_file_path is not None:
                return self._log_file_path
            self._log_dir = resolved
            try:
                resolved.mkdir(parents=True, exist_ok=True)
                day_stamp = datetime.now().strftime("%Y%m%d")
                self._log_file_path = resolved / f"app_diagnostics_{day_stamp}.log"
                self._file_initialized = False
            except OSError:
                self._log_file_path = None
            return self._log_file_path

    def add_listener(self, callback: Callable[[LogEntry], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[LogEntry], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def log(
        self,
        level: str,
        category: str,
        message: str,
        details: str = "",
    ) -> LogEntry:
        norm_level = level.upper().strip()
        if norm_level not in _LEVEL_RANK:
            norm_level = "INFO"
        norm_cat = (category or "APP").upper().strip()
        clean_msg = (message or "").strip()
        clean_details = (details or "").rstrip()

        with self._lock:
            self._seq += 1
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            entry = LogEntry(
                seq=self._seq,
                timestamp=now,
                level=norm_level,
                category=norm_cat,
                message=clean_msg,
                details=clean_details,
            )
            self._entries.append(entry)
            self._write_entry_to_file_locked(entry)
            listeners = list(self._listeners)

        for listener in listeners:
            try:
                listener(entry)
            except Exception:
                pass
        return entry

    def debug(self, category: str, message: str, details: str = "") -> LogEntry:
        return self.log("DEBUG", category, message, details)

    def info(self, category: str, message: str, details: str = "") -> LogEntry:
        return self.log("INFO", category, message, details)

    def warning(self, category: str, message: str, details: str = "") -> LogEntry:
        return self.log("WARNING", category, message, details)

    def error(self, category: str, message: str, details: str = "") -> LogEntry:
        return self.log("ERROR", category, message, details)

    def critical(self, category: str, message: str, details: str = "") -> LogEntry:
        return self.log("CRITICAL", category, message, details)

    def exception(
        self,
        category: str,
        message: str,
        exc: BaseException | None = None,
        extra_details: str = "",
    ) -> LogEntry:
        if exc is not None:
            tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
        else:
            tb_text = traceback.format_exc().rstrip()
        if tb_text == "NoneType: None":
            tb_text = ""
        parts = [p for p in (extra_details.strip(), tb_text) if p]
        return self.log("ERROR", category, message, "\n\n".join(parts))

    def get_entries(
        self,
        min_level: str | None = None,
        category: str | None = None,
        search: str = "",
    ) -> list[LogEntry]:
        with self._lock:
            snapshot = list(self._entries)
        cat_filter = (category or "").upper().strip()
        q = search.strip().lower()
        result: list[LogEntry] = []
        for entry in snapshot:
            if min_level and not level_at_least(entry.level, min_level):
                continue
            if cat_filter and cat_filter != "TUTTE" and entry.category != cat_filter:
                continue
            if q:
                haystack = f"{entry.timestamp} {entry.level} {entry.category} {entry.message} {entry.details}".lower()
                if q not in haystack:
                    continue
            result.append(entry)
        return result

    def get_counts(self) -> dict[str, int]:
        counts = {"total": 0, "errors": 0, "warnings": 0, "info": 0, "debug": 0}
        with self._lock:
            for entry in self._entries:
                counts["total"] += 1
                if entry.level in ("ERROR", "CRITICAL"):
                    counts["errors"] += 1
                elif entry.level == "WARNING":
                    counts["warnings"] += 1
                elif entry.level == "INFO":
                    counts["info"] += 1
                else:
                    counts["debug"] += 1
        return counts

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def build_diagnostic_report(
        self,
        *,
        only_errors: bool = False,
        context_info: dict[str, str] | None = None,
        console_tail: str = "",
        max_console_lines: int = 120,
    ) -> str:
        """Genera un report diagnostico pronto da copiare o esportare per risolvere bug."""
        entries = self.get_entries(min_level="ERROR" if only_errors else None)
        counts = self.get_counts()

        lines: list[str] = [
            f"=== REPORT DIAGNOSTICO {__app_name__} v{__version__} ===",
            f"Data/Ora report : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Sistema         : {platform.platform()} ({platform.machine()})",
            f"Python          : {sys.version.split()[0]} (frozen={getattr(sys, 'frozen', False)})",
            f"Riepilogo log   : Totale={counts['total']} | Errori={counts['errors']} | Avvisi={counts['warnings']}",
        ]
        if self._log_file_path:
            lines.append(f"File log locale : {self._log_file_path}")
        if context_info:
            for key, val in context_info.items():
                lines.append(f"{key:<16}: {val}")

        lines.append("")
        section_title = "ERRORI RILEVATI" if only_errors else "CRONOLOGIA EVENTI E ERRORI"
        lines.append(f"--- {section_title} ({len(entries)}) ---")
        if not entries:
            lines.append("(Nessuna voce corrispondente)")
        else:
            for entry in entries:
                lines.append(entry.format_line())

        if console_tail.strip():
            tail_lines = console_tail.splitlines()[-max_console_lines:]
            lines.append("")
            lines.append(f"--- ULTIME {len(tail_lines)} RIGHE TERMINALE CONSOLE ---")
            lines.extend(tail_lines)

        lines.append("")
        lines.append("=== FINE REPORT ===")
        return "\n".join(lines)

    def _write_entry_to_file_locked(self, entry: LogEntry) -> None:
        if self._log_file_path is None:
            return
        try:
            self._log_file_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_file_path.open("a", encoding="utf-8") as fp:
                if not self._file_initialized:
                    self._file_initialized = True
                    fp.write(
                        f"\n--- Sessione {__app_name__} v{__version__} | "
                        f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | "
                        f"{platform.system()} {platform.release()} | "
                        f"Python {sys.version.split()[0]} ---\n"
                    )
                fp.write(entry.format_line() + "\n")
        except OSError:
            pass


class _PythonLoggingBridge(logging.Handler):
    """Inoltra i record del modulo standard `logging` dentro AppLogger."""

    def __init__(self, target: AppLogger) -> None:
        super().__init__()
        self._target = target

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = record.levelname.upper()
            if level not in _LEVEL_RANK:
                level = "INFO"
            cat = (record.name.split(".")[-1] or "APP").upper()[:16]
            msg = self.format(record)
            details = ""
            if record.exc_info:
                details = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            self._target.log(level, cat, msg, details)
        except Exception:
            pass


_GLOBAL_LOGGER = AppLogger()
_HOOKS_INSTALLED = False


def get_app_logger() -> AppLogger:
    """Restituisce l'istanza singleton di AppLogger usata da tutta l'applicazione."""
    return _GLOBAL_LOGGER


def install_global_exception_hooks(app_logger: AppLogger | None = None) -> None:
    """Installa hook globali per catturare crash Python (main thread, worker thread e logging stdlib)."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True
    target = app_logger or get_app_logger()

    orig_sys_hook = sys.excepthook

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:  # type: ignore[no-untyped-def]
        if issubclass(exc_type, KeyboardInterrupt):
            orig_sys_hook(exc_type, exc_value, exc_tb)
            return
        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb)).rstrip()
        target.critical(
            "CRASH",
            f"Eccezione non gestita ({exc_type.__name__}): {exc_value}",
            tb_str,
        )
        orig_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_excepthook

    if hasattr(threading, "excepthook"):
        orig_thread_hook = threading.excepthook

        def _thread_excepthook(args) -> None:  # type: ignore[no-untyped-def]
            if issubclass(args.exc_type, SystemExit):
                return
            tb_str = "".join(
                traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
            ).rstrip()
            t_name = args.thread.name if args.thread else "unknown"
            target.critical(
                "CRASH",
                f"Eccezione nel thread '{t_name}' ({args.exc_type.__name__}): {args.exc_value}",
                tb_str,
            )
            orig_thread_hook(args)

        threading.excepthook = _thread_excepthook

    # Inoltra anche eventuali warning/errori di librerie (es. paramiko) nel logger applicativo
    root_py_logger = logging.getLogger()
    if not any(isinstance(h, _PythonLoggingBridge) for h in root_py_logger.handlers):
        bridge = _PythonLoggingBridge(target)
        bridge.setLevel(logging.WARNING)
        root_py_logger.addHandler(bridge)
