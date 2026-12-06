"""Supporto avanzato per aggiornamento firmware via Web/LAN (ADB epiCentro, CFE mini-web e router HTTP/HTTPS).

Gestisce:
- Rilevamento automatico dell'IP gateway LAN del modem (Windows/Linux)
- Sessioni HTTP/HTTPS con cookie (CookieJar), Basic Auth, Digest Auth e certificati self-signed
- Login automatico su form HTML (con campi nascosti / token CSRF)
- Rilevamento automatico della pagina e del form di upload firmware (<input type="file">) + token CSRF
- Invio multipart/form-data con Referer e logging passo-passo
"""

from __future__ import annotations

import base64
import http.cookiejar
import mimetypes
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable


class WebUpgradeError(RuntimeError):
    """Errore durante la verifica, il login o l'invio del firmware via HTTP/HTTPS."""


ADB_CANDIDATE_UPGRADE_PATHS = (
    "/ui/dboard/system/upgrade",
    "/ui/dboard/settings/upgrade",
    "/ui/dboard/settings/management",
    "/ui/dboard/system/management",
    "/ui/dboard/management/upgrade",
    "/management/upgrade",
    "/system/upgrade",
    "/upgrade.html",
    "/upload.html",
    "/firmware.html",
    "/",
)

ADB_CANDIDATE_LOGIN_PATHS = (
    "/ui/login",
    "/login.html",
    "/login",
    "/",
)


@dataclass
class WebUpgradeTarget:
    host: str = "192.168.1.1"
    scheme: str = "http"  # http | https
    port: int = 80
    page_path: str = "/ui/dboard/system/upgrade"
    upload_path: str = ""  # Se vuoto -> rilevamento automatico del form dalla WebGUI
    file_field: str = "firmware"
    username: str = "admin"
    password: str = ""
    verify_ssl: bool = False

    def _base_url(self) -> str:
        clean_host = self.host.strip()
        if clean_host.startswith(("http://", "https://")):
            return clean_host.rstrip("/")
        scheme = self.scheme.strip().lower() or "http"
        default_port = 443 if scheme == "https" else 80
        port_part = f":{self.port}" if self.port and self.port != default_port else ""
        return f"{scheme}://{clean_host}{port_part}"

    def build_url(self, path: str) -> str:
        p = (path or "/").strip()
        if p.startswith(("http://", "https://")):
            return p
        if not p.startswith("/"):
            p = f"/{p}"
        return f"{self._base_url()}{p}"

    def build_page_url(self) -> str:
        return self.build_url(self.page_path or "/")

    def build_upload_url(self) -> str:
        return self.build_url(self.upload_path or self.page_path or "/")


@dataclass
class ParsedHtmlForm:
    action: str = ""
    method: str = "GET"
    enctype: str = ""
    inputs: list[dict[str, str]] = field(default_factory=list)

    @property
    def has_password_field(self) -> bool:
        return any(inp.get("type", "").lower() == "password" for inp in self.inputs)

    @property
    def file_field_name(self) -> str:
        for inp in self.inputs:
            if inp.get("type", "").lower() == "file":
                return inp.get("name", "") or "firmware"
        return ""

    @property
    def has_file_field(self) -> bool:
        return any(inp.get("type", "").lower() == "file" for inp in self.inputs)


