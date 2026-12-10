"""Revisione del diff pubblicato su GitHub e invio delle segnalazioni confermate."""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import httpx

from . import auto_review, db, git_panel
from .config import CREATE_NO_WINDOW

PR_URL = re.compile(r"https://github\.com/([a-z0-9-]+/[\w.-]+)/pull/([1-9][0-9]{0,9})/?", re.ASCII | re.I)
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
SHA = re.compile(r"[0-9a-f]{40}")
ACTIVE: dict[str, asyncio.Task] = {}


class UnknownSubmission(git_panel.GitError):
    pass


def _target(root: Path, url: str) -> tuple[str, str, int]:
    match = PR_URL.fullmatch(url.strip())
    if not match or match[1].split("/")[1] in (".", ".."):
        raise git_panel.GitError("Incolla l’indirizzo HTTPS di una pull request su github.com.")
    repo, number = match[1], int(match[2])
    web = f"https://github.com/{repo}"
    if not git_panel._repo(root) or not any(
        (remote.get("web") or "").lower() == web.lower() for remote in git_panel.remotes(root)
    ):
        raise git_panel.GitError("La pull request deve appartenere a un remoto GitHub della cartella di lavoro.")
    return f"{web}/pull/{number}", f"repos/{repo}/pulls/{number}", number


