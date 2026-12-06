"""Gestione dei profili dispositivo JSON (built-in e personalizzati dall'utente)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.models import DeviceProfile
from app.settings_manager import get_builtin_profiles_dir, get_user_profiles_dir


class ProfileValidationError(ValueError):
    """Sollevata quando un profilo JSON non rispetta la struttura attesa."""


def sanitize_profile_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_id.strip().lower()).strip("_")
    if not cleaned:
        raise ProfileValidationError("L'ID profilo non può essere vuoto.")
    return cleaned


def validate_profile_dict(data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ProfileValidationError("Il profilo deve essere un oggetto JSON.")
    for key in ("id", "name", "vendor"):
        if not data.get(key) or not isinstance(data[key], str):
            raise ProfileValidationError(f"Campo obbligatorio mancante o non valido: '{key}'.")
    if "templates" in data and not isinstance(data["templates"], dict):
        raise ProfileValidationError("Il campo 'templates' deve essere un dizionario.")
    if "serial" in data and not isinstance(data["serial"], dict):
        raise ProfileValidationError("Il campo 'serial' deve essere un dizionario.")
    if "cli" in data and not isinstance(data["cli"], dict):
        raise ProfileValidationError("Il campo 'cli' deve essere un dizionario.")


class ProfileManager:
    """Carica profili built-in e sovrascrive/aggiunge profili personalizzati utente."""

    def __init__(
        self,
        builtin_dir: Path | None = None,
        user_dir: Path | None = None,
    ) -> None:
        self.builtin_dir = builtin_dir or get_builtin_profiles_dir()
        self.user_dir = user_dir or get_user_profiles_dir()
        self.user_dir.mkdir(parents=True, exist_ok=True)
        self._profiles: dict[str, DeviceProfile] = {}
        self.reload()

    def reload(self) -> list[DeviceProfile]:
        self._profiles.clear()
        for directory in (self.builtin_dir, self.user_dir):
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    validate_profile_dict(data)
                    profile = DeviceProfile.from_dict(data, source_path=str(path))
                    self._profiles[profile.id] = profile
                except Exception:
                    # Salta file corrotti senza bloccare l'avvio dell'app
                    continue
        return self.list_profiles()

    def list_profiles(self) -> list[DeviceProfile]:
        return sorted(self._profiles.values(), key=lambda p: (p.vendor.lower(), p.name.lower()))

    def get(self, profile_id: str) -> DeviceProfile | None:
        return self._profiles.get(profile_id)

    def save_profile(self, profile: DeviceProfile) -> DeviceProfile:
        data = profile.to_dict()
        data["id"] = sanitize_profile_id(data["id"])
        validate_profile_dict(data)
        target_path = self.user_dir / f"{data['id']}.json"
        target_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        saved = DeviceProfile.from_dict(data, source_path=str(target_path))
        self._profiles[saved.id] = saved
        return saved

    def save_profile_from_json(self, json_text: str) -> DeviceProfile:
        try:
            data = json.loads(json_text)
        except json.JSONDecodeError as exc:
            raise ProfileValidationError(f"JSON non valido: {exc}") from exc
        validate_profile_dict(data)
        profile = DeviceProfile.from_dict(data)
        return self.save_profile(profile)

    def duplicate_profile(self, source_id: str, new_id: str, new_name: str) -> DeviceProfile:
        source = self.get(source_id)
        if not source:
            raise ProfileValidationError(f"Profilo sorgente '{source_id}' non trovato.")
        data = source.to_dict()
        data["id"] = sanitize_profile_id(new_id)
        data["name"] = new_name.strip() or f"{source.name} (Copia)"
        return self.save_profile(DeviceProfile.from_dict(data))

    def delete_user_profile(self, profile_id: str) -> bool:
        target = self.user_dir / f"{profile_id}.json"
        if target.exists():
            target.unlink()
            self.reload()
            return True
        return False

    def is_user_override(self, profile_id: str) -> bool:
        return (self.user_dir / f"{profile_id}.json").exists()

    def export_profile(self, profile_id: str, destination: Path) -> None:
        profile = self.get(profile_id)
        if not profile:
            raise ProfileValidationError(f"Profilo '{profile_id}' non trovato.")
        destination.write_text(
            json.dumps(profile.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def import_profile(self, source_file: Path) -> DeviceProfile:
        raw = source_file.read_text(encoding="utf-8")
        return self.save_profile_from_json(raw)
