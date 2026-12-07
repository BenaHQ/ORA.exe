"""Plugin nel formato di Claude Code e Cowork: un pacchetto con skill, comandi / e server MCP.

Struttura riconosciuta:
    .claude-plugin/plugin.json   nome, versione, descrizione, autore
    skills/<nome>/SKILL.md       skill
    commands/<nome>.md           comandi /, installati come skill
    .mcp.json                    server MCP ({"mcpServers": {...}}), aggiunti disattivati

Il plugin viene copiato in data/plugins/<nome>; le sue parti diventano skill e server MCP
normali di Lumen e il file lumen-install.json ricorda quali sono, per disattivarle o rimuoverle insieme.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import yaml

from . import mcp_client, skills
from .config import DATA_DIR, HOME, load_settings, save_settings

PLUGINS_DIR = DATA_DIR / "plugins"
RECORD = "lumen-install.json"
NAME = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*")
MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 2000
_lock = threading.Lock()


class PluginError(ValueError):
    pass


# ---------------------------------------------------------------- lettura di un plugin
def _manifest(root: Path) -> dict:
    for candidate in (root / ".claude-plugin" / "plugin.json", root / "plugin.json"):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text("utf-8-sig"))
            except (OSError, ValueError) as e:
                raise PluginError(f"plugin.json non valido: {e}") from e
            if not isinstance(data, dict):
                raise PluginError("plugin.json deve contenere un oggetto.")
            return data
    raise PluginError("Manca .claude-plugin/plugin.json: la cartella non sembra un plugin.")


def _text(value, limit: int = 600) -> str:
    return str(value)[:limit] if isinstance(value, (str, int, float)) else ""


def _front(path: Path) -> tuple[dict, str]:
    raw = path.read_text("utf-8-sig", errors="replace")
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end != -1:
            try:
                meta = yaml.safe_load(raw[3:end]) or {}
            except yaml.YAMLError:
                meta = {}
            return meta if isinstance(meta, dict) else {}, raw[end + 4:].lstrip()
    return {}, raw


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return not path.is_symlink()
    except ValueError:
        return False


def inspect(root: Path) -> dict:
    """Descrive il plugin in una cartella senza installarlo."""
    meta = _manifest(root)
    name = _text(meta.get("name"), 80).strip().lower()
    if not NAME.fullmatch(name or ""):
        raise PluginError("Il nome del plugin deve usare lettere minuscole, cifre e trattini.")
    author = meta.get("author")
    found_skills = []
    for manifest in sorted((root / "skills").glob("*/SKILL.md")):
        if _inside(root, manifest) and skills.PACKAGE_SLUG.fullmatch(manifest.parent.name):
            info, _ = _front(manifest)
            found_skills.append({"name": manifest.parent.name, "description": _text(info.get("description"))})
    commands = []
    for file in sorted((root / "commands").glob("*.md")):
        if _inside(root, file) and skills.PACKAGE_SLUG.fullmatch(file.stem):
            info, _ = _front(file)
            commands.append({"name": file.stem, "description": _text(info.get("description")),
                             "argument_hint": _text(info.get("argument-hint"), 120)})
    servers = {}
    mcp_file = root / ".mcp.json"
    if mcp_file.is_file() and _inside(root, mcp_file):
        try:
            data = json.loads(mcp_file.read_text("utf-8-sig"))
        except (OSError, ValueError) as e:
            raise PluginError(f".mcp.json non valido: {e}") from e
        block = data.get("mcpServers", data) if isinstance(data, dict) else None
        if not isinstance(block, dict):
            raise PluginError(".mcp.json deve contenere un oggetto 'mcpServers'.")
        servers = {str(k): v for k, v in block.items() if isinstance(v, dict)}
    if not (found_skills or commands or servers):
        raise PluginError("Il plugin non contiene skill, comandi o server MCP utilizzabili.")
    return {
        "name": name, "version": _text(meta.get("version"), 40), "description": _text(meta.get("description"), 1200),
        "author": _text(author.get("name") if isinstance(author, dict) else author, 120),
        "skills": found_skills, "commands": commands,
        "mcp": [{"name": k, "command": _summary(v)} for k, v in servers.items()],
        "_servers": servers,
    }


def _summary(spec: dict) -> str:
    if spec.get("url"):
        return str(spec["url"])[:200]
    return " ".join([str(spec.get("command", ""))] + [str(a) for a in spec.get("args", []) if isinstance(a, str)])[:200]


def public(info: dict) -> dict:
    return {k: v for k, v in info.items() if not k.startswith("_")}


# ---------------------------------------------------------------- origini
def _claude_roots() -> list[Path]:
    base = HOME / ".claude" / "plugins"
    found = []
    for pattern in ("synced/*/*", "marketplaces/*/plugins/*", "marketplaces/*/external_plugins/*", "cache/*/*/*", "cache/*/*"):
        for folder in base.glob(pattern):
            if (folder / ".claude-plugin" / "plugin.json").is_file() and folder.resolve() not in found:
                found.append(folder.resolve())
    return found


def discoverable() -> list[dict]:
    """Plugin di Claude (Cowork e Claude Code) presenti sul PC e importabili."""
    installed = {p["name"] for p in list_installed()}
    out, seen = [], set()
    for folder in _claude_roots():
        try:
            info = inspect(folder)
        except (PluginError, OSError):
            continue
        if info["name"] in seen:
            continue
        seen.add(info["name"])
        out.append({**public(info), "path": str(folder), "installed": info["name"] in installed})
    return out



# ---------------------------------------------------------------- installazione
def _unique_slug(base: str, plugin: str, taken: set[str]) -> str:
    for slug in (base, f"{plugin}-{base}"):
        if skills.PACKAGE_SLUG.fullmatch(slug) and slug not in taken and not (skills.SKILLS_DIR / slug).exists():
            return slug
    n = 2
    while (skills.SKILLS_DIR / f"{plugin}-{base}-{n}").exists() or f"{plugin}-{base}-{n}" in taken:
        n += 1
    return f"{plugin}-{base}-{n}"


def _command_skill(plugin: str, file: Path) -> str:
    meta, body = _front(file)
    description = _text(meta.get("description")) or f"Comando /{file.stem} del plugin {plugin}"
    hint = _text(meta.get("argument-hint"), 120)
    front = yaml.safe_dump({"name": file.stem, "description": description}, allow_unicode=True, sort_keys=False).strip()
    note = ("Questo è un comando di un plugin. Dove il testo dice $ARGUMENTS usa quello che l'utente ha scritto "
            "dopo il comando" + (f" (atteso: {hint})" if hint else "") + ".")
    return f"---\n{front}\n---\n\n> {note}\n\n{body.strip()}\n"


def _copy_skill(src: Path, slug: str) -> None:
    with tempfile.TemporaryDirectory(dir=skills.SKILLS_DIR) as tmp:
        target = Path(tmp) / slug
        shutil.copytree(src, target, ignore=lambda folder, names: [n for n in names if (Path(folder) / n).is_symlink()])
        skills._install(target, slug)


def _write_command(text: str, slug: str) -> None:
    with tempfile.TemporaryDirectory(dir=skills.SKILLS_DIR) as tmp:
        target = Path(tmp) / slug
        target.mkdir()
        (target / "SKILL.md").write_text(text, "utf-8")
        skills._install(target, slug)


def install_folder(source: Path, origin: str) -> tuple[dict, dict]:
    """Installa il plugin. Restituisce (record, server MCP da aggiungere disattivati)."""
    source = source.resolve()
    info = inspect(source)
    name = info["name"]
    with _lock:
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        skills.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        dest = PLUGINS_DIR / name
        if dest.exists():
            raise FileExistsError(f"Il plugin {name} è già installato.")
        with tempfile.TemporaryDirectory(dir=PLUGINS_DIR) as tmp:
            staged = Path(tmp) / name
            shutil.copytree(source, staged, ignore=lambda folder, names: [
                n for n in names if (Path(folder) / n).is_symlink() or n in (".in_use", ".git")])
            installed_skills, installed_commands, taken = [], [], set()
            try:
                for item in info["skills"]:
                    slug = _unique_slug(item["name"], name, taken)
                    taken.add(slug)
                    _copy_skill(staged / "skills" / item["name"], slug)
                    installed_skills.append(slug)
                for item in info["commands"]:
                    slug = _unique_slug(item["name"], name, taken)
                    taken.add(slug)
                    _write_command(_command_skill(name, staged / "commands" / f"{item['name']}.md"), slug)
                    installed_commands.append(slug)
                existing = set(mcp_client.load_config()["mcpServers"])
                servers = {}
                for server, spec in info["_servers"].items():
                    key = server if server not in existing else f"{name}-{server}"
                    while key in existing or key in servers:
                        key += "-2"
                    servers[key] = {**spec, "disabled": True}
                record = {**public(info), "origin": origin, "installed": int(time.time()),
                          "skill_slugs": installed_skills, "command_slugs": installed_commands,
                          "mcp_servers": sorted(servers), "enabled": True}
                (staged / RECORD).write_text(json.dumps(record, indent=2, ensure_ascii=False), "utf-8")
                staged.rename(dest)
            except BaseException:
                for slug in installed_skills + installed_commands:
                    skills.delete_skill(slug)
                raise
    return record, servers


def install_zip(stream: BinaryIO, filename: str) -> tuple[dict, dict]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "pkg"
        root.mkdir()
        try:
            archive = zipfile.ZipFile(stream)
        except zipfile.BadZipFile as e:
            raise PluginError("Il file non è un archivio ZIP valido.") from e
        with archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES or sum(e.file_size for e in entries) > MAX_ZIP_BYTES:
                raise PluginError("Il pacchetto è troppo grande.")
            for entry in entries:
                parts = PurePosixPath(entry.filename.replace("\\", "/")).parts
                if not parts or entry.filename.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
                    raise PluginError("Il pacchetto contiene percorsi non validi.")
                if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                    continue  # collegamenti simbolici esclusi
                target = root.joinpath(*parts)
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        candidates = [root] + [p for p in root.iterdir() if p.is_dir()]
        for candidate in candidates:
            if (candidate / ".claude-plugin" / "plugin.json").is_file() or (candidate / "plugin.json").is_file():
                return install_folder(candidate, f"zip:{Path(filename).name}")
        raise PluginError("Nel pacchetto non c'è .claude-plugin/plugin.json.")


def install_path(path: str) -> tuple[dict, dict]:
    source = Path(path).expanduser()
    if not source.is_dir():
        raise PluginError("Cartella del plugin non trovata.")
    origin = "claude" if any(source.resolve() == r for r in _claude_roots()) else f"cartella:{source}"
    return install_folder(source, origin)


# ---------------------------------------------------------------- gestione
def _record_path(name: str) -> Path:
    if not NAME.fullmatch(name or ""):
        raise PluginError("Nome del plugin non valido.")
    return PLUGINS_DIR / name / RECORD


def get(name: str) -> dict:
    path = _record_path(name)
    if not path.is_file():
        raise FileNotFoundError("Plugin non installato.")
    return json.loads(path.read_text("utf-8"))


def list_installed() -> list[dict]:
    out = []
    for path in sorted(PLUGINS_DIR.glob(f"*/{RECORD}")):
        try:
            record = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        slugs = record.get("skill_slugs", []) + record.get("command_slugs", [])
        record["missing"] = [s for s in slugs if not (skills.SKILLS_DIR / s / "SKILL.md").is_file()]
        out.append(record)
    return out


def _save(record: dict) -> None:
    _record_path(record["name"]).write_text(json.dumps(record, indent=2, ensure_ascii=False), "utf-8")


def set_enabled(name: str, enabled: bool) -> dict:
    """Attiva o disattiva le skill e i comandi del plugin. I server MCP si gestiscono uno per uno."""
    with _lock:
        record = get(name)
        slugs = set(record.get("skill_slugs", []) + record.get("command_slugs", []))
        disabled = set(load_settings().get("skills_disabled", []))
        disabled = disabled - slugs if enabled else disabled | slugs
        save_settings({"skills_disabled": sorted(disabled)})
        record["enabled"] = enabled
        _save(record)
    return record


def uninstall(name: str) -> list[str]:
    """Rimuove plugin e skill installate da lui. Restituisce i server MCP da togliere dalla configurazione."""
    with _lock:
        record = get(name)
        for slug in record.get("skill_slugs", []) + record.get("command_slugs", []):
            if skills.valid_slug(slug):
                skills.delete_skill(slug)
        disabled = set(load_settings().get("skills_disabled", [])) - set(record.get("skill_slugs", []) + record.get("command_slugs", []))
        save_settings({"skills_disabled": sorted(disabled)})
        shutil.rmtree(PLUGINS_DIR / name)
    return list(record.get("mcp_servers", []))