class _SimpleFormParser(HTMLParser):
    """Estrae tutti i <form> e i rispettivi <input> da una pagina HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[ParsedHtmlForm] = []
        self._current: ParsedHtmlForm | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "form":
            self._current = ParsedHtmlForm(
                action=attr_map.get("action", ""),
                method=(attr_map.get("method", "GET") or "GET").upper(),
                enctype=attr_map.get("enctype", "").lower(),
            )
            self.forms.append(self._current)
        elif t == "input" and self._current is not None:
            self._current.inputs.append(
                {
                    "type": (attr_map.get("type", "text") or "text").lower(),
                    "name": attr_map.get("name", ""),
                    "value": attr_map.get("value", ""),
                    "id": attr_map.get("id", ""),
                }
            )

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form":
            self._current = None


def parse_html_forms(html: str) -> list[ParsedHtmlForm]:
    parser = _SimpleFormParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.forms


def detect_local_gateway_ip() -> str:
    """Rileva l'IP del gateway predefinito LAN (Windows ipconfig/route o Linux ip route)."""
    try:
        if sys.platform.startswith("win"):
            out = subprocess.check_output(
                ["route", "PRINT", "0.0.0.0"],
                text=True,
                errors="replace",
                timeout=3.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 3 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                    if re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", parts[2]):
                        return parts[2]
        else:
            out = subprocess.check_output(["ip", "route", "show", "default"], text=True, errors="replace", timeout=3.0)
            m = re.search(r"default\s+via\s+(\d{1,3}(?:\.\d{1,3}){3})", out)
            if m:
                return m.group(1)
    except Exception:
        pass
    return "192.168.1.1"


def _build_ssl_context(verify_ssl: bool) -> ssl.SSLContext:
    if verify_ssl:
        return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_headers(username: str, password: str, referer: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ModemConsoleConfigurator/2.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if username.strip():
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
    if referer:
        headers["Referer"] = referer
    return headers


def _build_session_opener(target: WebUpgradeTarget) -> tuple[urllib.request.OpenerDirector, http.cookiejar.CookieJar]:
    cj = http.cookiejar.CookieJar()
    pwd_mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    if target.username.strip():
        pwd_mgr.add_password(None, target._base_url(), target.username.strip(), target.password)
    ctx = _build_ssl_context(target.verify_ssl)
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(cj),
        urllib.request.HTTPBasicAuthHandler(pwd_mgr),
        urllib.request.HTTPDigestAuthHandler(pwd_mgr),
        urllib.request.HTTPSHandler(context=ctx),
    )
    return opener, cj


def check_web_reachable(target: WebUpgradeTarget, timeout: float = 5.0) -> tuple[bool, str]:
    """Verifica se l'interfaccia Web del modem/router è raggiungibile via LAN (prova anche HTTPS/root)."""
    opener, _ = _build_session_opener(target)
    candidate_urls = [target.build_page_url()]
    root_url = target.build_url("/")
    if root_url not in candidate_urls:
        candidate_urls.append(root_url)

    last_err = ""
    for url in candidate_urls:
        req = urllib.request.Request(url, headers=_auth_headers(target.username, target.password), method="GET")
        try:
            with opener.open(req, timeout=timeout) as resp:
                html = resp.read(8192).decode("utf-8", errors="replace")
                forms = parse_html_forms(html)
                extra = ""
                if any(f.has_file_field for f in forms):
                    extra = " • Form upload firmware rilevato!"
                elif any(f.has_password_field for f in forms):
                    extra = " • Pagina login WebGUI rilevata"
                return True, f"Raggiungibile (HTTP {resp.status}) - {resp.geturl()}{extra}"
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return True, f"WebGUI raggiungibile (richiede login HTTP {exc.code}) - {url}"
            last_err = f"HTTP {exc.code}: {exc.reason}"
        except Exception as exc:
            last_err = str(exc)

    return False, f"WebGUI non raggiungibile su {target._base_url()}: {last_err}"


def open_upgrade_page(target: WebUpgradeTarget) -> str:
    """Apre la pagina Web di aggiornamento del modem nel browser predefinito."""
    url = target.build_page_url()
    webbrowser.open(url)
    return url


def build_multipart_body(
    file_path: Path,
    file_field: str = "firmware",
    extra_fields: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """Costruisce il payload HTTP multipart/form-data per inviare un file firmware."""
    boundary = f"----ModemConsoleBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []

    for key, val in (extra_fields or {}).items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )

    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    file_bytes = file_path.read_bytes()
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


def _try_form_login(
    opener: urllib.request.OpenerDirector,
    page_url: str,
    login_form: ParsedHtmlForm,
    username: str,
    password: str,
    timeout: float,
    log: Callable[[str], None],
) -> tuple[str, str]:
    """Compila e invia un form HTML di login (inclusi campi hidden / CSRF) mantenendo i cookie di sessione."""
    payload: dict[str, str] = {}
    user_filled = False
    pass_filled = False

    for inp in login_form.inputs:
        itype = inp.get("type", "text").lower()
        name = inp.get("name", "")
        if not name:
            continue
        if itype == "hidden":
            payload[name] = inp.get("value", "")
        elif itype == "password" and not pass_filled:
            payload[name] = password
            pass_filled = True
        elif itype in ("text", "email") and not user_filled:
            payload[name] = username
            user_filled = True
        elif itype == "submit" and inp.get("value"):
            payload[name] = inp.get("value", "")

    if not user_filled and username:
        payload["username"] = username
    if not pass_filled:
        payload["password"] = password

    action_url = urllib.parse.urljoin(page_url, login_form.action or "")
    encoded = urllib.parse.urlencode(payload).encode("utf-8")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ModemConsoleConfigurator/2.0",
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": page_url,
    }
    log(f"Invio login WebGUI su {action_url} (utente: '{username}')...")
    req = urllib.request.Request(action_url, data=encoded, headers=headers, method="POST")
    with opener.open(req, timeout=timeout) as resp:
        html = resp.read(65536).decode("utf-8", errors="replace")
        return resp.geturl(), html


