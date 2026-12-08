"""Stato Git della cartella di lavoro di una chat: file modificati, diff, cronologia e commit (azioni dell’utente)."""
from __future__ import annotations

import os
import re
import shutil
import urllib.parse
import subprocess
from pathlib import Path

from .config import CREATE_NO_WINDOW, DATA_DIR

TIMEOUT = 20
MAX_FILES = 500
MAX_DIFF = 200_000
FALLBACK_NAME = "Lumen Studio"
FALLBACK_EMAIL = "lumen@localhost"
STATUS = {"M": "modified", "A": "added", "D": "deleted", "R": "renamed", "C": "copied", "U": "conflict", "?": "untracked", "T": "modified"}


class GitError(RuntimeError):
    pass


def _env(root: Path) -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        # Le cartelle delle chat stanno dentro i dati di Lumen: non devono risalire a un repository esterno.
        root.resolve().relative_to(DATA_DIR)
        env["GIT_CEILING_DIRECTORIES"] = str(root.resolve().parent)
    except ValueError:
        pass
    return env


def _git(root: Path, *args: str, check: bool = True, config: tuple[str, ...] = (), timeout: int = TIMEOUT) -> str:
    binary = shutil.which("git")
    if not binary:
        raise GitError("Git non è installato. Installalo da git-scm.com oppure con: winget install Git.Git")
    command = [binary, *(item for pair in config for item in ("-c", pair)), "-C", str(root), *args]
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, env=_env(root),
                              creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        raise GitError("Git non ha risposto in tempo.") from e
    out = done.stdout.decode("utf-8", "replace")
    if check and done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip() or out.strip()
        raise GitError(message.splitlines()[-1] if message else f"git {args[0]} non riuscito")
    return out


def _repo(root: Path) -> tuple[Path, str] | None:
    if not root.is_dir():
        return None
    top = _git(root, "rev-parse", "--show-toplevel", check=False).strip()
    if not top:
        return None
    prefix = _git(root, "rev-parse", "--show-prefix", check=False).strip()
    return Path(top), prefix


def status(root: Path) -> dict:
    if not shutil.which("git"):
        return {"available": False, "repo": False}
    found = _repo(root)
    if not found:
        return {"available": True, "repo": False, "root": str(root)}
    top, prefix = found
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip() or "HEAD staccato"
    has_head = bool(_git(root, "rev-parse", "-q", "--verify", "HEAD", check=False).strip())
    raw = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", ".")
    files, entries, skip = [], raw.split("\0"), False
    for entry in entries:
        if skip:
            skip = False
            continue
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            skip = True  # il percorso di origine segue nel formato -z
        if prefix and not path.startswith(prefix):
            continue
        kind = STATUS.get(code[0] if code[0] not in " ?" else code[1], "modified")
        files.append({"path": path[len(prefix):], "status": kind, "staged": code[0] not in " ?"})
    ahead = behind = 0
    upstream = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False).strip()
    if upstream and has_head:
        counts = _git(root, "rev-list", "--left-right", "--count", "HEAD...@{u}", check=False).split()
        if len(counts) == 2:
            ahead, behind = int(counts[0]), int(counts[1])
    commits = []
    if has_head:
        log = _git(root, "log", "-n", "12", "--pretty=format:%h%x1f%s%x1f%an%x1f%ct", "--", ".", check=False)
        for line in log.splitlines():
            parts = line.split("\x1f")
            if len(parts) == 4:
                commits.append({"hash": parts[0], "subject": parts[1], "author": parts[2], "time": int(parts[3])})
    return {
        "available": True, "repo": True, "root": str(root), "toplevel": str(top), "prefix": prefix,
        "branch": branch, "upstream": upstream or None, "ahead": ahead, "behind": behind,
        "files": files[:MAX_FILES], "truncated": len(files) > MAX_FILES, "commits": commits,
        "remotes": remotes(root),
    }


def _inside(root: Path, path: str) -> Path:
    target = (root / path).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError as e:
        raise GitError("Percorso fuori dalla cartella di lavoro.") from e
    return target


