"""Worktree Git per chat: la chat di un progetto lavora su un ramo isolato e alla fine si unisce.

Come nella app Codex, più chat dello stesso progetto possono modificare il codice in parallelo
senza toccare la cartella del progetto finché l'utente non sceglie di unire il ramo.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import git_panel, tools

SLUG = re.compile(r"[^a-z0-9]+")


def _record(cid: str) -> Path:
    record = tools.worktree_record(cid)
    if record is None:
        raise LookupError("Chat non valida.")
    return record


def _load(cid: str) -> dict | None:
    record = _record(cid)
    try:
        data = json.loads(record.read_text("utf-8")) if record.is_file() else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _store(cid: str, tree: dict | None) -> None:
    record = _record(cid)
    if tree is None:
        record.unlink(missing_ok=True)
    else:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(tree, indent=2, ensure_ascii=False), "utf-8")


def _base(project: dict | None) -> Path:
    if not project:
        raise git_panel.GitError("I worktree sono disponibili per le chat dei progetti.")
    return tools.workspace_root("", project)


def _identity(root: Path) -> tuple[str, ...]:
    config: tuple[str, ...] = ()
    if not git_panel._git(root, "config", "user.name", check=False).strip():
        config += (f"user.name={git_panel.FALLBACK_NAME}",)
    if not git_panel._git(root, "config", "user.email", check=False).strip():
        config += (f"user.email={git_panel.FALLBACK_EMAIL}",)
    return config


def info(cid: str, project: dict | None) -> dict:
    tree = _load(cid)
    if not project:
        return {"available": False, "reason": "I worktree sono disponibili per le chat dei progetti.", "worktree": None}
    base = _base(project)
    repo = git_panel._repo(base) if base.is_dir() else None
    if not repo:
        return {"available": False, "reason": "La cartella del progetto non è un repository Git.", "worktree": None}
    if tree:
        root = Path(tree["root"])
        tree = {**tree, "missing": not root.is_dir()}
        if root.is_dir():
            tree["ahead"] = int(git_panel._git(base, "rev-list", "--count", f"HEAD..{tree['branch']}",
                                               check=False).strip() or 0)
            tree["dirty"] = bool(git_panel._git(root, "status", "--porcelain", check=False).strip())
    has_head = bool(git_panel._git(base, "rev-parse", "-q", "--verify", "HEAD", check=False).strip())
    return {"available": has_head, "reason": None if has_head else "Il repository del progetto non ha ancora commit.",
            "project_root": str(base), "worktree": tree}


def create(cid: str, project: dict | None, title: str = "") -> dict:
    base = _base(project)
    found = git_panel._repo(base) if base.is_dir() else None
    if not found:
        raise git_panel.GitError("La cartella del progetto non è un repository Git.")
    top, prefix = found
    if tools.chat_worktree(cid):
        raise git_panel.GitError("La chat ha già un worktree.")
    head = git_panel._git(base, "rev-parse", "HEAD", check=False).strip()
    if not head:
        raise git_panel.GitError("Il repository del progetto non ha ancora commit.")
    base_branch = git_panel._git(base, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip()
    label = SLUG.sub("-", title.lower()).strip("-")[:32].strip("-") or "chat"
    branch = f"lumen/{label}-{cid[:6]}"
    path = tools.WORKTREES_DIR / cid
    tools.WORKTREES_DIR.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise git_panel.GitError("La cartella del worktree esiste già: rimuovila o scegli un’altra chat.")
    git_panel._git(base, "worktree", "add", "-q", "-b", branch, str(path), head)
    root = path / prefix if prefix else path
    root.mkdir(parents=True, exist_ok=True)
    tree = {"path": str(path), "root": str(root), "branch": branch, "base_branch": base_branch or None,
            "base_commit": head, "repo": str(top), "created": int(time.time())}
    _store(cid, tree)
    return info(cid, project)


def _current(cid: str) -> dict:
    tree = _load(cid)
    if not tree:
        raise git_panel.GitError("La chat non ha un worktree.")
    return tree


def merge(cid: str, project: dict | None) -> dict:
    """Unisce il ramo della chat nel ramo attivo della cartella del progetto."""
    base = _base(project)
    tree = _current(cid)
    root = Path(tree["root"])
    if root.is_dir() and git_panel._git(root, "status", "--porcelain", check=False).strip():
        raise git_panel.GitError("Nel worktree ci sono modifiche non registrate: fai prima un commit dalla scheda Git.")
    ahead = int(git_panel._git(base, "rev-list", "--count", f"HEAD..{tree['branch']}", check=False).strip() or 0)
    if not ahead:
        raise git_panel.GitError("Non ci sono commit nuovi da unire.")
    target = git_panel._git(base, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip() or "HEAD"
    try:
        git_panel._git(base, "merge", "--no-ff", "--no-edit", "-m", f"Unisci {tree['branch']}", tree["branch"],
                       config=_identity(base))
    except git_panel.GitError as e:
        git_panel._git(base, "merge", "--abort", check=False)
        raise git_panel.GitError(f"Unione non riuscita, la cartella del progetto è rimasta com’era. {e}") from e
    return {**info(cid, project), "merged": {"commits": ahead, "into": target}}


def remove(cid: str, project: dict | None, *, force: bool = False, delete_branch: bool = False) -> dict:
    base = _base(project)
    tree = _current(cid)
    path = Path(tree["path"])
    if path.is_dir():
        if not force and git_panel._git(path, "status", "--porcelain", check=False).strip():
            raise git_panel.GitError("Il worktree contiene modifiche non registrate.")
        git_panel._git(base, "worktree", "remove", *(["--force"] if force else []), str(path))
    git_panel._git(base, "worktree", "prune", check=False)
    if delete_branch:
        git_panel._git(base, "branch", "-D", tree["branch"], check=False)
    _store(cid, None)
    return info(cid, project)


def cleanup_deleted_chat(cid: str, project: dict | None) -> None:
    """Alla cancellazione della chat rimuove il worktree se pulito; il ramo e i suoi commit restano."""
    tree = _load(cid)
    if not tree or not project:
        return
    path = Path(tree.get("path", ""))
    try:
        base = _base(project)
        if path.is_dir() and not git_panel._git(path, "status", "--porcelain", check=False).strip():
            git_panel._git(base, "worktree", "remove", str(path), check=False)
        git_panel._git(base, "worktree", "prune", check=False)
        if not path.is_dir():
            _store(cid, None)
    except (git_panel.GitError, OSError):
        pass
