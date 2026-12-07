"""Download riprendibili dei file di una revisione Hugging Face."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from . import db, folder_access
from .config import DATA_DIR

HF = "https://huggingface.co"
REPO = re.compile(r"[a-z0-9_][a-z0-9._-]{0,95}/[a-z0-9_][a-z0-9._-]{0,95}", re.I)
REVISION = re.compile(r"[0-9a-f]{40}")
CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)", re.I)
TRANSIENT = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class RemoteFile:
    size: int
    digest: str | None


def repo_name(value: str) -> str:
    if (not isinstance(value, str) or not REPO.fullmatch(value) or "--" in value or ".." in value
            or any(part.endswith((".", "-")) for part in value.split("/"))):
        raise ValueError("Indica un repository Hugging Face nel formato autore/modello.")
    return value


def file_names(values: list[str]) -> list[str]:
    if not isinstance(values, list) or not values:
        raise ValueError("Seleziona almeno un file da scaricare.")
    names = {}
    for value in values:
        if not isinstance(value, str) or value == "." or "\\" in value or folder_access.relative_path(value).as_posix() != value:
            raise ValueError("Percorso del file Hugging Face non valido.")
        name = value.casefold()
        if name in names and names[name] != value:
            raise ValueError("Due file hanno lo stesso percorso su Windows.")
        names[name] = value
    for path in names:
        if any(parent.as_posix() in names for parent in Path(path).parents):
            raise ValueError("Un percorso è usato sia come file sia come cartella.")
    return sorted(names.values())


def _managed_path(root: Path, relative: Path) -> Path:
    base = root.resolve()
    target = (base / relative).resolve()
    if not target.is_relative_to(base):
        raise PermissionError("Il download esce dalla cartella gestita da Lumen.")
    return target


def _file_size(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0


def _matches(path: Path, remote: RemoteFile) -> bool:
    if not path.is_file() or path.stat().st_size != remote.size:
        return False
    if remote.digest is None:
        return True
    digest = hashlib.sha256() if len(remote.digest) == 64 else hashlib.sha1(f"blob {remote.size}\0".encode())
    with path.open("rb") as file:
        return hashlib.file_digest(file, lambda: digest).hexdigest() == remote.digest


async def _verified(path: Path, remote: RemoteFile) -> bool:
    task = asyncio.create_task(asyncio.to_thread(_matches, path, remote))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class Downloads:
    def __init__(self, *, hf: str = HF, data_dir: Path = DATA_DIR, transport: httpx.AsyncBaseTransport | None = None):
        self.hf, self.data_dir, self.transport = hf, data_dir, transport
        self.items: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.locks: dict[Path, asyncio.Lock] = {}

    def restore(self) -> None:
        self.items = {}
        self.tasks = {}
        self.locks = {}
        for row in db.rows("SELECT item FROM model_downloads"):
            item = db.jloads(row["item"], {})
            if not item:
                continue
            if item["status"] == "running":
                item.update(status="paused", speed=0)
                self._save(item)
            self.items[item["id"]] = item

    @staticmethod
    def _save(item: dict) -> None:
        db.execute("INSERT INTO model_downloads(id,item) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET item=excluded.item",
                   (item["id"], json.dumps(item, ensure_ascii=False)))

    def list(self) -> list[dict]:
        return sorted(self.items.values(), key=lambda d: -d["started"])

    def start(self, repo: str, files: list[str]) -> dict:
        repo, files = repo_name(repo), file_names(files)
        did = hashlib.sha256(json.dumps([repo.casefold(), files]).encode()).hexdigest()[:16]
        if did not in self.items:
            self.items[did] = {"id": did, "repo": repo, "files": files, "dest": None, "revision": None,
                               "done": 0, "total": 0, "status": "paused", "error": None, "started": time.time(), "speed": 0}
        elif self.items[did]["status"] == "done":
            self.items[did].update(status="paused", dest=None, revision=None, done=0, total=0, started=time.time())
        return self.resume(did)

    def resume(self, did: str) -> dict:
        item = self.items[did]
        task = self.tasks.get(did)
        if item["status"] == "done" or (task and not task.done()):
            return item
        item.update(status="running", error=None, speed=0)
        self._save(item)
        self.tasks[did] = asyncio.create_task(self._run(item))
        return item

    async def pause(self, did: str, *, status: str = "paused") -> dict:
        item = self.items[did]
        task = self.tasks.get(did)
        if task and not task.done():
            if item["status"] == "running":
                item.update(status=status, speed=0)
                self._save(item)
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return item

    async def close(self) -> None:
        await asyncio.gather(*(self.pause(did) for did in list(self.tasks)), return_exceptions=True)

    async def _revision(self, client: httpx.AsyncClient, repo: str) -> str:
        response = await client.get(f"{self.hf}/api/models/{repo}/revision/main")
        response.raise_for_status()
        revision = response.json().get("sha")
        if not isinstance(revision, str) or not REVISION.fullmatch(revision):
            raise ValueError("Hugging Face non ha fornito la revisione del modello.")
        return revision

    async def _metadata(self, client: httpx.AsyncClient, url: str) -> RemoteFile:
        response = await client.head(url, follow_redirects=False)
        if not response.is_redirect:
            response.raise_for_status()
        etag = response.headers.get("x-linked-etag") or response.headers.get("etag", "")
        digest = etag.strip('"').lower()
        if not re.fullmatch(r"[a-f0-9]{64}|[a-f0-9]{40}", digest) or (response.is_redirect and not response.headers.get("x-linked-etag")):
            digest = None
        size = response.headers.get("x-linked-size")
        if size is None:
            if response.is_redirect:
                response = await client.head(url)
                response.raise_for_status()
            size = response.headers.get("content-length")
        if size is None or not size.isdecimal():
            raise ValueError("Hugging Face non ha fornito la dimensione del file.")
        return RemoteFile(int(size), digest)

    async def _write(self, client: httpx.AsyncClient, url: str, part: Path, remote: RemoteFile,
                     progress: Callable[[int], None]) -> None:
        pos = _file_size(part)
        if pos >= remote.size:
            pos = 0
        progress(pos)
        while True:
            headers = {"Range": f"bytes={pos}-"} if pos else {}
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 416 and pos:
                    pos = 0
                    continue
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("Il server ha inviato un download con una codifica imprevista.")
                if response.status_code == 206:
                    span = CONTENT_RANGE.fullmatch(response.headers.get("content-range", ""))
                    if not span:
                        raise ValueError("Il server ha inviato un intervallo di byte non verificabile.")
                    start, end, size = map(int, span.groups())
                    if start != pos or not start <= end < size or size != remote.size:
                        raise ValueError("Il server ha inviato un intervallo di byte diverso da quello richiesto.")
                    stop = end + 1
                elif response.status_code == 200:
                    pos, stop = 0, remote.size
                else:
                    raise ValueError("Risposta imprevista durante il download.")
                progress(pos)
                with part.open("ab" if pos else "wb") as file:
                    async for chunk in response.aiter_raw():
                        if pos + len(chunk) > stop:
                            raise ValueError("Il server ha inviato più byte del previsto.")
                        file.write(chunk)
                        pos += len(chunk)
                        progress(pos)
                if pos != stop:
                    raise httpx.ReadError("Trasferimento interrotto.")
                if stop == remote.size:
                    return

    async def _file(self, client: httpx.AsyncClient, url: str, target: Path, part: Path, remote: RemoteFile,
                    progress: Callable[[int], None]) -> None:
        async with self.locks.setdefault(target, asyncio.Lock()):
            if await _verified(target, remote):
                progress(remote.size)
                return
            part.parent.mkdir(parents=True, exist_ok=True)
            if not await _verified(part, remote):
                for attempt in range(3):
                    try:
                        await self._write(client, url, part, remote, progress)
                        break
                    except (httpx.TransportError, httpx.HTTPStatusError) as error:
                        if attempt == 2 or (isinstance(error, httpx.HTTPStatusError) and error.response.status_code not in TRANSIENT):
                            raise
                        await asyncio.sleep(.5 * (2 ** attempt))
                if not await _verified(part, remote):
                    raise ValueError(f"Verifica del download non riuscita per {target.name}.")
            target.parent.mkdir(parents=True, exist_ok=True)
            part.replace(target)
            progress(remote.size)

    async def _run(self, item: dict) -> None:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=90), follow_redirects=True,
                                         headers={"Accept-Encoding": "identity"}, transport=self.transport) as client:
                repo = item["repo"]
                revision = item["revision"] or await self._revision(client, repo)
                snapshot = Path("hub") / f"models--{repo.replace('/', '--')}" / "snapshots" / revision
                model_root = _managed_path(self.data_dir, Path("models"))
                item.update(revision=revision, dest=str(_managed_path(model_root, snapshot)))
                self._save(item)
                urls = [f"{self.hf}/{repo}/resolve/{revision}/{quote(path, safe='/')}" for path in item["files"]]
                remotes = [await self._metadata(client, url) for url in urls]
                item.update(done=0, total=sum(file.size for file in remotes))
                self._save(item)
                previous = sample_bytes = 0
                last_sample = time.monotonic()
                for path, url, remote in zip(item["files"], urls, remotes, strict=True):
                    target = _managed_path(model_root, snapshot / path)
                    key = hashlib.sha256(f"{repo.casefold()}\0{revision}\0{path}".encode()).hexdigest()
                    part = _managed_path(self.data_dir, Path("hub-partials") / (key + ".part"))

                    def progress(amount: int) -> None:
                        nonlocal last_sample, sample_bytes
                        item["done"] = previous + amount
                        now = time.monotonic()
                        if now - last_sample >= 1:
                            item["speed"] = max(0, item["done"] - sample_bytes) / (now - last_sample)
                            last_sample, sample_bytes = now, item["done"]
                            self._save(item)

                    await self._file(client, url, target, part, remote, progress)
                    previous += remote.size
                    self._save(item)
            item["status"] = "done"
        except asyncio.CancelledError:
            if item["status"] == "running":
                item["status"] = "paused"
        except httpx.HTTPStatusError as error:
            item.update(status="error", error=f"Hugging Face ha risposto con HTTP {error.response.status_code}.")
        except httpx.HTTPError:
            item.update(status="error", error="Connessione interrotta durante il download.")
        except Exception as error:
            item.update(status="error", error=str(error))
        finally:
            item["speed"] = 0
            self._save(item)