def diff(root: Path, path: str) -> dict:
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    target = _inside(root, path)
    tracked = bool(_git(root, "ls-files", "--", path, check=False).strip())
    if not tracked:
        if not target.is_file():
            return {"path": path, "diff": "", "binary": False}
        data = target.read_bytes()[:MAX_DIFF]
        if b"\0" in data[:8000]:
            return {"path": path, "diff": "", "binary": True}
        lines = data.decode("utf-8", "replace").splitlines()
        text = f"@@ -0,0 +1,{len(lines)} @@ nuovo file\n" + "\n".join("+" + line for line in lines)
        return {"path": path, "diff": text, "binary": False}
    has_head = bool(_git(root, "rev-parse", "-q", "--verify", "HEAD", check=False).strip())
    text = _git(root, "diff", "--no-color", "--no-ext-diff", *(["HEAD"] if has_head else ["--cached"]), "--", path)
    binary = "Binary files" in text[:400] and "@@" not in text
    body = "\n".join(line for line in text.splitlines() if not line.startswith(("diff --git", "index ", "--- ", "+++ ")))
    return {"path": path, "diff": body[:MAX_DIFF], "binary": binary, "truncated": len(body) > MAX_DIFF}


MAX_REVIEW = 60_000


def review_diff(root: Path) -> dict:
    """Tutte le modifiche non registrate della cartella in un unico diff, per chiedere una revisione al modello."""
    state = status(root)
    if not state.get("repo"):
        raise GitError("La cartella non è un repository Git.")
    parts, omitted = [], []
    size = 0
    for item in state["files"]:
        piece = diff(root, item["path"])
        text = "(file binario)" if piece["binary"] else piece["diff"] or "(nessuna differenza testuale)"
        block = f"--- {item['path']} ({item['status']})\n{text}\n"
        if size + len(block) > MAX_REVIEW:
            omitted.append(item["path"])
            continue
        parts.append(block)
        size += len(block)
    if not parts and not omitted:
        raise GitError("Non ci sono modifiche da rivedere.")
    return {"diff": "\n".join(parts), "files": len(state["files"]), "omitted": omitted, "branch": state["branch"]}


def _base_ref(root: Path, branch: str) -> str | None:
    """Ramo di partenza per una revisione del ramo: quello predefinito del remoto, altrimenti main o master locali."""
    remote_head = _git(root, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD", check=False).strip()
    for ref in (remote_head, "main", "master", "origin/main", "origin/master"):
        if ref and ref != branch and _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False).strip():
            return ref
    return None


def branch_review_diff(root: Path) -> dict:
    """Tutto il lavoro del ramo rispetto al ramo di partenza (commit e modifiche non registrate), come in una pull request."""
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    branch = _branch(root)
    base = _base_ref(root, branch)
    if not base:
        raise GitError("Non trovo un ramo di partenza (main o master) con cui confrontare questo ramo.")
    merge_base = _git(root, "merge-base", base, "HEAD", check=False).strip()
    if not merge_base:
        raise GitError(f"Il ramo non ha una storia in comune con {base}.")
    commits = [line for line in _git(root, "log", "--format=%s", f"{merge_base}..HEAD").splitlines() if line.strip()]
    text = _git(root, "diff", "--no-color", "--relative", merge_base, "--", ".")
    if not text.strip():
        raise GitError(f"Il ramo non ha differenze rispetto a {base}.")
    parts, omitted, size = [], [], 0
    for block in re.split(r"(?m)^(?=diff --git )", text):
        if not block.strip():
            continue
        name = re.search(r"^diff --git a/(.+?) b/", block, re.M)
        if size + len(block) > MAX_REVIEW:
            omitted.append(name.group(1) if name else "?")
            continue
        parts.append(block)
        size += len(block)
    return {"diff": "".join(parts), "files": len(parts) + len(omitted), "omitted": omitted, "branch": branch,
            "base": base, "commits": commits}


def _recycle(target: Path) -> None:
    """Sposta un file nel Cestino di Windows (recuperabile); altrove lo elimina."""
    if os.name != "nt":
        target.unlink()
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, str(target) + "\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) != 0 or op.fAnyOperationsAborted:
        raise GitError("Non riesco a spostare il file nel Cestino.")


def discard(root: Path, path: str) -> dict:
    """Annulla le modifiche non registrate di un file: torna alla versione dell’ultimo commit.
    Un file nuovo (mai registrato) va nel Cestino."""
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    target = _inside(root, path)
    if target == root.resolve():
        raise GitError("Indica un file.")
    rel = str(target.relative_to(root.resolve()))
    has_head = bool(_git(root, "rev-parse", "-q", "--verify", "HEAD", check=False).strip())
    in_head = has_head and bool(_git(root, "ls-tree", "--name-only", "HEAD", "--", rel, check=False).strip())
    if in_head:
        _git(root, "restore", "--source=HEAD", "--staged", "--worktree", "--", rel)
    else:
        if _git(root, "ls-files", "--", rel, check=False).strip():
            _git(root, "rm", "-q", "--cached", "--", rel)  # aggiunto all’indice ma mai registrato
        if target.is_file():
            _recycle(target)
    return status(root)


