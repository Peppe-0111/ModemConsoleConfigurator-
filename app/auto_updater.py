"""Auto-updater integrato basato su GitHub Releases per l'eseguibile Windows (.exe).

Flusso completo su Windows (.exe compilato con PyInstaller):
1. All'avvio controlla se esiste un marker locale `update_notice.json` creato prima del riavvio:
   se la versione corrente corrisponde a quella installata, restituisce la notifica per mostrare
   il popup di avvenuto aggiornamento (una sola volta).
2. In background interroga l'API pubblica GitHub (`releases/latest`) per verificare se è uscita
   una versione più recente di `__version__`.
3. Se trova un aggiornamento, scarica il nuovo `.exe` in `%APPDATA%\\ModemConsoleConfigurator\\updates\\`,
   ne verifica l'integrità (header PE `MZ` + eventuale checksum `.sha256` allegato alla release),
   salva il marker `update_notice.json` e avvia un mini-script `.cmd` invisibile che attende la
   chiusura del processo corrente, sostituisce il vecchio `.exe` e riavvia automaticamente la nuova versione.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app import __app_name__, __exe_asset_name__, __github_repo__, __github_token__, __version__
from app.settings_manager import get_user_data_dir


GITHUB_API_BASE = "https://api.github.com"
UPDATE_NOTICE_FILENAME = "update_notice.json"
DEFAULT_TIMEOUT_SECONDS = 8.0
DOWNLOAD_TIMEOUT_SECONDS = 60.0
DOWNLOAD_CHUNK_SIZE = 65536


class UpdateError(Exception):
    """Errore durante il controllo, download o applicazione di un aggiornamento."""


@dataclass
class ReleaseInfo:
    """Metadati di una GitHub Release contenente l'eseguibile Windows."""

    version: str
    tag_name: str
    download_url: str
    asset_name: str
    asset_size: int = 0
    release_notes: str = ""
    html_url: str = ""
    sha256_url: str = ""
    use_api_asset_download: bool = False


@dataclass
class UpdateNotice:
    """Notifica persistita prima del riavvio per mostrare il popup post-aggiornamento."""

    from_version: str
    to_version: str
    release_notes: str = ""
    updated_at: str = ""


def parse_version(version_str: str) -> tuple[int, ...]:
    """Converte una stringa versione (es. 'v1.2.3', '1.2.0-beta1') in tupla confrontabile."""
    cleaned = (version_str or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    # Estrae solo la parte numerica principale (es. '1.2.3' da '1.2.3-rc1')
    core = re.split(r"[-+\s]", cleaned, maxsplit=1)[0]
    parts = re.findall(r"\d+", core)
    if not parts:
        return (0,)
    nums = [int(p) for p in parts]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums)


def is_newer_version(remote_version: str, current_version: str = __version__) -> bool:
    """Restituisce True solo se `remote_version` è strettamente maggiore di `current_version`."""
    return parse_version(remote_version) > parse_version(current_version)


def normalize_github_repo(repo_input: str) -> str:
    """Normalizza 'utente/repo' accettando anche URL completi GitHub."""
    raw = (repo_input or "").strip()
    if not raw:
        return ""
    raw = re.sub(r"^https?://(?:www\.)?github\.com/", "", raw, flags=re.IGNORECASE)
    raw = raw.strip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]
    parts = [p for p in raw.split("/") if p]
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return ""


def get_effective_github_repo(configured_repo: str = "") -> str:
    """Restituisce il repository GitHub configurato (impostazioni utente o default integrato)."""
    return normalize_github_repo(configured_repo) or normalize_github_repo(__github_repo__)


def get_effective_github_token(configured_token: str = "") -> str:
    """Restituisce il token GitHub solo lettura (impostazioni utente o default iniettato in build)."""
    return (configured_token or "").strip() or (__github_token__ or "").strip()


def is_frozen_windows_exe() -> bool:
    """True solo quando l'app gira come .exe compilato su Windows (PyInstaller)."""
    return bool(getattr(sys, "frozen", False)) and sys.platform.startswith("win")


def get_current_exe_path() -> Path:
    """Restituisce il percorso dell'eseguibile corrente."""
    return Path(sys.executable).resolve()


def get_updates_dir(user_data_dir: Path | None = None) -> Path:
    base = user_data_dir or get_user_data_dir()
    upd = base / "updates"
    upd.mkdir(parents=True, exist_ok=True)
    return upd


