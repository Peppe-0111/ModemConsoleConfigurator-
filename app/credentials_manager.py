"""Gestione del file credenziali multi-modem (username, password, password enable)."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.settings_manager import get_bundle_root, get_user_data_dir


STATE_LABELS = {
    "any": "Qualsiasi",
    "configured": "Già configurato",
    "factory": "Nuovo / Fabbrica",
}


@dataclass
class CredentialEntry:
    name: str
    profile_id: str = "*"  # es. cisco_ios, huawei_vrp, aethra_atos, adb_router, * (tutti)
    vendor: str = "Tutti"
    state: str = "any"  # any | configured | factory
    username: str = ""
    password: str = ""
    enable_password: str = ""
    priority: int = 50
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CredentialEntry":
        state = str(data.get("state", "any")).strip().lower()
        if state not in ("any", "configured", "factory"):
            state = "any"
        try:
            priority = int(data.get("priority", 50))
        except (TypeError, ValueError):
            priority = 50
        return cls(
            name=str(data.get("name", "Credenziale")),
            profile_id=str(data.get("profile_id", "*") or "*").strip(),
            vendor=str(data.get("vendor", "Tutti") or "Tutti").strip(),
            state=state,
            username=str(data.get("username", "")),
            password=str(data.get("password", "")),
            enable_password=str(data.get("enable_password", "")),
            priority=priority,
            enabled=bool(data.get("enabled", True)),
        )

    def has_credentials(self) -> bool:
        return bool(self.username or self.password or self.enable_password)


def get_builtin_credentials_path() -> Path:
    return get_bundle_root() / "config" / "credentials.json"


def get_default_user_credentials_path() -> Path:
    return get_user_data_dir() / "credentials.json"


class CredentialsManager:
    """Carica, salva e seleziona le credenziali possibili per ciascun modem/router."""

    def __init__(self, file_path: Path | None = None) -> None:
        self._file_path: Path = file_path or get_default_user_credentials_path()
        self._ensure_seeded()

    @property
    def file_path(self) -> Path:
        return self._file_path

    def set_file_path(self, new_path: Path | str) -> None:
        resolved = Path(new_path) if str(new_path).strip() else get_default_user_credentials_path()
        self._file_path = resolved
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        if self._file_path.exists():
            return
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        builtin = get_builtin_credentials_path()
        if builtin.exists():
            shutil.copy2(builtin, self._file_path)
        else:
            self.save([])

    def load(self) -> list[CredentialEntry]:
        if not self._file_path.exists():
            self._ensure_seeded()
        try:
            raw = json.loads(self._file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []

        items_raw = raw.get("credentials", raw if isinstance(raw, list) else [])
        if not isinstance(items_raw, list):
            return []

        entries = [CredentialEntry.from_dict(item) for item in items_raw if isinstance(item, dict)]
        entries.sort(key=lambda e: (e.priority, e.name.lower()))
        return entries

    def save(self, entries: list[CredentialEntry]) -> None:
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "notes": (
                "Elenco credenziali provate automaticamente dall'app in ordine di priorità "
                "(modem già configurati e nuovi/di fabbrica)."
            ),
            "credentials": [entry.to_dict() for entry in entries],
        }
        self._file_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def import_from(self, source_path: Path) -> list[CredentialEntry]:
        raw = json.loads(source_path.read_text(encoding="utf-8"))
        items_raw = raw.get("credentials", raw if isinstance(raw, list) else [])
        if not isinstance(items_raw, list):
            raise ValueError("Il file selezionato non contiene una lista valida di credenziali.")
        entries = [CredentialEntry.from_dict(item) for item in items_raw if isinstance(item, dict)]
        self.save(entries)
        return entries

    def export_to(self, target_path: Path, entries: list[CredentialEntry] | None = None) -> None:
        data = entries if entries is not None else self.load()
        payload = {"credentials": [e.to_dict() for e in data]}
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def get_candidates(
        self,
        profile_id: str = "",
        vendor: str = "",
        state_hint: str = "auto",
        manual_override: CredentialEntry | None = None,
    ) -> list[CredentialEntry]:
        """Restituisce l'elenco ordinato di credenziali da provare automaticamente.

        Ordine di precedenza:
        1. Eventuale override manuale inserito nella barra superiore
        2. Credenziali specifiche per il profilo/vendor selezionato
        3. Credenziali generiche ('*') come fallback
        All'interno di ciascun gruppo, rispetta state_hint ('configured', 'factory', 'auto') e priority.
        """
        all_entries = [e for e in self.load() if e.enabled]
        prof_low = (profile_id or "").strip().lower()
        vendor_low = (vendor or "").strip().lower()
        hint = (state_hint or "auto").strip().lower()

        def _matches_device(entry: CredentialEntry) -> int:
            ep = entry.profile_id.strip().lower()
            ev = entry.vendor.strip().lower()
            if prof_low and ep == prof_low:
                return 0  # Match esatto profilo
            if vendor_low and ev and ev not in ("tutti", "generico", "*") and ev == vendor_low:
                return 1  # Match vendor
            if ep in ("*", "", "all", "generico") or ev in ("tutti", "*"):
                return 2  # Fallback universale
            return 3  # Altri vendor (usati solo come ultima risorsa se abilitati)

        def _state_rank(entry: CredentialEntry) -> int:
            if hint == "configured":
                return 0 if entry.state == "configured" else (1 if entry.state == "any" else 2)
            if hint == "factory":
                return 0 if entry.state == "factory" else (1 if entry.state == "any" else 2)
            # Modalità 'auto': prova configurati, poi factory, poi any (o secondo priorità)
            return 0

        # Considera prima i match esatti/vendor e i fallback universali; se non basta, include altri
        matched = [e for e in all_entries if _matches_device(e) <= 2]
        matched.sort(key=lambda e: (_matches_device(e), _state_rank(e), e.priority, e.name.lower()))

        result: list[CredentialEntry] = []
        seen_keys: set[tuple[str, str, str]] = set()

        def _add(entry: CredentialEntry, allow_empty_pass: bool = False) -> None:
            if not entry.has_credentials() and not allow_empty_pass:
                return
            key = (entry.username, entry.password, entry.enable_password)
            if key in seen_keys:
                return
            seen_keys.add(key)
            result.append(entry)

        if manual_override and manual_override.has_credentials():
            _add(manual_override, allow_empty_pass=True)

        for entry in matched:
            # Salta voci "placeholder" con password vuota solo se è un profilo aziendale non compilato,
            # ma consenti MikroTik/factory che possono avere password intenzionalmente vuota
            is_empty_configured = (
                entry.state == "configured"
                and not entry.password
                and not entry.enable_password
            )
            if is_empty_configured:
                continue
            _add(entry, allow_empty_pass=(entry.state == "factory" and bool(entry.username)))

        return result