# ---------------------------------------------------------------- remoti
NETWORK_TIMEOUT = 120


def _remote_web(url: str) -> tuple[str, str] | None:
    """(tipo, URL web del repository) per remoti GitHub o GitLab, altrimenti None."""
    url = url.strip()
    m = re.match(r"^(?:git@|ssh://git@)([^:/]+)[:/](.+?)(?:\.git)?/?$", url) or \
        re.match(r"^https?://(?:[^@/]+@)?([^/]+)/(.+?)(?:\.git)?/?$", url)
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2)
    kind = "github" if "github" in host else "gitlab" if "gitlab" in host else None
    return (kind, f"https://{host}/{path}") if kind else None


def remotes(root: Path) -> list[dict]:
    out = []
    for name in _git(root, "remote", check=False).split():
        url = _git(root, "remote", "get-url", name, check=False).strip()
        web = _remote_web(url)
        out.append({"name": name, "url": re.sub(r"//[^@/]+@", "//", url), "web": web[1] if web else None,
                    "kind": web[0] if web else None})
    return out


def _upstream(root: Path) -> str:
    return _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False).strip()


def _branch(root: Path) -> str:
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip()
    if not branch:
        raise GitError("Sei su un commit staccato: passa a un ramo prima di sincronizzare.")
    return branch


def push(root: Path, remote: str = "") -> dict:
    """Invia i commit del ramo attivo. Senza upstream lo crea sul remoto indicato (o origin)."""
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    branch = _branch(root)
    names = [r["name"] for r in remotes(root)]
    if not names:
        raise GitError("Il repository non ha remoti. Aggiungine uno con: git remote add origin <url>")
    if _upstream(root) and not remote:
        _git(root, "push", "--porcelain", timeout=NETWORK_TIMEOUT)
    else:
        target = remote or ("origin" if "origin" in names else names[0])
        if target not in names:
            raise GitError(f"Remoto {target} non trovato.")
        _git(root, "push", "--porcelain", "-u", target, branch, timeout=NETWORK_TIMEOUT)
    return status(root)


def pull(root: Path) -> dict:
    """Scarica e applica solo in avanti (--ff-only): niente merge impliciti né conflitti."""
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    _branch(root)
    if not _upstream(root):
        raise GitError("Il ramo non segue un ramo remoto: fai prima un push.")
    _git(root, "pull", "--ff-only", "--no-rebase", timeout=NETWORK_TIMEOUT)
    return status(root)


def fetch(root: Path) -> dict:
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    if remotes(root):
        _git(root, "fetch", "--prune", timeout=NETWORK_TIMEOUT)
    return status(root)


def pull_request_url(root: Path) -> dict:
    """Pagina web per aprire una pull request (GitHub) o merge request (GitLab) del ramo attivo."""
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    branch = _branch(root)
    upstream = _upstream(root)
    if not upstream:
        raise GitError("Fai prima un push del ramo.")
    remote_name = upstream.split("/", 1)[0]
    remote = next((r for r in remotes(root) if r["name"] == remote_name), None)
    if not remote or not remote["web"]:
        raise GitError("Le pull request sono disponibili per i remoti GitHub e GitLab.")
    head = _git(root, "symbolic-ref", "--short", "-q", f"refs/remotes/{remote_name}/HEAD", check=False).strip()
    base = head.split("/", 1)[1] if "/" in head else "main"
    if base == branch:
        raise GitError(f"Sei sul ramo principale ({base}): crea un ramo o un worktree per la pull request.")
    remote_branch = upstream.split("/", 1)[1]
    log = _git(root, "log", "--format=%s", f"{remote_name}/{base}..HEAD", check=False)
    subjects = [line.strip() for line in log.splitlines() if line.strip()]
    title = subjects[-1] if len(subjects) == 1 else remote_branch.replace("-", " ").replace("_", " ").strip().capitalize()
    body = "\n".join(f"- {line}" for line in reversed(subjects))
    return {"url": _pr_web_url(remote, base, remote_branch), "base": base, "branch": remote_branch, "kind": remote["kind"],
            "web": remote["web"], "title": title, "body": body, "commits": len(subjects),
            "direct": remote["kind"] == "github" and bool(_gh_command() or _github_token())}


def _pr_web_url(remote: dict, base: str, branch: str, title: str = "", body: str = "") -> str:
    q = urllib.parse.quote
    if remote["kind"] == "github":
        url = f"{remote['web']}/compare/{q(base, safe='')}...{q(branch, safe='')}?expand=1"
        extra = {"title": title, "body": body}
    else:
        url = (f"{remote['web']}/-/merge_requests/new?merge_request%5Bsource_branch%5D={q(branch, safe='')}"
               f"&merge_request%5Btarget_branch%5D={q(base, safe='')}")
        extra = {"merge_request[title]": title, "merge_request[description]": body}
    extra = {k: v for k, v in extra.items() if v}
    return url + ("&" + urllib.parse.urlencode(extra) if extra else "")