def _find_upload_form(
    opener: urllib.request.OpenerDirector,
    target: WebUpgradeTarget,
    initial_url: str,
    initial_html: str,
    timeout: float,
    log: Callable[[str], None],
) -> tuple[str, ParsedHtmlForm] | None:
    """Cerca il form HTML con <input type='file'> nella pagina corrente o nei percorsi noti ADB/router."""
    # Controlla prima la pagina già caricata
    for f in parse_html_forms(initial_html):
        if f.has_file_field:
            return initial_url, f

    checked: set[str] = {initial_url}
    candidates: list[str] = []
    if target.page_path.strip():
        candidates.append(target.page_path.strip())
    for p in ADB_CANDIDATE_UPGRADE_PATHS:
        if p not in candidates:
            candidates.append(p)

    for rel_path in candidates:
        url = target.build_url(rel_path)
        if url in checked:
            continue
        checked.add(url)
        try:
            req = urllib.request.Request(
                url,
                headers=_auth_headers(target.username, target.password, referer=initial_url),
                method="GET",
            )
            with opener.open(req, timeout=timeout) as resp:
                final_url = resp.geturl()
                html = resp.read(65536).decode("utf-8", errors="replace")
                for f in parse_html_forms(html):
                    if f.has_file_field:
                        log(f"Rilevato form upload firmware su {final_url} (campo: '{f.file_field_name}').")
                        return final_url, f
        except Exception:
            continue
    return None


