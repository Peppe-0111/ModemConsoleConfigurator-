"""Motore di Auto-Login console multi-credenziali (COM Seriale e Telnet) con supporto password enable."""

from __future__ import annotations

import re
from typing import Callable

from app.credentials_manager import CredentialEntry

USER_PROMPT_RE = re.compile(
    r"(?:^|[\s\r\n])(?:username|user\s*name|user|login(?:\s+as)?)\s*:$",
    re.IGNORECASE,
)
PASS_PROMPT_RE = re.compile(
    r"(?:^|[\s\r\n])(?:enter\s+)?(?:password|passcode|passwd)\s*:$",
    re.IGNORECASE,
)
PRESS_ENTER_PATTERNS = (
    "press return to get started",
    "press enter to get started",
    "please press enter",
    "press any key to continue",
)
INITIAL_DIALOG_PATTERNS = (
    "would you like to enter the initial configuration dialog?",
    "continue with configuration dialog?",
)
AUTH_FAIL_PATTERNS = (
    "authentication failed",
    "login invalid",
    "login incorrect",
    "invalid password",
    "bad passwords",
    "bad secrets",
    "access denied",
    "failed to pass the authentication",
    "username or password is incorrect",
    "wrong password",
    "login failed",
    "authorization failed",
    "invalid username",
)

PRIV_PROMPT_RE = re.compile(r"^[A-Za-z0-9_.\-@()/:\[\] ]{1,64}#$")
USER_EXEC_PROMPT_RE = re.compile(r"^[<A-Za-z0-9_.\-@()/:\[\] ]{1,64}>$")

VENDOR_BANNER_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("cisco", ("cisco ios", "cisco systems", "catalyst", "user access verification")),
    ("huawei", ("huawei", "versatile routing platform", "vrp")),
    ("aethra", ("aethra", "atos", "bg85")),
    ("adb", ("adb", "epicentro")),
    ("mikrotik", ("mikrotik", "routeros")),
]


