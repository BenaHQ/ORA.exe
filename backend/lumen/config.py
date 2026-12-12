"""Percorsi, impostazioni persistenti e rilevamento dei binari degli engine."""
from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
WINDOWS_POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("LUMEN_DATA", ROOT / "data")).resolve()
# Interfaccia compilata: nel repo frontend/dist, nell'app installata la passa la shell desktop.
STATIC_DIR = Path(os.environ.get("LUMEN_STATIC", ROOT / "frontend" / "dist")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
for sub in ("models", "skills", "workspace", "uploads", "browser", "logs"):
    (DATA_DIR / sub).mkdir(exist_ok=True)

SETTINGS_PATH = DATA_DIR / "settings.json"
HOME = Path.home()


def hf_hub_cache() -> Path:
    """Cache dei modelli Hugging Face come la usano huggingface_hub e le altre app (HF_HUB_CACHE, HF_HOME)."""
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser()
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]).expanduser() / "hub"
    return HOME / ".cache" / "huggingface" / "hub"


DEFAULT_SETTINGS: dict[str, Any] = {
    "app_port": 8890,
    "model_dirs": [
        str(hf_hub_cache()),
        str(DATA_DIR / "models"),
    ],
    "engines": {
        "llamacpp": {"binary": "", "port": 8091},
        "strata": {"binary": "", "port": 8092},
        "extensa": {"binary": "", "models_dir": "", "port": 8093},
    },
    "permissions": {"mode": "ask", "tools": {}},
    "cli": {"codex_approvals_in_chat": False},
    # Browser integrato: permessi dell'agente (default + eccezioni per sito), come "Browser use" di Unsloth.
    "browser": {
        "sites": {"default": "allow", "exceptions": {}},  # allow | ask | block, chiave = dominio
        "actions": "ask",            # accessi, invio form, invia/compra/elimina: ask | allow
        "downloads": "ask",          # allow | ask | block
        "unlabelled_clicks": "ask",  # clic su aree senza controllo con nome: allow | ask | block
        "history": "ask",            # lettura cronologia da parte del modello: ask | allow | never
        "scripts": "ask",            # ask | never (mai consentiti senza conferma)
        "open_files": True,          # apri gli allegati nel pannello accanto alla chat
        "engine": "native",          # native: vista WebView2 della shell desktop; legacy: Playwright (ripiego)
        "save_searches": False,      # salvare i termini delle ricerche nella cronologia di Lumen
        "home_page": "https://duckduckgo.com/",  # pagina aperta dalle nuove schede ("" = scheda vuota)
    },
    "search": {"provider": "ddgs", "max_results": 6, "region": "it-it", "brave_key_env": "BRAVE_SEARCH_API_KEY"},
    "chat": {
        "system_prompt": "",
        "compaction_threshold": 0.75,
        "max_tool_rounds": 12,
        "auto_title": True,   # il titolo della chat lo scrive un modello
        "title_model": "",    # per chat cloud/API: id di un GGUF locale, "api:<endpoint>:<modello>" o "" (il più piccolo installato)
    },
    "theme": "dark",
    # Stile aziendale dei documenti Office creati dal modello (vuoto = stile predefinito di Lumen).
    "office": {"company": "", "accent": "", "font": "", "footer": "", "logo": "", "theme": ""},
}

_lock = threading.Lock()


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_settings() -> dict[str, Any]:
    try:
        saved = json.loads(SETTINGS_PATH.read_text("utf-8"))
        return _merge(DEFAULT_SETTINGS, saved)
    except (OSError, ValueError, AttributeError):
        return json.loads(json.dumps(DEFAULT_SETTINGS))


def load_settings() -> dict[str, Any]:
    with _lock:
        return _read_settings()


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        merged = _merge(_read_settings(), patch)
        staged = SETTINGS_PATH.with_suffix(".tmp")
        staged.write_text(json.dumps(merged, indent=2, ensure_ascii=False), "utf-8")
        staged.replace(SETTINGS_PATH)
    return merged


def replace_setting(key: str, value: Any) -> dict[str, Any]:
    """Sostituisce per intero una sezione (save_settings unisce e non può togliere chiavi annidate)."""
    with _lock:
        try:
            saved = json.loads(SETTINGS_PATH.read_text("utf-8"))
            if not isinstance(saved, dict):
                saved = {}
        except (OSError, ValueError):
            saved = {}
        saved[key] = value
        staged = SETTINGS_PATH.with_suffix(".tmp")
        staged.write_text(json.dumps(saved, indent=2, ensure_ascii=False), "utf-8")
        staged.replace(SETTINGS_PATH)
        return _merge(DEFAULT_SETTINGS, saved)


LLAMA_DIR = DATA_DIR / "engines" / "llamacpp"


def own_llama_servers() -> list[Path]:
    """Build di llama.cpp installate da Lumen (DATA_DIR/engines/llamacpp/b<build>/), la più recente per prima."""
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    found = []
    if LLAMA_DIR.is_dir():
        for d in LLAMA_DIR.iterdir():
            if d.is_dir() and d.name[:1] == "b" and d.name[1:].isdigit():
                found += [(int(d.name[1:]), p) for p in d.rglob(exe)]
    return [p for _, p in sorted(found, key=lambda t: t[0], reverse=True)]


def find_llama_server() -> str | None:
    """llama.cpp è gestito da Lumen: quello scelto nelle impostazioni, poi le build scaricate da Lumen.
    Non si usano installazioni di altre app (ad esempio Unsloth Studio): l'app funziona da sola su ogni PC."""
    configured = load_settings()["engines"]["llamacpp"].get("binary")
    candidates = [configured, *own_llama_servers(), shutil.which("llama-server")]
    for c in candidates:
        if c and Path(c).is_file():
            return str(Path(c))
    return None


def find_strata() -> str | None:
    configured = load_settings()["engines"]["strata"].get("binary")
    local = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData" / "Local"))
    candidates = [
        configured,
        shutil.which("strata"),
        str(local / "Strata" / "terminal" / "current" / "bin" / "strata.cmd"),
        str(HOME / "AppData" / "Local" / "Strata" / "terminal" / "current" / "bin" / "strata.cmd"),
        str(local / "Strata" / "install" / "strata.exe"),
        str(local / "Strata" / "terminal" / "strata.exe"),
        str(local / "Strata" / "bin" / "strata.exe"),
        str(HOME / ".strata" / "bin" / "strata"),
        str(HOME / ".local" / "bin" / "strata"),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(Path(c))
    return None


def find_audio_server() -> str | None:
    installed = HOME / ".unsloth" / "audio.cpp" / ("audiocpp_server.exe" if os.name == "nt" else "audiocpp_server")
    return str(installed) if installed.is_file() else shutil.which("audiocpp_server")


def find_image_cli() -> str | None:
    root = HOME / ".unsloth" / "stable-diffusion.cpp"
    name = "sd-cli.exe" if os.name == "nt" else "sd-cli"
    local = sorted(root.rglob(name), key=lambda path: path.stat().st_mtime, reverse=True)
    return str(local[0]) if local else shutil.which("sd-cli")