def get_update_notice_path(user_data_dir: Path | None = None) -> Path:
    base = user_data_dir or get_user_data_dir()
    return base / UPDATE_NOTICE_FILENAME


def write_update_notice(
    from_version: str,
    to_version: str,
    release_notes: str = "",
    user_data_dir: Path | None = None,
) -> Path:
    """Salva il marker che farà comparire il popup al primo avvio della nuova versione."""
    notice_path = get_update_notice_path(user_data_dir)
    notice_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "from_version": from_version,
        "to_version": to_version,
        "release_notes": release_notes,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    notice_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return notice_path


def consume_update_notice(
    current_version: str = __version__,
    user_data_dir: Path | None = None,
) -> UpdateNotice | None:
    """Legge e rimuove il marker di avvenuto aggiornamento se corrisponde alla versione attuale.

    Se la sostituzione dell'.exe non fosse riuscita e fosse ripartita la vecchia versione,
    non mostra un falso avviso di aggiornamento completato (e rimuove il marker stantio).
    """
    notice_path = get_update_notice_path(user_data_dir)
    if not notice_path.exists():
        return None
    try:
        raw = json.loads(notice_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        try:
            notice_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    try:
        notice_path.unlink(missing_ok=True)
    except OSError:
        pass

    from_ver = str(raw.get("from_version", "")).strip()
    to_ver = str(raw.get("to_version", "")).strip()
    if not to_ver:
        return None

    # Mostra il popup solo se la versione attualmente in esecuzione ha raggiunto almeno to_version
    if parse_version(current_version) >= parse_version(to_ver):
        return UpdateNotice(
            from_version=from_ver,
            to_version=to_ver,
            release_notes=str(raw.get("release_notes", "") or "").strip(),
            updated_at=str(raw.get("updated_at", "") or "").strip(),
        )
    return None


class _StripAuthOnCrossHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Rimuove l'header Authorization quando GitHub fa redirect verso objects.githubusercontent.com."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_host = urllib.parse.urlparse(req.full_url).netloc.lower()
        new_host = urllib.parse.urlparse(newurl).netloc.lower()
        if old_host != new_host:
            for key in list(new_req.headers.keys()):
                if key.lower() in ("authorization", "x-github-api-version"):
                    new_req.remove_header(key)
            for key in list(new_req.unredirected_hdrs.keys()):
                if key.lower() in ("authorization", "x-github-api-version"):
                    new_req.remove_header(key)
        return new_req


def _build_request(
    url: str,
    accept: str = "application/vnd.github+json",
    github_token: str = "",
) -> urllib.request.Request:
    headers = {
        "User-Agent": f"ModemConsoleConfigurator/{__version__}",
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (github_token or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _open_url(req: urllib.request.Request, timeout: float) -> Any:
    opener = urllib.request.build_opener(
        _StripAuthOnCrossHostRedirectHandler(),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )
    return opener.open(req, timeout=timeout)


def _asset_download_url(asset: dict[str, Any], use_api_url: bool) -> str:
    """Per repo privati usa l'endpoint API `url` (con Bearer token), altrimenti `browser_download_url`."""
    if use_api_url and asset.get("url"):
        return str(asset["url"])
    return str(asset.get("browser_download_url") or asset.get("url") or "")


def _select_exe_asset(assets: list[dict[str, Any]], preferred_name: str = __exe_asset_name__) -> dict[str, Any] | None:
    """Sceglie l'asset .exe migliore dalla release GitHub."""
    pref_low = preferred_name.lower()
    for asset in assets:
        name = str(asset.get("name", ""))
        if name.lower() == pref_low and (asset.get("browser_download_url") or asset.get("url")):
            return asset
    for asset in assets:
        name = str(asset.get("name", ""))
        if name.lower().endswith(".exe") and (asset.get("browser_download_url") or asset.get("url")):
            return asset
    return None


def _find_sha256_asset_url(assets: list[dict[str, Any]], exe_name: str, use_api_url: bool = False) -> str:
    """Cerca un file checksum .sha256 associato all'eseguibile nella release."""
    target_names = {
        f"{exe_name}.sha256".lower(),
        f"{exe_name}.sha256.txt".lower(),
        "sha256sums.txt",
    }
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name in target_names:
            dl = _asset_download_url(asset, use_api_url=use_api_url)
            if dl:
                return dl
    return ""


def check_for_update(
    github_repo: str,
    current_version: str = __version__,
    preferred_asset_name: str = __exe_asset_name__,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    api_base: str = GITHUB_API_BASE,
    github_token: str = "",
) -> ReleaseInfo | None:
    """Controlla l'ultima GitHub Release (pubblica o privata con token); restituisce `ReleaseInfo` se più nuova."""
    repo = normalize_github_repo(github_repo)
    if not repo:
        return None

    token = (github_token or "").strip()
    url = f"{api_base.rstrip('/')}/repos/{repo}/releases/latest"
    req = _build_request(url, github_token=token)
    try:
        with _open_url(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # Nessuna release pubblicata oppure repository privato senza token valido
            return None
        if exc.code == 401:
            raise UpdateError("Token GitHub non valido o scaduto (HTTP 401).") from exc
        raise UpdateError(f"Errore GitHub API (HTTP {exc.code}): {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Impossibile contattare GitHub: {exc.reason}") from exc
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise UpdateError(f"Risposta GitHub non valida: {exc}") from exc

    if payload.get("draft") or payload.get("prerelease"):
        return None

    tag_name = str(payload.get("tag_name", "")).strip()
    if not tag_name:
        return None

    remote_version = tag_name[1:] if tag_name.lower().startswith("v") else tag_name
    if not is_newer_version(remote_version, current_version):
        return None

    assets = payload.get("assets") or []
    if not isinstance(assets, list):
        return None

    exe_asset = _select_exe_asset(assets, preferred_name=preferred_asset_name)
    if not exe_asset:
        return None

    use_api_dl = bool(token)
    asset_name = str(exe_asset.get("name", preferred_asset_name))
    download_url = _asset_download_url(exe_asset, use_api_url=use_api_dl)
    if not download_url:
        return None
    sha256_url = _find_sha256_asset_url(assets, asset_name, use_api_url=use_api_dl)

    return ReleaseInfo(
        version=remote_version,
        tag_name=tag_name,
        download_url=download_url,
        asset_name=asset_name,
        asset_size=int(exe_asset.get("size") or 0),
        release_notes=str(payload.get("body") or "").strip(),
        html_url=str(payload.get("html_url") or "").strip(),
        sha256_url=sha256_url,
        use_api_asset_download=use_api_dl,
    )


def _fetch_expected_sha256(
    sha256_url: str,
    asset_name: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    github_token: str = "",
) -> str:
    """Scarica ed estrae l'hash SHA-256 atteso dal file checksum della release."""
    req = _build_request(sha256_url, accept="application/octet-stream", github_token=github_token)
    with _open_url(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace").strip()

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.match(r"^([0-9a-fA-F]{64})(?:\s+\*?(.+))?$", line)
        if not match:
            continue
        digest = match.group(1).lower()
        fname = (match.group(2) or "").strip()
        if not fname or Path(fname).name.lower() == asset_name.lower():
            return digest
    return ""


def download_release_exe(
    release: ReleaseInfo,
    destination_dir: Path | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
    timeout: float = DOWNLOAD_TIMEOUT_SECONDS,
    github_token: str = "",
) -> Path:
    """Scarica il nuovo `.exe`, verifica header PE (`MZ`) ed eventuale SHA-256, e restituisce il file pronto."""
    upd_dir = destination_dir or get_updates_dir()
    upd_dir.mkdir(parents=True, exist_ok=True)

    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", release.version)
    final_path = upd_dir / f"ModemConsoleConfigurator_{safe_ver}.exe"
    part_path = upd_dir / f"ModemConsoleConfigurator_{safe_ver}.exe.part"

    token = (github_token or "").strip() if release.use_api_asset_download or github_token else ""
    req = _build_request(release.download_url, accept="application/octet-stream", github_token=token)
    hasher = hashlib.sha256()
    downloaded = 0

    try:
        with _open_url(req, timeout=timeout) as resp:
            content_length = int(resp.headers.get("Content-Length") or release.asset_size or 0)
            with part_path.open("wb") as fp:
                first_chunk = True
                while True:
                    chunk = resp.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    if first_chunk:
                        first_chunk = False
                        if not chunk.startswith(b"MZ"):
                            raise UpdateError(
                                "Il file scaricato non è un eseguibile Windows valido (header MZ mancante)."
                            )
                    fp.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(downloaded, content_length)
    except UpdateError:
        part_path.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError) as exc:
        part_path.unlink(missing_ok=True)
        raise UpdateError(f"Errore durante il download dell'aggiornamento: {exc}") from exc

    if downloaded < 1024:
        part_path.unlink(missing_ok=True)
        raise UpdateError("Il file scaricato è troppo piccolo o incompleto.")

    if release.sha256_url:
        try:
            expected = _fetch_expected_sha256(
                release.sha256_url,
                release.asset_name,
                github_token=token,
            )
        except Exception as exc:
            part_path.unlink(missing_ok=True)
            raise UpdateError(f"Impossibile verificare il checksum SHA-256: {exc}") from exc
        if expected and hasher.hexdigest().lower() != expected:
            part_path.unlink(missing_ok=True)
            raise UpdateError("Checksum SHA-256 non corrispondente: aggiornamento annullato per sicurezza.")

    os.replace(part_path, final_path)
    return final_path


def build_clean_relaunch_env(
    base_env: dict[str, str] | None = None,
    meipass: str | None = None,
) -> dict[str, str]:
    """Costruisce un ambiente Windows pulito privo delle variabili temporanee di PyInstaller.

    Senza questa pulizia, PyInstaller 6 (--onefile) eredita `_PYI_PARENT_PROCESS_LEVEL`,
    `_PYI_APPLICATION_HOME_DIR`, `_MEIPASS2` e il vecchio `_MEI*` nel `PATH`, causando
    blocchi o crash al riavvio dell'.exe aggiornato.
    """
    env = dict(os.environ if base_env is None else base_env)

    exact_remove = {
        "PYTHONHOME",
        "PYTHONPATH",
        "TCL_LIBRARY",
        "TK_LIBRARY",
        "QT_PLUGIN_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "QML_IMPORT_PATH",
        "QML2_IMPORT_PATH",
    }
    for key in list(env.keys()):
        upper = key.upper()
        if upper.startswith("_PYI_") or upper.startswith("_MEI") or upper in exact_remove:
            env.pop(key, None)

    mei_dir = meipass if meipass is not None else str(getattr(sys, "_MEIPASS", "") or "")
    if mei_dir:
        mei_norm = os.path.normcase(os.path.normpath(mei_dir))
        for path_key in ("PATH", "Path"):
            if path_key in env:
                sep = ";" if ";" in env[path_key] or sys.platform.startswith("win") else os.pathsep
                kept = []
                for entry in env[path_key].split(sep):
                    if not entry:
                        continue
                    entry_norm = os.path.normcase(os.path.normpath(entry))
                    if (
                        entry_norm == mei_norm
                        or entry_norm.startswith(mei_norm + "\\")
                        or entry_norm.startswith(mei_norm + "/")
                    ):
                        continue
                    kept.append(entry)
                env[path_key] = sep.join(kept)
    return env


def cleanup_old_update_artifacts(
    target_exe: Path | None = None,
    user_data_dir: Path | None = None,
) -> None:
    """Rimuove eventuali residui `.old` lasciati dalla sostituzione precedente."""
    try:
        exe_path = (target_exe or get_current_exe_path()).resolve()
        old_backup = Path(f"{exe_path}.old")
        if old_backup.exists():
            old_backup.unlink(missing_ok=True)
    except OSError:
        pass

    try:
        upd_dir = get_updates_dir(user_data_dir)
        for stale in upd_dir.glob("*.part"):
            stale.unlink(missing_ok=True)
    except OSError:
        pass


def build_windows_updater_script(
    pid: int,
    target_exe: Path,
    staged_exe: Path,
    extra_args: list[str] | None = None,
    log_file: Path | None = None,
) -> str:
    """Genera lo script `.cmd` silenzioso che sostituisce l'.exe e riavvia la nuova versione."""
    target = str(target_exe)
    target_dir = str(target_exe.parent)
    staged = str(staged_exe)
    backup = f"{target}.old"
    log_path = str(log_file) if log_file else ""
    args_str = " ".join(f'"{a}"' for a in (extra_args or []))
    launch_line = f'start "" /D "%TARGET_DIR%" "%TARGET%" {args_str}'.rstrip()

    lines = [
        "@echo off",
        "chcp 65001 >NUL 2>&1",
        "setlocal EnableExtensions",
        f'set "TARGET={target}"',
        f'set "TARGET_DIR={target_dir}"',
        f'set "STAGED={staged}"',
        f'set "BACKUP={backup}"',
        f"set PID={int(pid)}",
    ]
    if log_path:
        lines.append(f'set "LOG={log_path}"')
        lines.append('>>"%LOG%" echo [%DATE% %TIME%] Avvio sostituzione aggiornamento (old PID=%PID%)')

    lines.extend(
        [
            "REM Attende 2 secondi che la finestra e il bootloader PyInstaller si chiudano",
            "ping -n 3 127.0.0.1 >NUL",
            "",
            "set /a TRIES=0",
            ":try_replace",
            'if exist "%BACKUP%" del /F /Q "%BACKUP%" >NUL 2>&1',
            'move /Y "%TARGET%" "%BACKUP%" >NUL 2>&1',
            "if errorlevel 1 (",
            "    set /a TRIES+=1",
            "    if %TRIES% GEQ 25 goto launch_app",
            "    ping -n 2 127.0.0.1 >NUL",
            "    goto try_replace",
            ")",
            'copy /Y /B "%STAGED%" "%TARGET%" >NUL 2>&1',
            "if errorlevel 1 (",
            '    move /Y "%BACKUP%" "%TARGET%" >NUL 2>&1',
            "    set /a TRIES+=1",
            "    if %TRIES% GEQ 25 goto launch_app",
            "    ping -n 2 127.0.0.1 >NUL",
            "    goto try_replace",
            ")",
            'del /F /Q "%STAGED%" >NUL 2>&1',
            'del /F /Q "%BACKUP%" >NUL 2>&1',
        ]
    )
    if log_path:
        lines.append('>>"%LOG%" echo [%DATE% %TIME%] Sostituzione completata, avvio nuovo eseguibile')

    lines.extend(
        [
            "",
            ":launch_app",
            launch_line,
            'del /F /Q "%~f0" >NUL 2>&1',
            "endlocal",
            "exit /b 0",
        ]
    )
    return "\r\n".join(lines) + "\r\n"


def launch_windows_self_update(
    staged_exe: Path,
    release: ReleaseInfo,
    current_version: str = __version__,
    target_exe: Path | None = None,
    user_data_dir: Path | None = None,
) -> Path:
    """Scrive il marker post-aggiornamento e lancia lo script `.cmd` invisibile di sostituzione e riavvio."""
    if not sys.platform.startswith("win"):
        raise UpdateError("La sostituzione automatica dell'eseguibile è supportata solo su Windows.")

    exe_path = (target_exe or get_current_exe_path()).resolve()
    staged_path = staged_exe.resolve()
    if not staged_path.exists():
        raise UpdateError(f"File aggiornamento non trovato: {staged_path}")

    # Verifica che la cartella dell'.exe sia scrivibile prima di chiudere l'app
    test_probe = exe_path.parent / f".mcc_write_test_{os.getpid()}.tmp"
    try:
        test_probe.write_bytes(b"ok")
        test_probe.unlink(missing_ok=True)
    except OSError as exc:
        raise UpdateError(
            f"Permessi insufficienti per aggiornare {exe_path}. "
            "Sposta l'eseguibile in una cartella scrivibile (es. Desktop o Documenti) "
            "oppure avvia come Amministratore."
        ) from exc

    write_update_notice(
        from_version=current_version,
        to_version=release.version,
        release_notes=release.release_notes,
        user_data_dir=user_data_dir,
    )

    log_file = get_updates_dir(user_data_dir) / "updater.log"
    script_content = build_windows_updater_script(
        pid=os.getpid(),
        target_exe=exe_path,
        staged_exe=staged_path,
        log_file=log_file,
    )
    script_path = Path(tempfile.gettempdir()) / f"mcc_updater_{os.getpid()}.cmd"
    script_path.write_text(script_content, encoding="utf-8")

    # NON combinare CREATE_NO_WINDOW con DETACHED_PROCESS (combinazione invalida su Windows
    # che fa comparire la finestra nera del prompt).
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    )
    clean_env = build_clean_relaunch_env()
    subprocess.Popen(
        ["cmd.exe", "/d", "/c", str(script_path)],
        cwd=tempfile.gettempdir(),
        env=clean_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )
    return script_path