class ConsoleAutoLogin:
    """Macchina a stati chunk-safe per autenticare automaticamente modem/router via CLI.

    Funzionalità:
    - Riconosce prompt di risveglio ('Press RETURN/ENTER') e wizard iniziale Cisco ('no').
    - Prova automaticamente le credenziali dal file password in ordine di priorità (configurati e di fabbrica).
    - Se rileva il vendor dal banner (Cisco/Huawei/Aethra/ADB/MikroTik), dà priorità alle sue credenziali.
    - Su profili con 'enable' (es. Cisco/Aethra), invia automaticamente 'enable' e prova le password enable.
    - Si disattiva automaticamente una volta raggiunto il prompt privilegiato o esauriti i tentativi.
    """

    def __init__(
        self,
        candidates: list[CredentialEntry],
        enter_privileged: list[str] | None = None,
        auto_enable: bool = True,
        send_line: Callable[[str], None] | None = None,
        on_event: Callable[[str], None] | None = None,
        all_known_credentials: list[CredentialEntry] | None = None,
    ) -> None:
        self._candidates: list[CredentialEntry] = list(candidates)
        self._all_known: list[CredentialEntry] = list(all_known_credentials or candidates)
        self._enter_privileged: list[str] = list(enter_privileged or [])
        self._auto_enable: bool = auto_enable
        self._send_line = send_line
        self._on_event = on_event

        self._active: bool = True
        self._authenticated: bool = False
        self._buf: str = ""
        self._banner_checked: bool = False
        self._detected_vendor: str = ""

        self._cand_idx: int = 0
        self._sent_user_for_current: bool = False
        self._sent_pass_for_current: bool = False
        self._failed_current: bool = False
        self._ever_sent_login: bool = False
        self._matched_credential: CredentialEntry | None = None

        self._in_enable_phase: bool = False
        self._sent_enable_cmd: bool = False
        self._enable_passwords: list[str] = []
        self._enable_idx: int = 0
        self._sent_enable_pass_for_current: bool = False

        self._handled_press_enter: bool = False
        self._handled_initial_dialog: bool = False

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    @property
    def matched_credential(self) -> CredentialEntry | None:
        return self._matched_credential

    @property
    def detected_vendor(self) -> str:
        return self._detected_vendor

    def reset(self) -> None:
        """Riattiva l'auto-login dall'inizio (es. dopo un riavvio del modem)."""
        self._active = True
        self._authenticated = False
        self._buf = ""
        self._cand_idx = 0
        self._sent_user_for_current = False
        self._sent_pass_for_current = False
        self._failed_current = False
        self._ever_sent_login = False
        self._matched_credential = None
        self._in_enable_phase = False
        self._sent_enable_cmd = False
        self._enable_passwords = []
        self._enable_idx = 0
        self._sent_enable_pass_for_current = False
        self._handled_press_enter = False
        self._handled_initial_dialog = False

    def stop(self) -> None:
        self._active = False

    def _emit(self, message: str) -> None:
        if self._on_event:
            self._on_event(message)

    def _tx(self, line: str) -> None:
        if self._send_line:
            self._send_line(line)

    def _maybe_detect_vendor_from_banner(self, text_low: str) -> None:
        if self._banner_checked or self._ever_sent_login:
            return
        for vendor, markers in VENDOR_BANNER_HINTS:
            if any(m in text_low for m in markers):
                self._banner_checked = True
                self._detected_vendor = vendor
                # Se il banner indica Cisco o Aethra, abilita 'enable' anche se il profilo generico non l'aveva
                if vendor in ("cisco", "aethra") and not self._enter_privileged:
                    self._enter_privileged = ["enable"]
                # Riordina mettendo prima le credenziali del vendor rilevato
                matching = [
                    c for c in self._all_known
                    if c.enabled and (
                        vendor in c.vendor.lower() or vendor in c.profile_id.lower()
                    )
                    and not (c.state == "configured" and not c.password and not c.enable_password)
                ]
                if matching:
                    rest = [c for c in self._candidates if c not in matching]
                    merged: list[CredentialEntry] = []
                    seen: set[tuple[str, str, str]] = set()
                    for item in [*matching, *rest]:
                        key = (item.username, item.password, item.enable_password)
                        if key not in seen:
                            seen.add(key)
                            merged.append(item)
                    self._candidates = merged
                    self._emit(f"Auto-Login: rilevato dispositivo {vendor.upper()} dal banner.")
                return

    def _build_enable_passwords(self) -> list[str]:
        ordered: list[str] = []
        seen: set[str] = set()

        def _add(pwd: str) -> None:
            if pwd and pwd not in seen:
                seen.add(pwd)
                ordered.append(pwd)

        # Prima la password enable della credenziale che ha fatto login
        if self._matched_credential:
            _add(self._matched_credential.enable_password)
        # Poi tutte le enable_password dei candidati correnti
        for c in self._candidates:
            _add(c.enable_password)
        # Poi eventuali enable_password di altre credenziali note per lo stesso vendor
        for c in self._all_known:
            if c.enabled:
                _add(c.enable_password)
        # Fallback: se non ci sono enable_password esplicite, prova la password di login
        if not ordered and self._matched_credential:
            _add(self._matched_credential.password)
        return ordered

    def _current_candidate(self) -> CredentialEntry | None:
        if 0 <= self._cand_idx < len(self._candidates):
            return self._candidates[self._cand_idx]
        return None

    def feed(self, text: str) -> None:
        """Elabora un frammento di output ricevuto dalla console."""
        if not self._active or not text:
            return

        self._buf = (self._buf + text)[-2048:]
        buf_low = self._buf.lower()

        self._maybe_detect_vendor_from_banner(buf_low)

        # Rileva messaggi di errore autenticazione
        if any(pat in buf_low for pat in AUTH_FAIL_PATTERNS):
            if self._in_enable_phase:
                self._failed_current = True
            elif self._ever_sent_login:
                self._failed_current = True

        # 1. Prompt iniziale di risveglio / wizard fabbrica
        if not self._handled_initial_dialog and any(p in buf_low for p in INITIAL_DIALOG_PATTERNS):
            self._handled_initial_dialog = True
            self._buf = ""
            self._emit("Auto-Login: salto wizard iniziale del router (invio 'no')...")
            self._tx("no")
            return

        if not self._handled_press_enter and any(p in buf_low for p in PRESS_ENTER_PATTERNS):
            self._handled_press_enter = True
            self._buf = ""
            self._emit("Auto-Login: risveglio console (invio Invio)...")
            self._tx("")
            return

        # Analizza l'ultima riga non vuota (anche se senza newline finale)
        stripped_end = self._buf.rstrip(" \t")
        if not stripped_end:
            return
        last_line = stripped_end.splitlines()[-1].strip()
        last_low = last_line.lower()

        # 2. Prompt Username / Login
        if USER_PROMPT_RE.search(last_low):
            self._in_enable_phase = False
            self._sent_enable_cmd = False
            if self._sent_user_for_current or self._sent_pass_for_current or self._failed_current:
                self._cand_idx += 1
                self._sent_user_for_current = False
                self._sent_pass_for_current = False
                self._failed_current = False

            cand = self._current_candidate()
            if cand is None:
                self._active = False
                self._buf = ""
                self._emit("Auto-Login: esaurite tutte le credenziali configurate nel file password.")
                return

            self._ever_sent_login = True
            self._sent_user_for_current = True
            self._buf = ""
            self._emit(
                f"Auto-Login [{self._cand_idx + 1}/{len(self._candidates)}] "
                f"({cand.name}): invio username '{cand.username}'..."
            )
            self._tx(cand.username)
            return

        # 3. Prompt Password (login oppure enable)
        if PASS_PROMPT_RE.search(last_low):
            if self._in_enable_phase:
                if not self._enable_passwords:
                    self._enable_passwords = self._build_enable_passwords()
                if self._sent_enable_pass_for_current or self._failed_current:
                    self._enable_idx += 1
                    self._sent_enable_pass_for_current = False
                    self._failed_current = False

                if self._enable_idx >= len(self._enable_passwords):
                    self._active = False
                    self._authenticated = True
                    self._buf = ""
                    self._emit(
                        "Auto-Login: password 'enable' non trovata nel file credenziali "
                        "(accesso rimasto in modalità utente)."
                    )
                    return

                pwd = self._enable_passwords[self._enable_idx]
                self._sent_enable_pass_for_current = True
                self._buf = ""
                self._emit(
                    f"Auto-Login: invio password 'enable' "
                    f"(tentativo {self._enable_idx + 1}/{len(self._enable_passwords)})..."
                )
                self._tx(pwd)
                return

            # Password di accesso console/telnet
            if self._sent_pass_for_current or self._failed_current:
                self._cand_idx += 1
                self._sent_user_for_current = False
                self._sent_pass_for_current = False
                self._failed_current = False

            cand = self._current_candidate()
            if cand is None:
                self._active = False
                self._buf = ""
                self._emit("Auto-Login: esaurite tutte le password nel file credenziali.")
                return

            self._ever_sent_login = True
            self._sent_pass_for_current = True
            self._buf = ""
            self._emit(
                f"Auto-Login [{self._cand_idx + 1}/{len(self._candidates)}] "
                f"({cand.name}): invio password..."
            )
            self._tx(cand.password)
            return

        # 4. Prompt privilegiato (#) -> Autenticazione completata!
        if PRIV_PROMPT_RE.match(last_line) and not last_line.startswith("#"):
            if self._ever_sent_login and self._matched_credential is None:
                self._matched_credential = self._current_candidate()
            self._authenticated = True
            self._active = False
            self._buf = ""
            if self._in_enable_phase:
                self._emit("Auto-Login: accesso privilegiato (#) con 'enable' riuscito!")
            elif self._matched_credential:
                self._emit(f"Auto-Login: accesso riuscito con '{self._matched_credential.name}'!")
            return

        # 5. Prompt utente (>) -> Se serve 'enable' (es. Cisco/Aethra), invialo automaticamente
        if USER_EXEC_PROMPT_RE.match(last_line):
            if self._ever_sent_login and self._matched_credential is None:
                self._matched_credential = self._current_candidate()

            # Caso Huawei <Hostname> o MikroTik quando il profilo NON usa 'enable'
            if not self._enter_privileged or not self._auto_enable:
                self._authenticated = True
                self._active = False
                self._buf = ""
                if self._matched_credential:
                    self._emit(f"Auto-Login: accesso riuscito con '{self._matched_credential.name}'!")
                return

            # Se siamo già in fase enable e il router ci ha riportato su '>' (es. dopo % Bad secrets)
            if self._in_enable_phase:
                if not self._enable_passwords:
                    self._enable_passwords = self._build_enable_passwords()
                next_idx = self._enable_idx + (1 if self._sent_enable_pass_for_current else 0)
                if next_idx < len(self._enable_passwords):
                    self._enable_idx = next_idx
                    self._sent_enable_pass_for_current = False
                    self._failed_current = False
                    self._buf = ""
                    self._emit("Auto-Login: riprovo 'enable' con la password successiva...")
                    self._tx(self._enter_privileged[0])
                else:
                    self._authenticated = True
                    self._active = False
                    self._buf = ""
                    self._emit("Auto-Login: nessuna password 'enable' valida trovata nel file credenziali.")
                return

            # Prima volta su prompt utente '>' con profilo che richiede 'enable'
            self._in_enable_phase = True
            self._sent_enable_cmd = True
            self._enable_passwords = self._build_enable_passwords()
            self._enable_idx = 0
            self._sent_enable_pass_for_current = False
            self._failed_current = False
            self._buf = ""
            self._emit(f"Auto-Login: rilevato prompt '{last_line}', invio '{self._enter_privileged[0]}'...")
            self._tx(self._enter_privileged[0])
            return
