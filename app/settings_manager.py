"""Gestione percorsi cross-platform (Windows/Linux, sorgente/PyInstaller) e impostazioni utente."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from app.models import AppSettings


def get_bundle_root() -> Path:
    """Restituisce la directory radice delle risorse dell'app (anche dentro .exe PyInstaller)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def get_user_data_dir() -> Path:
    """Cartella dati utente persistente (su Windows: %APPDATA%\\ModemConsoleConfigurator)."""
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        root = Path(base) / "ModemConsoleConfigurator"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        root = Path(xdg) / "modem-console-configurator"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_default_logs_dir() -> Path:
    logs = get_user_data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs


def get_cloud_cache_dir() -> Path:
    cache = get_user_data_dir() / "cloud_cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def get_user_profiles_dir() -> Path:
    profiles = get_user_data_dir() / "profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    return profiles


def get_builtin_profiles_dir() -> Path:
    return get_bundle_root() / "config" / "profiles"


def get_builtin_minime_dir() -> Path:
    return get_bundle_root() / "config" / "minime"


def get_example_cloud_dir() -> Path:
    return get_bundle_root() / "cloud_example"


class SettingsManager:
    """Carica e salva le impostazioni persistenti dell'applicazione."""

    def __init__(self, settings_path: Path | None = None) -> None:
        self.settings_path = settings_path or (get_user_data_dir() / "settings.json")

    def load(self) -> AppSettings:
        default_minime = get_builtin_minime_dir()
        fallback_dir = default_minime if default_minime.exists() else get_example_cloud_dir()
        if self.settings_path.exists():
            try:
                raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
                settings = AppSettings.from_dict(raw)
                if not settings.log_directory:
                    settings.log_directory = str(get_default_logs_dir())
                # Se la cartella salvata puntava ai vecchi esempi o non esiste più, usa la libreria Fastweb/Vodafone integrata
                if settings.cloud_source_type == "local_folder":
                    saved_dir = Path(settings.cloud_local_dir) if settings.cloud_local_dir else None
                    if (
                        not saved_dir
                        or not saved_dir.exists()
                        or saved_dir.name == "cloud_example"
                    ) and default_minime.exists():
                        settings.cloud_local_dir = str(default_minime)
                return settings
            except (json.JSONDecodeError, OSError, TypeError):
                pass

        settings = AppSettings(
            cloud_source_type="local_folder",
            cloud_local_dir=str(fallback_dir),
            log_directory=str(get_default_logs_dir()),
        )
        return settings

    def save(self, settings: AppSettings) -> None:
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(
            json.dumps(settings.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