# ---------------------------------------------------------------- pull request diretta (come Codex)
_HTTP_TRANSPORT = None  # per i test


def _gh_command() -> list[str] | None:
    """CLI di GitHub, se installata e già collegata all'account (gh auth login)."""
    exe = shutil.which("gh") or next((str(p) for p in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GitHub CLI" / "gh.exe",)
                                     if p.is_file()), None)
    return [exe] if exe else None


def _github_token() -> str | None:
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or None


def create_pull_request(root: Path, title: str, body: str = "", draft: bool = False) -> dict:
    """Crea la pull request su GitHub con gh o con un token; altrimenti restituisce la pagina web già compilata."""
    info = pull_request_url(root)
    title = (title or "").strip() or info["title"]
    body = body or ""
    remote = {"kind": info["kind"], "web": info["web"]}
    web = _pr_web_url(remote, info["base"], info["branch"], title, body)
    if info["kind"] != "github":
        return {"created": False, "url": web, "reason": "Su GitLab la merge request si completa dalla pagina web."}
    gh = _gh_command()
    if gh:
        args = [*gh, "pr", "create", "--base", info["base"], "--head", info["branch"], "--title", title, "--body", body]
        if draft:
            args.append("--draft")
        try:
            done = subprocess.run(args, cwd=str(root), capture_output=True, timeout=NETWORK_TIMEOUT, env=_env(root),
                                  creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            raise GitError("GitHub non ha risposto in tempo.") from e
        out = done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")
        url = next(iter(re.findall(r"https://\S+/pull/\d+", out)), None)
        if done.returncode == 0 and url:
            return {"created": True, "url": url, "via": "gh"}
        if url and "already exists" in out:
            return {"created": False, "existing": True, "url": url, "reason": "Esiste già una pull request per questo ramo."}
        if not _github_token():
            raise GitError(out.strip().splitlines()[-1] if out.strip() else "gh pr create non riuscito")
    token = _github_token()
    if not token:
        return {"created": False, "url": web,
                "reason": "Per crearla da qui installa GitHub CLI (winget install GitHub.cli, poi gh auth login) o imposta GH_TOKEN."}
    import httpx
    owner_repo = urllib.parse.urlparse(info["web"]).path.strip("/")
    api = "https://api.github.com" if urllib.parse.urlparse(info["web"]).netloc == "github.com" \
        else f"https://{urllib.parse.urlparse(info['web']).netloc}/api/v3"
    try:
        with httpx.Client(timeout=NETWORK_TIMEOUT, transport=_HTTP_TRANSPORT) as c:
            r = c.post(f"{api}/repos/{owner_repo}/pulls", json={"title": title, "body": body, "head": info["branch"],
                                                               "base": info["base"], "draft": bool(draft)},
                       headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                "X-GitHub-Api-Version": "2022-11-28"})
    except httpx.HTTPError as e:
        raise GitError(f"GitHub non raggiungibile: {e}") from e
    if r.status_code == 201:
        return {"created": True, "url": r.json()["html_url"], "via": "api"}
    detail = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    errors = " ".join(str(e.get("message", "")) for e in detail.get("errors", []) if isinstance(e, dict))
    if r.status_code == 422 and "already exists" in errors:
        return {"created": False, "existing": True, "url": web, "reason": "Esiste già una pull request per questo ramo."}
    raise GitError(f"GitHub ha rifiutato la pull request: {detail.get('message') or r.status_code} {errors}".strip())