def _request(root: Path, endpoint: str, payload: dict | None = None):
    token = git_panel._github_token()
    gh = git_panel._gh_command() if not token else None
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if gh:
        args = [*gh, "api", "--hostname", "github.com", endpoint]
        for key, value in headers.items():
            args.extend(["-H", f"{key}: {value}"])
        if payload is not None:
            args.extend(["--method", "POST", "--input", "-"])
        try:
            result = subprocess.run(args, cwd=root, env={**git_panel._env(root), "GH_PROMPT_DISABLED": "1"},
                                    input=json.dumps(payload).encode() if payload is not None else b"",
                                    capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            error = UnknownSubmission if payload is not None else git_panel.GitError
            raise error("GitHub non ha risposto in tempo.") from e
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace")
            status = re.search(r"\bHTTP (\d{3})\b", detail)
            if not status and payload is not None:
                raise UnknownSubmission("GitHub CLI non ha confermato l’invio.")
            if not status:
                raise git_panel.GitError("GitHub CLI non disponibile. Controlla l’accesso con gh auth status.")
            _check_status(int(status[1]), payload is not None)
            raise git_panel.GitError("GitHub CLI non ha completato la richiesta.")
        data = result.stdout
    else:
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif payload is not None:
            raise git_panel.GitError("Per pubblicare, collega GitHub CLI oppure imposta GH_TOKEN.")
        try:
            with httpx.Client(timeout=30, transport=git_panel._HTTP_TRANSPORT) as client:
                response = client.request("GET" if payload is None else "POST", f"https://api.github.com/{endpoint}",
                                          headers=headers, json=payload)
        except httpx.HTTPError as e:
            error = UnknownSubmission if payload is not None else git_panel.GitError
            raise error("GitHub non ha confermato la richiesta.") from e
        _check_status(response.status_code, payload is not None)
        data = response.content
    try:
        return json.loads(data)
    except ValueError as e:
        error = UnknownSubmission if payload is not None else git_panel.GitError
        raise error("GitHub ha restituito una risposta illeggibile.") from e


def _check_status(status: int, publishing: bool) -> None:
    if 200 <= status < 300:
        return
    if status in (401, 403, 404):
        raise git_panel.GitError(f"GitHub ha risposto {status}. Controlla l’indirizzo e i permessi sulla pull request.")
    if publishing and (status >= 500 or status == 408):
        raise UnknownSubmission(f"GitHub ha risposto {status} durante l’invio.")
    raise git_panel.GitError(f"GitHub ha rifiutato la richiesta (HTTP {status}).")


def _metadata(root: Path, endpoint: str) -> dict:
    data = _request(root, endpoint)
    try:
        head, base = data["head"]["sha"], data["base"]["sha"]
        if not SHA.fullmatch(head) or not SHA.fullmatch(base):
            raise ValueError
        return {"head": head, "base": base, "title": str(data["title"])[:300],
                "files": data["changed_files"], "state": data["state"]}
    except (TypeError, KeyError, ValueError) as e:
        raise git_panel.GitError("GitHub non ha restituito i dati della pull request.") from e


def _patch_lines(patch: str) -> tuple[set[int], int] | None:
    """Righe aggiunte e numero di righe rimosse, soltanto se tutti gli hunk sono completi."""
    added = set()
    old_left = new_left = line = 0
    deleted = 0
    started = False
    for row in patch.split("\n"):
        if match := HUNK.match(row):
            if old_left or new_left:
                return None
            started = True
            old_left, new_left = int(match[2] or 1), int(match[4] or 1)
            line = int(match[3])
        elif row.startswith((" ", "+", "-")):
            if row[0] == "+" and line > 0:
                added.add(line)
            old_left -= row[0] != "+"
            new_left -= row[0] != "-"
            line += row[0] != "-"
            deleted += row[0] == "-"
            if min(old_left, new_left) < 0:
                return None
        elif row and row != "\\ No newline at end of file":
            return None
    return (added, deleted) if started and old_left == new_left == 0 else None


def _read_diff(root: Path, url: str) -> tuple[dict, str, dict[str, set[int]]]:
    url, endpoint, number = _target(root, url)
    data = _metadata(root, endpoint)
    files = data["files"]
    if type(files) is not int or files < 0:
        raise git_panel.GitError("GitHub non ha restituito il numero dei file modificati.")
    anchors = {}
    parts = []
    length = reviewed = 0
    for page in range(1, (min(files, git_panel.MAX_FILES) + 99) // 100 + 1):
        rows = _request(root, f"{endpoint}/files?per_page=100&page={page}")
        if not isinstance(rows, list):
            raise git_panel.GitError("GitHub non ha restituito il diff della pull request.")
        for item in rows:
            path, patch = item.get("filename"), item.get("patch")
            if not isinstance(path, str) or not path or not isinstance(patch, str) or not patch:
                continue
            lines = _patch_lines(patch)
            if lines is None or (len(lines[0]), lines[1]) != (item.get("additions"), item.get("deletions")):
                continue
            block = f"\n--- File {json.dumps(path, ensure_ascii=False)}\n{patch}\n"
            if length + len(block) > git_panel.MAX_REVIEW:
                continue
            parts.append(block)
            length += len(block)
            reviewed += 1
            anchors[path] = lines[0]
    current = _metadata(root, endpoint)
    if (data["base"], data["head"]) != (current["base"], current["head"]):
        raise git_panel.GitError("La pull request è cambiata durante la lettura. Avvia una nuova revisione.")
    if not parts:
        raise git_panel.GitError("Non ci sono patch testuali entro il limite della revisione.")
    return {**data, "url": url, "number": number, "reviewed": reviewed}, "".join(parts), anchors


def _save(cid: str, draft: dict, **patch) -> dict:
    draft = {**draft, **patch}
    auto_review._save(cid, github_review=draft)
    return draft


def get(cid: str) -> dict:
    draft = auto_review.get(cid).get("github_review") or {}
    if cid not in ACTIVE:
        if draft.get("status") == "running":
            return {**draft, "status": "error", "error": "La revisione si è interrotta."}
        if draft.get("status") == "publishing":
            return {**draft, "status": "uncertain", "error": "Invio interrotto. Verifica la revisione su GitHub."}
    return draft


async def review(cid: str, root: Path, url: str) -> dict:
    async def work():
        draft = _save(cid, {}, id=db.new_id(), status="running", url=url)
        try:
            metadata, diff, anchors = await asyncio.to_thread(_read_diff, root, url)
            prompt = (f"Rivedi la pull request #{metadata['number']} al commit {metadata['head']}. "
                      "Limita le conclusioni ai file inclusi. Usa il percorso esatto indicato da File "
                      "e ancora le segnalazioni a righe aggiunte (+) quando possibile.\n"
                      + diff)
            result = await auto_review.model_review(prompt, normalize_paths=False)
            for finding in result["findings"]:
                finding["publishable"] = finding["line"] in anchors.get(finding["path"], ())
            return _save(cid, draft, status="ready", **metadata, **result)
        except (git_panel.GitError, OSError, httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as e:
            return _save(cid, draft, status="error", error=str(e) or type(e).__name__)

    return await _start(cid, work)


async def publish(cid: str, root: Path, draft_id: str, indices: list[int]) -> dict:
    async def work():
        draft = get(cid)
        if draft.get("id") != draft_id or draft.get("status") != "ready":
            raise git_panel.GitError("La revisione selezionata non può più essere pubblicata.")
        if not indices:
            raise git_panel.GitError("Seleziona le segnalazioni da pubblicare.")
        comments = []
        seen = set()
        for index in dict.fromkeys(indices):
            if not 0 <= index < len(draft["findings"]):
                raise git_panel.GitError("La selezione delle segnalazioni non è valida.")
            finding = draft["findings"][index]
            location = finding["path"], finding["line"]
            if not finding["publishable"] or location in seen:
                raise git_panel.GitError("Seleziona al massimo una segnalazione per ogni riga aggiunta del diff.")
            seen.add(location)
            comments.append({"path": finding["path"], "line": finding["line"], "side": "RIGHT",
                             "body": finding["text"]})
        _, endpoint, _ = await asyncio.to_thread(_target, root, draft["url"])
        current = await asyncio.to_thread(_metadata, root, endpoint)
        if current["state"] != "open" or any(current[ref] != draft[ref] for ref in ("head", "base")):
            raise git_panel.GitError("La pull request è cambiata o è chiusa. Avvia una nuova revisione.")
        _save(cid, draft, status="publishing")
        try:
            sent = await asyncio.to_thread(_request, root, f"{endpoint}/reviews", {
                "event": "COMMENT", "commit_id": draft["head"], "body": "Revisione da Lumen Studio.",
                "comments": comments,
            })
            if not isinstance(sent, dict) or type(sent.get("id")) is not int or sent["id"] <= 0:
                raise UnknownSubmission("GitHub non ha restituito il numero della revisione.")
        except UnknownSubmission as e:
            return _save(cid, draft, status="uncertain", error=f"{e} Verifica la revisione su GitHub.")
        except (git_panel.GitError, OSError) as e:
            _save(cid, draft, status="ready")
            raise git_panel.GitError(str(e)) from e
        return _save(cid, draft, status="published", review_url=f"{draft['url']}#pullrequestreview-{sent['id']}")

    return await _start(cid, work)


async def _start(cid: str, work) -> dict:
    if cid in ACTIVE:
        raise git_panel.GitError("Attendi la fine dell’operazione sulla pull request.")
    task = asyncio.create_task(work())
    ACTIVE[cid] = task
    task.add_done_callback(lambda _: ACTIVE.pop(cid, None))
    return await asyncio.shield(task)
