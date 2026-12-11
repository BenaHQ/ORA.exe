"""Permessi del browser integrato: siti, azioni sensibili, clic senza etichetta, script, cronologia.

Le regole seguono "Browser use" di Unsloth Studio: default + eccezioni per sito, conferma prima di
accessi/invii/acquisti/eliminazioni, script sempre mostrati e confermati, cronologia regolabile.
"""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

from . import web_tools
from .config import load_settings

SITE_VALUES = ("allow", "ask", "block")
CHOICES = {
    "actions": ("ask", "allow"),
    "downloads": ("allow", "ask", "block"),
    "unlabelled_clicks": ("allow", "ask", "block"),
    "history": ("ask", "allow", "never"),
    "scripts": ("ask", "never"),
    "engine": ("native", "legacy"),   # native: vista WebView2 della shell desktop; legacy: Playwright
}

# Testo di pulsanti e link che indica un'azione con conseguenze (accesso, invio, acquisto, eliminazione).
ACTION_WORDS = re.compile(
    r"\b(accedi|accesso|login|log in|sign in|signin|entra|registrati|sign up|iscriviti|invia|send|submit|"
    r"pubblica|post|publish|conferma|confirm|acquista|compra|buy|purchase|order|ordina|checkout|paga|pay|"
    r"pagamento|payment|abbonati|subscribe|elimina|cancella|delete|remove|rimuovi|disdici|unsubscribe|"
    r"trasferisci|transfer|prenota|book now|place order)\b", re.I)


def _origin(url: str) -> str | None:
    try:
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return None
        port = p.port or (443 if p.scheme == "https" else 80)
        return f"{p.scheme}://{p.hostname.lower()}:{port}"
    except ValueError:
        return None


# Solo per le prove: un'unica origine locale (schema, host e porta) che i motori del browser possono aprire.
# Si legge all'avvio del processo e non si può impostare dall'interfaccia o dalle impostazioni.
TEST_ORIGIN = _origin(os.environ.get("LUMEN_BROWSER_TEST_ORIGIN", "").strip()) if os.environ.get("LUMEN_BROWSER_TEST_ORIGIN") else None


def is_test_origin(url: str) -> bool:
    return TEST_ORIGIN is not None and _origin(url) == TEST_ORIGIN


def settings() -> dict:
    return load_settings().get("browser", {})


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def normalize_domain(value: str) -> str:
    value = value.strip().lower()
    if "://" in value:
        value = host_of(value)
    value = value.split("/")[0].split(":")[0].lstrip("*.").rstrip(".")
    if value.startswith("www."):
        value = value[4:]
    if not value or not re.fullmatch(r"[a-z0-9.-]+", value) or "." not in value:
        raise ValueError("Indica un dominio come esempio.it")
    return value


def site_rule(url: str, cfg: dict | None = None) -> str:
    """allow | ask | block per l'URL: vince l'eccezione del dominio più specifico."""
    cfg = cfg if cfg is not None else settings()
    sites = cfg.get("sites") or {}
    host = host_of(url)
    best, best_len = sites.get("default", "allow"), -1
    for domain, value in (sites.get("exceptions") or {}).items():
        d = domain.lower()
        if (host == d or host.endswith("." + d)) and len(d) > best_len and value in SITE_VALUES:
            best, best_len = value, len(d)
    return best if best in SITE_VALUES else "allow"


def navigable(url: str) -> str | None:
    """Motivo del rifiuto, o None se l'indirizzo è un sito pubblico HTTP/HTTPS."""
    scheme = urlsplit(url).scheme.lower() if url else ""
    if scheme not in ("http", "https"):
        return "Il browser apre solo siti pubblici http/https (niente file://, about: o altri schemi)."
    try:
        web_tools.http_url(url)
    except Exception:  # noqa: BLE001 - indirizzo malformato o con credenziali
        return "Indirizzo non valido: usa un sito pubblico http/https senza credenziali."
    if is_test_origin(url):
        return None
    if web_tools.private_target(url):
        return "Il browser non apre localhost né indirizzi della rete privata."
    return None


SCHEMES = re.compile(r"^(about|javascript|file|data|blob|chrome|edge|view-source|vbscript|ftp|ws|wss):", re.I)


def with_scheme(url: str) -> str:
    """Aggiunge https:// a un indirizzo scritto senza schema, ma non a about:, file:, javascript: e simili."""
    url = url.strip()
    if url and "://" not in url and not SCHEMES.match(url):
        url = "https://" + url
    return url


def is_action(element: dict | None) -> bool:
    if not element:
        return False
    if element.get("submit"):
        return True
    return bool(ACTION_WORDS.search(element.get("label") or ""))


class TargetGone(RuntimeError):
    """Il bersaglio fissato alla richiesta non vale più (scheda, pagina o elemento cambiati, Stop, input
    dell'utente): l'azione decade senza inviare input."""


