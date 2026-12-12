"""Skill nel formato aperto SKILL.md (frontmatter name/description + istruzioni)."""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import threading
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO

import yaml

from . import db, folder_access, workspace
from .config import DATA_DIR, HOME, load_settings

SKILLS_DIR = DATA_DIR / "skills"
CODEX_SKILLS_DIR = Path(os.environ.get("CODEX_HOME") or HOME / ".codex") / "skills"
SLUG = re.compile(r"[^a-z0-9-]+")
PACKAGE_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PROJECT_SKILL_DIRS = (Path(".agents/skills"), Path(".claude/skills"))
RESERVED_NAME = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])")
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_SKILL_BYTES = 128 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_PACKAGE_ENTRIES = 1024
_change_lock = threading.Lock()


def valid_slug(slug: str) -> bool:
    return (isinstance(slug, str) and bool(slug) and not re.search(r'[\\/:*?"<>|\x00-\x1f]', slug)
            and not slug.endswith((".", " ")) and not RESERVED_NAME.fullmatch(slug.partition(".")[0].rstrip()))


def _folder(root: Path, slug: str) -> Path:
    if not valid_slug(slug):
        raise ValueError("Identificativo della skill non valido.")
    folder = root / slug
    if folder.is_symlink() or folder.is_junction():
        raise PermissionError("Cartella della skill collegata a un altro percorso.")
    return workspace.resolve_path(root, slug)


def _parse(md: str) -> tuple[dict, str]:
    if md.startswith("---"):
        end = md.find("\n---", 3)
        if end != -1:
            try:
                meta = yaml.safe_load(md[3:end]) or {}
            except Exception:
                meta = {}
            return meta if isinstance(meta, dict) else {}, md[end + 4:].lstrip()
    return {}, md


def project_slugs(project: dict | None) -> list[str] | None:
    value = (project or {}).get("skill_slugs")
    return value if isinstance(value, list) else db.jloads(value)


def _project_root(project: dict) -> Path:
    fallback = DATA_DIR / "workspace" / project.get("id", "")
    return Path(project.get("folder") or fallback).resolve()


def _project_target(project: dict, relative: Path) -> Path:
    policy = folder_access.for_project(project)
    if policy and not policy.allows(relative):
        raise PermissionError("Il file della skill è bloccato dai permessi cartella.")
    return folder_access.direct_target(_project_root(project), relative)


def _project_skill(slug: str, project: dict | None) -> dict | None:
    if not project or not project.get("local_skills") or not PACKAGE_SLUG.fullmatch(slug):
        return None
    for base in PROJECT_SKILL_DIRS:
        relative = base / slug / "SKILL.md"
        try:
            path = _project_target(project, relative)
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_MANIFEST_BYTES:
                continue
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, info):
                    continue
                data = stream.read(MAX_MANIFEST_BYTES + 1)
                latest = _project_target(project, relative).stat()
                if (not os.path.samestat(opened, latest) or opened.st_size != latest.st_size
                        or opened.st_mtime_ns != latest.st_mtime_ns or opened.st_ctime_ns != latest.st_ctime_ns):
                    continue
            if len(data) <= MAX_MANIFEST_BYTES:
                raw = data.decode("utf-8-sig")
                if raw.strip() and "\x00" not in raw:
                    return {**_manifest(slug, raw), "source": "project", "path": relative.as_posix()}
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def _project_slugs(project: dict | None) -> set[str]:
    if not project or not project.get("local_skills"):
        return set()
    root = _project_root(project)
    slugs = set()
    for base in PROJECT_SKILL_DIRS:
        try:
            folder = folder_access.direct_target(root, base)
            slugs.update(path.name for path in folder.iterdir() if PACKAGE_SLUG.fullmatch(path.name))
        except (OSError, RuntimeError, ValueError):
            continue
    return slugs


def list_skills(*, project: dict | None = None, enabled_only: bool = False, automatic_only: bool = False) -> list[dict]:
    disabled = set(load_settings().get("skills_disabled", []))
    allowed = project_slugs(project)
    out = []
    installed = {f.parent.name: f for f in SKILLS_DIR.glob("*/SKILL.md")}
    local = _project_slugs(project)
    for slug in sorted(installed.keys() | local):
        selected = allowed is None or slug in allowed
        if enabled_only and not selected:
            continue
        s = (_project_skill(slug, project) if slug in local else None) or get_skill(slug)
        if s is None:
            continue
        enabled = selected and (s["source"] == "project" or slug not in disabled)
        if (enabled_only and not enabled) or (automatic_only and not s["model_invocable"]):
            continue
        if s["source"] == "project":
            path, files = s["path"], []
        else:
            f = installed[slug]
            path = str(f)
            files = [p.name for p in f.parent.iterdir() if p != f and not p.is_symlink() and not p.is_junction()]
        out.append({
            "slug": slug, "name": s["name"], "description": s["description"],
            "enabled": enabled, "path": path, "size": len(s["body"]), "files": files, "source": s["source"],
            "model_invocable": s["model_invocable"], "user_invocable": s["user_invocable"],
        })
    return out