def _github_api(method: str, path: str, body: dict | None = None) -> tuple[int, object]:
    """Chiama l'API di GitHub con gh (che ha già le credenziali) o con GH_TOKEN/GITHUB_TOKEN."""
    import json
    gh = _gh_command()
    if gh:
        args = [*gh, "api", "-X", method, path, "-H", "Accept: application/vnd.github+json", "--include"]
        if body is not None:
            args += ["--input", "-"]
        try:
            done = subprocess.run(args, input=json.dumps(body).encode() if body is not None else None, capture_output=True,
                                  timeout=NETWORK_TIMEOUT, creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise GitError("GitHub non ha risposto in tempo.") from e
        out = done.stdout.decode("utf-8", "replace")
        head, _, payload = out.partition("\r\n\r\n") if "\r\n\r\n" in out else out.partition("\n\n")
        match = re.match(r"HTTP/\S+ (\d+)", head)
        if not match:
            raise GitError(done.stderr.decode("utf-8", "replace").strip() or "gh api non riuscito")
        try:
            return int(match.group(1)), json.loads(payload or "null")
        except ValueError:
            return int(match.group(1)), None
    token = _github_token()
    if not token:
        raise GitError("Serve GitHub CLI collegata (gh auth login) o la variabile GH_TOKEN.")
    import httpx
    try:
        with httpx.Client(timeout=NETWORK_TIMEOUT, transport=_HTTP_TRANSPORT) as c:
            r = c.request(method, f"https://api.github.com/{path.lstrip('/')}", json=body,
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                   "X-GitHub-Api-Version": "2022-11-28"})
    except httpx.HTTPError as e:
        raise GitError(f"GitHub non raggiungibile: {e}") from e
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, None


def publish_review(root: Path, summary: str, findings: list[dict]) -> dict:
    """Pubblica le segnalazioni come revisione (solo commenti) sulla pull request aperta del ramo, come fa Codex."""
    info = pull_request_url(root)
    if info["kind"] != "github":
        raise GitError("La pubblicazione delle revisioni è disponibile solo per GitHub.")
    owner_repo = urllib.parse.urlparse(info["web"]).path.strip("/")
    owner = owner_repo.split("/")[0]
    query = urllib.parse.urlencode({"head": f"{owner}:{info['branch']}", "state": "open"})
    status_code, pulls = _github_api("GET", f"repos/{owner_repo}/pulls?{query}")
    if status_code != 200 or not isinstance(pulls, list):
        raise GitError(f"Non riesco a leggere le pull request ({status_code}).")
    if not pulls:
        raise GitError("Non c'è una pull request aperta per questo ramo: creala prima.")
    pr = pulls[0]
    # Commenti in linea solo dove la riga è nel diff della PR; il resto va nel testo della revisione.
    status_code, files = _github_api("GET", f"repos/{owner_repo}/pulls/{pr['number']}/files?per_page=100")
    in_diff: dict[str, set[int]] = {}
    for f in files if isinstance(files, list) else []:
        lines, n = set(), 0
        for row in (f.get("patch") or "").splitlines():
            h = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", row)
            if h:
                n = int(h.group(1))
            elif not row.startswith("-"):
                lines.add(n)
                n += 1
        in_diff[f.get("filename", "")] = lines
    inline, other = [], []
    for f in findings:
        text = f"**{f.get('severity', 'media')}** · {f.get('text', '')}"
        if f.get("line") in in_diff.get(f.get("path", ""), set()):
            inline.append({"path": f["path"], "line": int(f["line"]), "side": "RIGHT", "body": text})
        else:
            other.append(f"- `{f.get('path')}:{f.get('line')}` {text}")
    body = "\n\n".join(x for x in ((summary or "").strip(), "\n".join(other)) if x) or "Nessun problema trovato."
    body += "\n\n_Revisione generata con il modello locale in Lumen Studio._"
    status_code, res = _github_api("POST", f"repos/{owner_repo}/pulls/{pr['number']}/reviews",
                                   {"event": "COMMENT", "body": body, "comments": inline})
    if status_code not in (200, 201):
        message = res.get("message") if isinstance(res, dict) else status_code
        raise GitError(f"GitHub ha rifiutato la revisione: {message}")
    return {"url": (res or {}).get("html_url") or pr.get("html_url"), "number": pr["number"], "inline": len(inline), "general": len(other)}


def init(root: Path) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    if _repo(root):
        raise GitError("La cartella è già un repository Git.")
    _git(root, "init", "-b", "main")
    return status(root)


def commit(root: Path, message: str, paths: list[str] | None = None) -> dict:
    message = message.strip()
    if not message:
        raise GitError("Scrivi un messaggio di commit.")
    if not _repo(root):
        raise GitError("La cartella non è un repository Git.")
    selected = [str(_inside(root, p).relative_to(root.resolve())) for p in paths] if paths else ["."]
    _git(root, "add", "-A", "--", *selected)
    config: tuple[str, ...] = ()
    if not _git(root, "config", "user.name", check=False).strip():
        config += (f"user.name={FALLBACK_NAME}",)
    if not _git(root, "config", "user.email", check=False).strip():
        config += (f"user.email={FALLBACK_EMAIL}",)
    staged = _git(root, "diff", "--cached", "--name-only", "--", *selected).strip()
    if not staged:
        raise GitError("Non ci sono modifiche da registrare.")
    _git(root, "commit", "-q", "-m", message, "--", *selected, config=config)
    return status(root)