def upload_firmware_http(
    target: WebUpgradeTarget,
    firmware_file: Path,
    timeout: float = 180.0,
    on_log: Callable[[str], None] | None = None,
    fallback_credentials: list[tuple[str, str]] | None = None,
) -> tuple[int, str]:
    """Esegue l'aggiornamento firmware via LAN (WebGUI) con gestione sessione, login form e auto-discovery.

    Flusso:
    1. Se `target.upload_path` è impostato manualmente (non vuoto), prova prima la sessione/login
       sulla WebGUI (se risponde con un login form) e poi invia il POST multipart all'endpoint indicato.
    2. Se `target.upload_path` è vuoto (consigliato per ADB!), esegue automaticamente:
       - connessione alla WebGUI con CookieJar + Basic/Digest Auth
       - login automatico via form HTML (provando eventuali credenziali fallback dal File Password)
       - ricerca del form `<input type="file">` sui percorsi ADB epiCentro / CFE
       - estrazione automatica di `action`, nome campo file e token nascosti (CSRF/nonce)
       - invio POST multipart/form-data del firmware con header `Referer`!
    """
    if not firmware_file.exists() or not firmware_file.is_file():
        raise WebUpgradeError(f"File firmware non trovato: {firmware_file}")

    def _log(msg: str) -> None:
        if on_log:
            on_log(msg)

    opener, _cj = _build_session_opener(target)

    # Prepara elenco credenziali da provare se la WebGUI mostra un form di login
    cred_list: list[tuple[str, str]] = []
    if target.username.strip() or target.password:
        cred_list.append((target.username.strip() or "admin", target.password))
    for u, p in (fallback_credentials or []):
        if (u, p) not in cred_list:
            cred_list.append((u, p))
    if not cred_list:
        cred_list.append(("admin", "admin"))

    # Fase 1: Se endpoint manuale specificato direttamente senza auto-discovery
    manual_upload = bool(target.upload_path.strip())

    # Prova ad aprire la pagina Web per stabilire cookie ed eventuale login form
    # (se HTTP fallisce per connessione rifiutata su porta 80, prova automaticamente HTTPS su porta 443)
    current_url = target.build_page_url()
    current_html = ""
    try:
        _log(f"[1/4] Connessione alla WebGUI {current_url} ...")
        req_get = urllib.request.Request(
            current_url,
            headers=_auth_headers(target.username, target.password),
            method="GET",
        )
        with opener.open(req_get, timeout=min(10.0, timeout)) as resp:
            current_url = resp.geturl()
            current_html = resp.read(65536).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if not manual_upload and exc.code == 404:
            # Riprova sulla root '/'
            try:
                root_url = target.build_url("/")
                req_root = urllib.request.Request(
                    root_url,
                    headers=_auth_headers(target.username, target.password),
                    method="GET",
                )
                with opener.open(req_root, timeout=min(10.0, timeout)) as resp:
                    current_url = resp.geturl()
                    current_html = resp.read(65536).decode("utf-8", errors="replace")
            except Exception:
                pass
        elif not manual_upload and exc.code not in (401, 403):
            raise WebUpgradeError(f"Impossibile accedere alla WebGUI ({current_url}): HTTP {exc.code} {exc.reason}") from exc
    except Exception as exc:
        if not manual_upload and target.scheme.lower() == "http" and target.port == 80:
            # Fallback automatico su HTTPS (es. ADB VM B8802 con sola WebGUI HTTPS)
            try:
                https_target = WebUpgradeTarget(
                    host=target.host,
                    scheme="https",
                    port=443,
                    page_path=target.page_path,
                    upload_path=target.upload_path,
                    file_field=target.file_field,
                    username=target.username,
                    password=target.password,
                    verify_ssl=False,
                )
                https_url = https_target.build_page_url()
                _log(f"HTTP non disponibile, provo automaticamente HTTPS su {https_url} ...")
                opener, _cj = _build_session_opener(https_target)
                req_https = urllib.request.Request(
                    https_url,
                    headers=_auth_headers(https_target.username, https_target.password),
                    method="GET",
                )
                with opener.open(req_https, timeout=min(10.0, timeout)) as resp:
                    target = https_target
                    current_url = resp.geturl()
                    current_html = resp.read(65536).decode("utf-8", errors="replace")
            except Exception as exc2:
                raise WebUpgradeError(
                    f"WebGUI non raggiungibile né via HTTP ({target._base_url()}) né via HTTPS: {exc2}"
                ) from exc2
        elif not manual_upload:
            raise WebUpgradeError(f"WebGUI non raggiungibile su {target._base_url()}: {exc}") from exc

    # Fase 2: Se la pagina contiene un form di login, autentica automaticamente
    if current_html:
        forms = parse_html_forms(current_html)
        login_forms = [f for f in forms if f.has_password_field and not f.has_file_field]
        if login_forms:
            _log("[2/4] Rilevata pagina di login WebGUI, avvio autenticazione automatica...")
            logged_in = False
            for idx, (u, p) in enumerate(cred_list, start=1):
                try:
                    post_url, post_html = _try_form_login(
                        opener, current_url, login_forms[0], u, p, min(15.0, timeout), _log
                    )
                    post_forms = parse_html_forms(post_html)
                    still_login = any(f.has_password_field and not f.has_file_field for f in post_forms)
                    if not still_login:
                        current_url, current_html = post_url, post_html
                        logged_in = True
                        _log(f"Login WebGUI riuscito con utente '{u}'!")
                        break
                    _log(f"Tentativo login {idx}/{len(cred_list)} rifiutato dalla WebGUI.")
                except Exception as exc:
                    _log(f"Tentativo login {idx}/{len(cred_list)} fallito: {exc}")
            if not logged_in and not manual_upload:
                raise WebUpgradeError(
                    "Login alla WebGUI del modem ADB non riuscito con le credenziali fornite. "
                    "Verifica Username/Password Web oppure usa 'Apri Pagina Aggiornamento nel Browser'."
                )

    # Fase 3: Determina endpoint upload, nome campo file e campi nascosti (CSRF/token)
    upload_url: str
    file_field = target.file_field.strip() or "firmware"
    extra_fields: dict[str, str] = {}
    referer = current_url

    if manual_upload:
        upload_url = target.build_upload_url()
        _log(f"[3/4] Uso endpoint manuale: {upload_url} (campo: '{file_field}')")
    else:
        _log("[3/4] Ricerca automatica form di aggiornamento firmware sulla WebGUI...")
        found = _find_upload_form(opener, target, current_url, current_html, min(10.0, timeout), _log)
        if found is None:
            raise WebUpgradeError(
                "Nessun form HTML di upload firmware trovato automaticamente sulla WebGUI dell'ADB.\n"
                "Possibili cause:\n"
                "1) Il firmware dell'operatore su questo modello ADB usa una pagina JavaScript/AJAX dedicata.\n"
                "2) L'account usato non ha i permessi per la pagina di upgrade.\n\n"
                "Usa il pulsante 'Apri Pagina Aggiornamento nel Browser' (il percorso del file firmware viene copiato "
                "automaticamente negli appunti), oppure inserisci l'endpoint esatto nelle Opzioni Avanzate."
            )
        form_page_url, upload_form = found
        referer = form_page_url
        upload_url = urllib.parse.urljoin(form_page_url, upload_form.action or "")
        file_field = upload_form.file_field_name or file_field
        for inp in upload_form.inputs:
            itype = inp.get("type", "").lower()
            name = inp.get("name", "")
            if name and itype in ("hidden", "submit") and inp.get("value", "") != "":
                extra_fields[name] = inp.get("value", "")

    # Fase 4: Invio file firmware multipart/form-data
    size_mb = firmware_file.stat().st_size / (1024 * 1024)
    _log(f"[4/4] Invio firmware '{firmware_file.name}' ({size_mb:.2f} MB) verso {upload_url} ...")
    body, content_type = build_multipart_body(
        file_path=firmware_file,
        file_field=file_field,
        extra_fields=extra_fields,
    )
    headers = _auth_headers(target.username, target.password, referer=referer)
    headers["Content-Type"] = content_type
    headers["Content-Length"] = str(len(body))

    req_post = urllib.request.Request(upload_url, data=body, headers=headers, method="POST")
    try:
        with opener.open(req_post, timeout=timeout) as resp:
            snippet = resp.read(2048).decode("utf-8", errors="replace").strip()
            return int(resp.status), snippet
    except urllib.error.HTTPError as exc:
        body_err = exc.read(1024).decode("utf-8", errors="replace").strip()
        raise WebUpgradeError(f"Errore HTTP {exc.code} su {upload_url}: {exc.reason}. {body_err}") from exc
    except Exception as exc:
        raise WebUpgradeError(f"Upload firmware fallito verso {upload_url}: {exc}") from exc
