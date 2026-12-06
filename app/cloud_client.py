"""Client per scaricare e gestire le configurazioni 'Minime' dal cloud o da cartella sincronizzata."""

from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.models import AppSettings, CloudMinimalConfig
from app.settings_manager import get_cloud_cache_dir


class CloudClientError(RuntimeError):
    """Errore durante la connessione o il download dal cloud."""


class CloudMinimalClient:
    """Supporta 3 modalità di sorgente cloud per le configurazioni minime:
    1) 'http_index': URL verso un file index.json sul proprio cloud/server/GitHub/Nextcloud.
    2) 'local_folder': cartella locale sincronizzata (OneDrive, Google Drive, Nextcloud Desktop, Dropbox).
    3) 'direct_url': URL diretto a un singolo file di configurazione minima.
    Include cache offline automatica.
    """

    SUPPORTED_EXTS = {".cfg", ".conf", ".txt", ".rsc", ".cli"}

    def __init__(self, cache_dir: Path | None = None, timeout: float = 15.0) -> None:
        self.cache_dir = cache_dir or get_cloud_cache_dir()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout

    def _build_headers(self, settings: AppSettings) -> dict[str, str]:
        headers = {
            "User-Agent": "ModemConsoleConfigurator/1.0",
            "Accept": "application/json, text/plain, */*",
        }
        if settings.cloud_auth_type == "bearer" and settings.cloud_token.strip():
            headers["Authorization"] = f"Bearer {settings.cloud_token.strip()}"
        elif settings.cloud_auth_type == "basic" and settings.cloud_username.strip():
            token = base64.b64encode(
                f"{settings.cloud_username}:{settings.cloud_password}".encode("utf-8")
            ).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        return headers

    def _http_get_text(self, url: str, settings: AppSettings) -> str:
        req = urllib.request.Request(url, headers=self._build_headers(settings))
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            raise CloudClientError(f"Errore HTTP {exc.code} su {url}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise CloudClientError(f"Impossibile raggiungere il cloud ({url}): {exc.reason}") from exc
        except OSError as exc:
            raise CloudClientError(f"Errore di rete durante il download da {url}: {exc}") from exc

    def _cache_file_for(self, key: str, ext: str = ".cfg") -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        return self.cache_dir / f"{digest}{ext}"

    def list_minimal_configs(self, settings: AppSettings) -> tuple[list[CloudMinimalConfig], bool]:
        """Carica l'elenco delle configurazioni minime.

        Restituisce: (lista_configurazioni, from_cache)
        """
        source_type = settings.cloud_source_type

        if source_type == "local_folder":
            return self._list_from_local_folder(Path(settings.cloud_local_dir)), False

        if source_type == "direct_url":
            url = settings.cloud_url.strip()
            if not url:
                raise CloudClientError("Inserire l'URL diretto della configurazione minima.")
            filename = Path(urllib.parse.urlparse(url).path).name or "config_minima.cfg"
            item = CloudMinimalConfig(
                id="direct-cloud-config",
                name=f"Configurazione Cloud ({filename})",
                vendor="Generico",
                profile_id="",
                url=url,
                description=f"Link diretto: {url}",
            )
            return [item], False

        # Modalità http_index
        index_url = settings.cloud_url.strip()
        if not index_url:
            raise CloudClientError("Inserire l'URL dell'indice cloud (es. https://.../index.json).")

        cache_index = self._cache_file_for(f"index::{index_url}", ext=".json")
        try:
            raw_json = self._http_get_text(index_url, settings)
            cache_index.write_text(raw_json, encoding="utf-8")
            return self._parse_index_json(raw_json, base_url=index_url), False
        except CloudClientError:
            if cache_index.exists():
                cached_json = cache_index.read_text(encoding="utf-8")
                return self._parse_index_json(cached_json, base_url=index_url), True
            raise

    def _parse_index_json(self, raw_json: str, base_url: str) -> list[CloudMinimalConfig]:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise CloudClientError(f"Il file catalogo cloud non è un JSON valido: {exc}") from exc

        entries = data.get("configs", data if isinstance(data, list) else [])
        if not isinstance(entries, list):
            raise CloudClientError("Formato catalogo cloud non valido: attesa lista 'configs'.")

        results: list[CloudMinimalConfig] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            item = CloudMinimalConfig.from_dict(entry)
            if item.url and not item.url.startswith(("http://", "https://")):
                item.url = urllib.parse.urljoin(base_url, item.url)
            results.append(item)
        return results

    def _list_from_local_folder(self, folder: Path) -> list[CloudMinimalConfig]:
        if not folder or not str(folder).strip():
            raise CloudClientError("Selezionare una cartella locale sincronizzata col cloud.")
        if not folder.exists() or not folder.is_dir():
            raise CloudClientError(f"La cartella cloud '{folder}' non esiste.")

        index_file = folder / "index.json"
        if index_file.exists():
            raw = index_file.read_text(encoding="utf-8")
            try:
                data = json.loads(raw)
                entries = data.get("configs", data if isinstance(data, list) else [])
                results: list[CloudMinimalConfig] = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    item = CloudMinimalConfig.from_dict(entry)
                    rel = item.url or item.local_file
                    if rel and not rel.startswith(("http://", "https://")):
                        item.local_file = str((folder / rel).resolve())
                    results.append(item)
                return results
            except json.JSONDecodeError as exc:
                raise CloudClientError(f"File index.json nella cartella cloud non valido: {exc}") from exc

        # Scansione ricorsiva dei file di configurazione presenti nella cartella (es. Fastweb/Vodafone/Vendor/Tecnologia)
        results = []
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in self.SUPPORTED_EXTS:
                continue
            if path.name.startswith("."):
                continue
            try:
                if path.stat().st_size < 15:
                    continue
            except OSError:
                continue

            rel_path = path.relative_to(folder)
            rel_parts = [p for p in rel_path.parts[:-1]]
            full_lower = str(rel_path).lower()

            operator = "Generico"
            if "fastweb" in full_lower:
                operator = "Fastweb"
            elif "vodafone" in full_lower:
                operator = "Vodafone"
            elif "wind3" in full_lower or "wind" in full_lower:
                operator = "Wind3"
            elif "/tim/" in f"/{full_lower}" or full_lower.startswith("tim/"):
                operator = "TIM"

            vendor = "Generico"
            profile_id = ""
            if "tplink" in full_lower or "tp-link" in full_lower or "sg22" in full_lower or "sg24" in full_lower:
                vendor, profile_id = "TP-Link", "tplink_switch"
            elif "imola" in full_lower or "tiesse" in full_lower:
                vendor, profile_id = "Tiesse Imola", "tiesse_imola"
            elif "adb" in full_lower or "vmb8802" in full_lower or "dva6800" in full_lower or "6800" in full_lower or "vm5722" in full_lower:
                vendor, profile_id = "ADB", "adb_router"
            elif "cisco" in full_lower or "asr" in full_lower or "43xx" in full_lower or "4xxx" in full_lower:
                vendor, profile_id = "Cisco", "cisco_ios"
            elif "huawei" in full_lower or "hua" in path.stem.lower() or "ar6" in full_lower or "ar12" in full_lower or "ar22" in full_lower or "ar169" in full_lower or "ar20" in full_lower or "s5731" in full_lower:
                vendor, profile_id = "Huawei", "huawei_vrp"
            elif "aethra" in full_lower or "bg85" in full_lower or "bg75" in full_lower or "sv60" in full_lower or "xv94" in full_lower or "xv88" in full_lower or "xg95" in full_lower or "1242ew" in full_lower:
                vendor, profile_id = "Aethra", "aethra_atos"
            elif "mikrotik" in full_lower or path.suffix.lower() == ".rsc":
                vendor, profile_id = "MikroTik", "mikrotik_routeros"

            # Costruisce una categoria pulita dalle sottocartelle (escludendo il nome operatore)
            cat_parts = [p for p in rel_parts if p.lower() not in ("fastweb", "vodafone", "wind3", "tim")]
            category = " / ".join(cat_parts) if cat_parts else vendor
            clean_name = path.stem.replace("_", " ").strip()

            results.append(
                CloudMinimalConfig(
                    id=str(rel_path.with_suffix("")).replace("\\", "/"),
                    name=clean_name,
                    vendor=vendor,
                    profile_id=profile_id,
                    url="",
                    description=f"{operator} • {category}" if operator != "Generico" else f"File locale: {path.name}",
                    local_file=str(path.resolve()),
                    operator=operator,
                    category=category,
                )
            )
        return results

    def fetch_config_content(self, item: CloudMinimalConfig, settings: AppSettings) -> tuple[str, bool]:
        """Scarica o legge il testo di una configurazione minima.

        Restituisce: (contenuto_testuale, from_cache)
        """
        if item.local_file:
            path = Path(item.local_file)
            if not path.exists():
                raise CloudClientError(f"File configurazione non trovato: {path}")
            raw = path.read_bytes()
            try:
                return raw.decode("utf-8"), False
            except UnicodeDecodeError:
                return raw.decode("cp1252", errors="replace"), False

        if not item.url:
            raise CloudClientError(f"La configurazione '{item.name}' non ha un URL o file associato.")

        cache_file = self._cache_file_for(f"cfg::{item.id}::{item.url}", ext=".cfg")
        try:
            content = self._http_get_text(item.url, settings)
            cache_file.write_text(content, encoding="utf-8")
            return content, False
        except CloudClientError:
            if cache_file.exists():
                return cache_file.read_text(encoding="utf-8"), True
            raise