# Strumenti che non agiscono sulla pagina corrente (nessun bersaglio da fissare) e strumenti legati a un elemento.
UNBOUND_TOOLS = frozenset({"browser_open", "browser_snapshot", "browser_screenshot", "browser_wait", "browser_history"})
ELEMENT_TOOLS = frozenset({"browser_click", "browser_type", "browser_select"})


def evaluate(name: str, args: dict, element: dict | None = None, mode: str | None = None,
             cfg: dict | None = None) -> tuple[str, str]:
    """Verdetto del browser per una chiamata del modello: allow | ask | deny, con motivo."""
    cfg = cfg if cfg is not None else settings()
    full = mode == "full"

    def soft(reason: str) -> tuple[str, str]:
        return ("allow", reason) if full else ("ask", reason)

    if name == "browser_open":
        url = with_scheme(str(args.get("url", "")))
        if (why := navigable(url)):
            return "deny", why
        rule = site_rule(url, cfg)
        if rule == "block":
            return "deny", f"{host_of(url)} è bloccato nelle impostazioni del browser."
        if rule == "ask":
            return soft(f"Aprire {host_of(url)}?")
        return "allow", ""
    if name == "browser_click":
        href = (element or {}).get("href") or ""
        if href.startswith(("http://", "https://")):
            if (why := navigable(href)):
                return "deny", why
            rule = site_rule(href, cfg)
            if rule == "block":
                return "deny", f"{host_of(href)} è bloccato nelle impostazioni del browser."
            if rule == "ask":
                return soft(f"Aprire {host_of(href)}?")
        if is_action(element) and cfg.get("actions", "ask") == "ask":
            return soft(f"Azione sensibile: «{(element or {}).get('label') or 'invio'}».")
        return "allow", ""
    if name == "browser_type":
        if element and element.get("sensitive"):
            return "deny", "Password, dati di pagamento e caricamenti di file li inserisci tu dal pannello."
        if args.get("submit") and cfg.get("actions", "ask") == "ask":
            return soft("Invio del modulo.")
        return "allow", ""
    if name == "browser_press_key":
        if str(args.get("key", "")).lower() in ("enter", "return") and cfg.get("actions", "ask") == "ask":
            return soft("Invio con il tasto Invio.")
        return "allow", ""
    if name == "browser_click_xy":
        rule = cfg.get("unlabelled_clicks", "ask")
        if rule == "block":
            return "deny", "I clic su aree senza etichetta sono bloccati nelle impostazioni del browser."
        return soft("Clic su un'area senza etichetta.") if rule == "ask" else ("allow", "")
    if name == "browser_run_script":
        if cfg.get("scripts", "ask") == "never":
            return "deny", "Gli script sono disattivati nelle impostazioni del browser."
        return "ask", "Gli script vanno sempre approvati."
    if name == "browser_history":
        rule = cfg.get("history", "ask")
        if rule == "never":
            return "deny", "La lettura della cronologia è disattivata."
        return soft("Leggere la cronologia del browser?") if rule == "ask" else ("allow", "")
    return "allow", ""


def combine(base: str, verdict: str) -> str:
    """Unisce la decisione generale dello strumento con quella del browser: vince la più restrittiva."""
    if base == "deny" or verdict == "deny":
        return "deny"
    if verdict == "ask":
        return "ask"
    return base


def hidden_tools(cfg: dict | None = None) -> set[str]:
    cfg = cfg if cfg is not None else settings()
    out = set()
    if cfg.get("scripts") == "never":
        out.add("browser_run_script")
    if cfg.get("history") == "never":
        out.add("browser_history")
    if cfg.get("unlabelled_clicks") == "block":
        out.add("browser_click_xy")
    return out


def clean_home_page(value) -> str:
    """Pagina iniziale delle nuove schede: un indirizzo http/https, oppure vuota per una scheda bianca."""
    url = str(value or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("La pagina iniziale deve essere un indirizzo http o https.")
    return url


def clean_patch(patch: dict) -> dict:
    """Valida un aggiornamento delle impostazioni del browser."""
    out: dict = {}
    for key, values in CHOICES.items():
        if key in patch:
            if patch[key] not in values:
                raise ValueError(f"Valore non valido per {key}.")
            out[key] = patch[key]
    if "open_files" in patch:
        out["open_files"] = bool(patch["open_files"])
    if "save_searches" in patch:
        out["save_searches"] = bool(patch["save_searches"])
    if "home_page" in patch:
        out["home_page"] = clean_home_page(patch["home_page"])
    if "sites" in patch:
        sites = patch["sites"] or {}
        default = sites.get("default", "allow")
        if default not in SITE_VALUES:
            raise ValueError("Valore non valido per i siti.")
        exceptions = {}
        for domain, value in (sites.get("exceptions") or {}).items():
            if value not in SITE_VALUES:
                raise ValueError(f"Valore non valido per {domain}.")
            exceptions[normalize_domain(domain)] = value
        out["sites"] = {"default": default, "exceptions": exceptions}
    return out