def get_skill(slug: str, root: Path | None = None) -> dict | None:
    try:
        f = workspace.resolve_path(_folder(root or SKILLS_DIR, slug), "SKILL.md")
        raw = f.read_text("utf-8-sig", errors="replace")
    except (OSError, RuntimeError, ValueError):
        return None
    return _manifest(slug, raw)


def _flag(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "yes", "on", "1"}:
        return True
    if text in {"false", "no", "off", "0"}:
        return False
    return default


def _manifest(slug: str, raw: str) -> dict:
    meta, body = _parse(raw)
    name = meta.get("name")
    description = meta.get("description")
    return {"slug": slug, "name": str(name or slug) if isinstance(name, (str, int, float, bool)) else slug,
            "description": str(description or "") if isinstance(description, (str, int, float, bool)) else "",
            "body": body, "raw": raw, "source": "catalog",
            "model_invocable": not _flag(meta.get("disable-model-invocation"), False),
            "user_invocable": _flag(meta.get("user-invocable"), True)}


def get_enabled(slug: str, project: dict | None) -> dict | None:
    allowed = project_slugs(project)
    if allowed is not None and slug not in allowed:
        return None
    if local := _project_skill(slug, project):
        return local
    if slug in load_settings().get("skills_disabled", []):
        return None
    return get_skill(slug)


def for_model(slug: str, project: dict | None, invoked: str | None) -> dict:
    skill = get_enabled(slug, project)
    if not skill or (not skill["model_invocable"] and slug != invoked):
        raise LookupError("Skill non disponibile in questa chat.")
    return skill


def resources(slug: str) -> list[str]:
    folder = _folder(SKILLS_DIR, slug)
    return [p.relative_to(folder).as_posix() for p in workspace.walk(folder) if p != folder / "SKILL.md"]


def render(s: dict, *, project: dict | None = None, resource_tool: bool = True, cli_files: bool = False) -> str:
    result = f"# Skill: {s['name']}\n\n{s['body']}"
    if resource_tool or cli_files:
        if s["source"] == "project" and project is not None:
            base = Path(s["path"]).parent
            folder = _project_target(project, base / "SKILL.md").parent
            policy = folder_access.for_project(project)
            names = []
            for path in workspace.walk(folder, accept=lambda name: name != "SKILL.md"
                                       and (policy is None or policy.allows(base / name))):
                name = path.relative_to(folder).as_posix()
                try:
                    project_resource(s, name, project)
                except (OSError, RuntimeError, ValueError):
                    continue
                names.append(name)
                if len(names) == 60:
                    break
        else:
            folder, names = _folder(SKILLS_DIR, s["slug"]), resources(s["slug"])
        if names:
            if cli_files:
                hint = f"Leggi le risorse con i tuoi strumenti dalla cartella `{folder}`."
            else:
                hint = f"Usa `read_skill_file` con `name={s['slug']}` e il percorso relativo."
            result += f"\n\nRisorse incluse. {hint}\n" + "\n".join(f"- {path}" for path in names[:60])
    return result


def project_resource(skill: dict, path: str, project: dict | None) -> Path:
    if skill["source"] != "project":
        return resource_path(skill["slug"], path)
    if not project:
        raise LookupError("Skill non disponibile in questa chat.")
    relative = Path(skill["path"]).parent / folder_access.relative_path(path)
    file = _project_target(project, relative)
    if not file.is_file():
        raise FileNotFoundError("Risorsa della skill non trovata.")
    return file


def resource_path(slug: str, path: str) -> Path:
    if Path(path).is_absolute():
        raise PermissionError("Usa un percorso relativo alla skill.")
    file = workspace.resolve_path(_folder(SKILLS_DIR, slug), path)
    if not file.is_file():
        raise FileNotFoundError("Risorsa della skill non trovata.")
    return file


def save_skill(name: str, description: str, body: str, slug: str | None = None) -> dict:
    new = not slug
    slug = slug or SLUG.sub("-", name.lower()).strip("-") or "skill"
    with _change_lock:
        d = _folder(SKILLS_DIR, slug)
        d.mkdir(parents=True, exist_ok=True)
        file = workspace.resolve_path(d, "SKILL.md")
        if new and file.exists():
            raise FileExistsError("Una skill con questo identificativo è già presente.")
        meta = _parse(file.read_text("utf-8-sig", errors="replace"))[0] if file.exists() else {}
        meta.update(name=name, description=description)
        fm = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
        with tempfile.TemporaryDirectory(dir=d) as tmp:
            staged = Path(tmp) / "SKILL.md"
            staged.write_text(f"---\n{fm}\n---\n\n{body.strip()}\n", "utf-8")
            staged.replace(file)
    return get_skill(slug) or {}


