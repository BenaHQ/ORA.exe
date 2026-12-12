"""Connettori pronti per i servizi d'ufficio (posta, calendario, archivi), come in Cowork e ChatGPT Work.

Ogni connettore è un server MCP noto: l'utente compila pochi campi e Lumen scrive la configurazione in
mcp.json con lo stesso formato di Claude Desktop. Le credenziali restano sul PC, in mcp.json.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

CATALOG: list[dict] = [
    {
        "id": "microsoft365", "server": "microsoft-365", "name": "Microsoft 365",
        "summary": "Posta e calendario di Outlook, OneDrive, file Excel e Word online, contatti e attività.",
        "services": ["Outlook", "Calendario", "OneDrive", "To Do"],
        "requires": "node", "login": True,
        "setup": "Dopo averlo aggiunto premi «Accedi»: si apre una finestra con un codice da inserire nella pagina di "
                 "Microsoft. L'accesso resta salvato sul PC.",
        "fields": [
            {"key": "read_only", "label": "Solo lettura", "type": "bool", "default": True,
             "hint": "Il modello legge posta, calendario e file ma non può inviare, creare o cancellare nulla."},
            {"key": "org_mode", "label": "Account di lavoro o scuola", "type": "bool", "default": False,
             "hint": "Abilita anche Teams, SharePoint e le funzioni aziendali (serve un account Microsoft 365 aziendale)."},
        ],
        "docs": "https://github.com/softeria/ms-365-mcp-server",
    },
    {
        "id": "google", "server": "google-workspace", "name": "Google Workspace",
        "summary": "Gmail, Google Calendar, Drive, Documenti e Fogli.",
        "services": ["Gmail", "Calendar", "Drive", "Docs", "Sheets"],
        "requires": "uv", "login": False,
        "setup": "Serve un client OAuth di Google di tipo «App desktop» (console.cloud.google.com → API e servizi → "
                 "Credenziali) con le API di Gmail, Calendar e Drive abilitate. Al primo utilizzo il modello ti mostra "
                 "il collegamento per autorizzare l'accesso.",
        "fields": [
            {"key": "client_id", "label": "ID client OAuth", "type": "text", "required": True},
            {"key": "client_secret", "label": "Client secret OAuth", "type": "secret", "required": True},
            {"key": "email", "label": "Il tuo indirizzo Google", "type": "email", "required": False},
            {"key": "read_only", "label": "Solo lettura", "type": "bool", "default": True,
             "hint": "Il modello legge posta, eventi e file ma non può inviare o modificare nulla."},
        ],
        "docs": "https://workspacemcp.com",
    },
    {
        "id": "notion", "server": "notion", "name": "Notion",
        "summary": "Pagine, database e note dello spazio di lavoro Notion.",
        "services": ["Pagine", "Database"],
        "requires": "node", "login": False,
        "setup": "Crea un'integrazione interna su notion.so/profile/integrations, copia il token e condividi con "
                 "l'integrazione le pagine che il modello può vedere.",
        "fields": [{"key": "token", "label": "Token dell'integrazione", "type": "secret", "required": True,
                    "placeholder": "ntn_…"}],
        "docs": "https://github.com/makenotion/notion-mcp-server",
    },
    {
        "id": "github", "server": "github", "name": "GitHub",
        "summary": "Repository, issue e pull request.",
        "services": ["Repository", "Issue", "Pull request"],
        "requires": None, "login": False,
        "setup": "Crea un token personale su github.com/settings/tokens con i permessi che vuoi concedere.",
        "fields": [{"key": "token", "label": "Token personale", "type": "secret", "required": True,
                    "placeholder": "github_pat_…"}],
        "docs": "https://github.com/github/github-mcp-server",
    },
    {
        "id": "folders", "server": "cartelle-pc", "name": "Cartelle del PC",
        "summary": "Accesso in lettura e scrittura a cartelle scelte da te, oltre alla cartella di lavoro della chat.",
        "services": ["File", "Cartelle"],
        "requires": "node", "login": False,
        "setup": "Indica una o più cartelle, una per riga. Il modello non vede nulla al di fuori di queste.",
        "fields": [{"key": "folders", "label": "Cartelle", "type": "folders", "required": True,
                    "placeholder": "C:\\Users\\nome\\Documents\\Ufficio"}],
        "docs": "https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
    },
]
BY_ID = {c["id"]: c for c in CATALOG}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class ConnectorError(ValueError):
    pass


def _runtime(kind: str | None) -> bool:
    if kind == "node":
        return bool(shutil.which("npx"))
    if kind == "uv":
        return bool(shutil.which("uvx"))
    return True


def _clean(value, limit: int = 400) -> str:
    text = str(value or "").strip()
    if any(ord(ch) < 32 for ch in text):
        raise ConnectorError("I campi non possono contenere a capo o caratteri di controllo.")
    return text[:limit]


def build_spec(connector_id: str, values: dict) -> tuple[str, dict]:
    """Configurazione MCP (stesso formato di Claude Desktop) per il connettore scelto."""
    connector = BY_ID.get(connector_id)
    if connector is None:
        raise ConnectorError("Connettore sconosciuto.")
    values = values if isinstance(values, dict) else {}
    for field in connector["fields"]:
        if field.get("required") and field["type"] != "bool" and not str(values.get(field["key"]) or "").strip():
            raise ConnectorError(f"Compila il campo «{field['label']}».")

    def flag(key: str) -> bool:
        default = next((f.get("default", False) for f in connector["fields"] if f["key"] == key), False)
        value = values.get(key, default)
        return value if isinstance(value, bool) else default

    if connector_id == "microsoft365":
        args = ["-y", "@softeria/ms-365-mcp-server"]
        if flag("org_mode"):
            args.append("--org-mode")
        if flag("read_only"):
            args.append("--read-only")
        return connector["server"], {"command": "npx", "args": args}
    if connector_id == "google":
        email = _clean(values.get("email"), 200)
        if email and not EMAIL.fullmatch(email):
            raise ConnectorError("Indirizzo Google non valido.")
        args = ["workspace-mcp", "--tool-tier", "core", "--tools", "gmail", "calendar", "drive", "docs", "sheets"]
        if flag("read_only"):
            args.append("--read-only")
        env = {"GOOGLE_OAUTH_CLIENT_ID": _clean(values.get("client_id")),
               "GOOGLE_OAUTH_CLIENT_SECRET": _clean(values.get("client_secret"))}
        if email:
            env["USER_GOOGLE_EMAIL"] = email
        return connector["server"], {"command": "uvx", "args": args, "env": env}
    if connector_id == "notion":
        return connector["server"], {"command": "npx", "args": ["-y", "@notionhq/notion-mcp-server"],
                                     "env": {"NOTION_TOKEN": _clean(values.get("token"))}}
    if connector_id == "github":
        return connector["server"], {"url": "https://api.githubcopilot.com/mcp/",
                                     "headers": {"Authorization": f"Bearer {_clean(values.get('token'))}"}}
    if connector_id == "folders":
        raw = values.get("folders")
        items = raw if isinstance(raw, list) else str(raw or "").splitlines()
        folders = []
        for item in items:
            text = str(item or "").strip().strip('"')
            if not text:
                continue
            path = Path(text).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise ConnectorError(f"La cartella {text} non esiste o non è un percorso completo.")
            if path.resolve() == Path(path.resolve().anchor):
                raise ConnectorError("Per sicurezza scegli cartelle specifiche, non un intero disco.")
            folders.append(str(path.resolve()))
        if not folders:
            raise ConnectorError("Indica almeno una cartella.")
        return connector["server"], {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", *folders]}
    raise ConnectorError("Connettore sconosciuto.")


def _installed(connector: dict, spec: dict | None) -> bool:
    if not isinstance(spec, dict):
        return False
    text = " ".join([str(spec.get("command") or ""), *map(str, spec.get("args") or []), str(spec.get("url") or "")])
    marker = {"microsoft365": "ms-365-mcp-server", "google": "workspace-mcp", "notion": "notion-mcp-server",
              "github": "api.githubcopilot.com", "folders": "server-filesystem"}[connector["id"]]
    return marker in text


def listing(config: dict, statuses: dict[str, dict]) -> list[dict]:
    """Catalogo con lo stato di ogni connettore (aggiunto, attivo, errori, strumenti disponibili)."""
    servers = config.get("mcpServers") or {}
    out = []
    for connector in CATALOG:
        name = next((n for n, spec in servers.items() if _installed(connector, spec)), None)
        status = statuses.get(name or "", {})
        spec = servers.get(name) if name else None
        out.append({
            **{k: connector[k] for k in ("id", "name", "summary", "services", "setup", "login", "docs")},
            "fields": connector["fields"],
            "runtime_ok": _runtime(connector["requires"]),
            "requires": connector["requires"],
            "server": name,
            "installed": name is not None,
            "disabled": bool(spec.get("disabled")) if isinstance(spec, dict) else False,
            "status": status.get("status") or ("disabled" if isinstance(spec, dict) and spec.get("disabled") else None),
            "error": status.get("error"),
            "tools": len(status.get("tools") or []),
            "host": urlsplit(spec["url"]).hostname if isinstance(spec, dict) and spec.get("url") else None,
        })
    return out


LOGIN_SCRIPT = ("Write-Host 'Accesso a Microsoft 365 per Lumen Studio' -ForegroundColor Cyan; "
                "$flags = @($env:LUMEN_MS365_FLAGS -split ' ' | Where-Object { $_ }); "
                "npx -y @softeria/ms-365-mcp-server --login @flags; "
                "Write-Host ''; Read-Host 'Fatto. Premi Invio per chiudere'")


def start_login(connector_id: str, spec: dict | None) -> None:
    """Apre una finestra del terminale con l'accesso interattivo (codice dispositivo di Microsoft)."""
    if connector_id != "microsoft365":
        raise ConnectorError("Questo connettore non richiede un accesso separato.")
    if not shutil.which("npx"):
        raise ConnectorError("Serve Node.js (npx) installato sul PC.")
    flags = [a for a in (spec or {}).get("args", []) if a in ("--org-mode",)]
    env = {**os.environ, "LUMEN_MS365_FLAGS": " ".join(flags)}
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", LOGIN_SCRIPT], env=env,
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