def delete_skill(slug: str) -> None:
    with _change_lock:
        d = _folder(SKILLS_DIR, slug)
        if d.is_dir():
            shutil.rmtree(d)


def _install(staged: Path, slug: str) -> None:
    with _change_lock:
        dest = _folder(SKILLS_DIR, slug)
        if dest.exists():
            raise FileExistsError("Una skill con questo identificativo è già presente.")
        staged.rename(dest)


def _import_roots() -> dict[str, Path]:
    return {"claude": HOME / ".claude" / "skills", "agents": HOME / ".agents" / "skills",
            "codex": CODEX_SKILLS_DIR}


def importable() -> list[dict]:
    out = []
    seen = set()
    for source, root in _import_roots().items():
        for manifest in sorted(root.glob("*/SKILL.md")):
            slug = manifest.parent.name
            s = get_skill(slug, root)
            if s and manifest.resolve() not in seen:
                seen.add(manifest.resolve())
                out.append({"slug": slug, "name": s["name"], "description": s["description"],
                            "source": source, "exists": (SKILLS_DIR / slug).exists()})
    return out


def import_skill(slug: str, source: str = "claude") -> None:
    root = _import_roots().get(source)
    if root is None:
        raise ValueError("Origine della skill non valida.")
    src = _folder(root, slug)
    if not get_skill(slug, root):
        raise FileNotFoundError("Skill da importare non trovata.")
    dest = _folder(SKILLS_DIR, slug)
    if dest.exists():
        raise FileExistsError("Una skill con questo identificativo è già presente.")

    def skip_links(folder, names):
        paths = (Path(folder) / name for name in names)
        return [p.name for p in paths if p.is_symlink() or p.is_junction()]

    with tempfile.TemporaryDirectory(dir=SKILLS_DIR) as tmp:
        staged = Path(tmp) / slug
        shutil.copytree(src, staged, ignore=skip_links)
        if not (staged / "SKILL.md").is_file():
            raise PermissionError("Il file SKILL.md deve appartenere alla cartella della skill.")
        _install(staged, slug)


def _package_slug(raw: bytes, fallback: str, preferred: str) -> str:
    if not raw or len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("Il file SKILL.md deve contenere istruzioni e avere al massimo 1 MB.")
    try:
        md = raw.decode("utf-8-sig")
    except UnicodeError as e:
        raise ValueError("Il file SKILL.md deve usare la codifica UTF-8.") from e
    meta, body = _parse(md)
    if not body.strip():
        raise ValueError("Il file SKILL.md deve contenere le istruzioni della skill.")
    name = meta.get("name")
    if not isinstance(name, str) or not name.strip():
        name = fallback
    generated = re.sub(r"-+", "-", SLUG.sub("-", name.lower())).strip("-")[:64].rstrip("-")
    slug = preferred.strip() or generated or "skill"
    if len(slug) > 64 or not PACKAGE_SLUG.fullmatch(slug) or not valid_slug(slug):
        raise ValueError("Usa un identificativo di massimo 64 caratteri con lettere minuscole, numeri e trattini singoli.")
    return slug


def _package_entries(archive: zipfile.ZipFile) -> dict[tuple[str, ...], zipfile.ZipInfo]:
    members = archive.infolist()
    if len(members) > MAX_PACKAGE_ENTRIES or sum(m.file_size for m in members) > MAX_SKILL_BYTES:
        raise ValueError("Il pacchetto può contenere fino a 1024 voci e 128 MB di contenuto.")
    entries, seen = {}, set()
    for member in members:
        parts = tuple(member.orig_filename.removesuffix("/").split("/"))
        if not all(valid_slug(part) for part in parts):
            raise ValueError("Il pacchetto contiene un percorso non valido per Windows.")
        if parts[0] == "__MACOSX" or parts[-1] == ".DS_Store":
            continue
        mode = stat.S_IFMT(member.external_attr >> 16)
        if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or member.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Il pacchetto contiene un collegamento o un file speciale.")
        if member.flag_bits & 1:
            raise ValueError("Il pacchetto contiene file protetti da password.")
        key = tuple(part.casefold() for part in parts)
        if key in seen:
            raise ValueError("Il pacchetto contiene percorsi duplicati.")
        seen.add(key)
        if not member.is_dir() and mode != stat.S_IFDIR:
            entries[parts] = member
    files = {tuple(part.casefold() for part in parts) for parts in entries}
    if any(parts[:i] in files for parts in seen for i in range(1, len(parts))):
        raise ValueError("Il pacchetto usa lo stesso percorso come file e cartella.")
    return entries


def _extract_package(source: BinaryIO, staged: Path, fallback: str, preferred: str) -> str:
    try:
        with zipfile.ZipFile(source) as archive:
            entries = _package_entries(archive)
            manifests = [parts for parts in entries if parts[-1].casefold() == "skill.md"]
            if not manifests:
                raise ValueError("Il pacchetto deve contenere un file SKILL.md.")
            depth = min(map(len, manifests))
            closest = [parts for parts in manifests if len(parts) == depth]
            if len(closest) != 1:
                raise ValueError("Il pacchetto contiene più skill. Importale in archivi separati.")
            manifest = closest[0]
            base = manifest[:-1]
            base_key = tuple(part.casefold() for part in base)
            with archive.open(entries[manifest]) as stream:
                slug = _package_slug(stream.read(MAX_MANIFEST_BYTES + 1), base[-1] if base else fallback, preferred)
            for parts, member in entries.items():
                if tuple(part.casefold() for part in parts[:len(base)]) != base_key:
                    continue
                relative = ("SKILL.md",) if parts == manifest else parts[len(base):]
                target = staged.joinpath(*relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as stream, target.open("xb") as file:
                    shutil.copyfileobj(stream, file, length=64 * 1024)
    except FileExistsError as e:
        raise ValueError("Il pacchetto contiene percorsi in conflitto su Windows.") from e
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, RuntimeError, zlib.error, NotImplementedError) as e:
        raise ValueError("Impossibile leggere il pacchetto ZIP della skill.") from e
    return slug


def import_package(source: BinaryIO, filename: str, preferred: str = "") -> dict:
    ext = Path(filename).suffix.lower()
    if ext not in (".zip", ".skill", ".md"):
        raise ValueError("Scegli un file .zip, .skill o .md.")
    if source.seek(0, os.SEEK_END) > MAX_PACKAGE_BYTES:
        raise ValueError("Il file da importare può avere al massimo 64 MB.")
    source.seek(0)
    fallback = Path(filename).stem
    with tempfile.TemporaryDirectory(prefix=".import-", dir=SKILLS_DIR) as tmp:
        staged = Path(tmp) / "content"
        staged.mkdir()
        if ext == ".md":
            raw = source.read(MAX_MANIFEST_BYTES + 1)
            slug = _package_slug(raw, fallback, preferred)
            (staged / "SKILL.md").write_bytes(raw)
        else:
            slug = _extract_package(source, staged, fallback, preferred)
        _install(staged, slug)
    skill = get_skill(slug)
    if skill is None:
        raise OSError("La skill importata non è più disponibile.")
    return {**skill, "resources": resources(slug)}


def export_package(slug: str) -> tuple[BinaryIO, int]:
    folder = _folder(SKILLS_DIR, slug)
    skill = get_skill(slug)
    if skill is None:
        raise FileNotFoundError("Skill non trovata.")
    name = skill["name"]
    wrapper = name if len(name) <= 64 and PACKAGE_SLUG.fullmatch(name) and valid_slug(name) else slug
    output = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)

    def unreadable(error: OSError) -> None:
        raise error

    try:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            count, size = 0, 0
            for parent, directories, filenames in folder.walk(follow_symlinks=False, on_error=unreadable):
                directories[:] = [d for d in directories if not (parent / d).is_junction()]
                for filename in sorted(filenames):
                    source = parent / filename
                    if source.is_symlink() or source.is_junction() or not source.is_file():
                        continue
                    relative = source.relative_to(folder)
                    source = workspace.resolve_path(folder, relative)
                    count += 1
                    size += source.stat().st_size
                    if count > MAX_PACKAGE_ENTRIES or size > MAX_SKILL_BYTES:
                        raise ValueError("La skill supera i limiti di esportazione del pacchetto.")
                    archive.write(source, arcname=f"{wrapper}/{relative.as_posix()}")
        compressed_size = output.tell()
        if compressed_size > MAX_PACKAGE_BYTES:
            raise ValueError("Il pacchetto ZIP della skill supera i 64 MB.")
        output.seek(0)
        return output, compressed_size
    except BaseException:
        output.close()
        raise


def index_prompt(project: dict | None = None) -> str:
    enabled = list_skills(project=project, enabled_only=True, automatic_only=True)
    if not enabled:
        return ""
    lines = "\n".join(f"- {s['slug']}: {s['description'][:320]}" for s in enabled[:80])
    return ("## Skill disponibili\nQuando un compito corrisponde a una skill, chiama `load_skill` con il suo nome "
            f"PRIMA di rispondere e segui le istruzioni.\n{lines}")
