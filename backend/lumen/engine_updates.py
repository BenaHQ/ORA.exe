"""Discover and apply individually approved engine packages."""
from __future__ import annotations

import asyncio
import hashlib
import re
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

import httpx

from . import strata
from .config import CREATE_NO_WINDOW, LLAMA_DIR, WINDOWS_POWERSHELL, find_llama_server, find_strata, save_settings
from .engines import EngineBusy, engine_env, manager

LLAMA_RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
LLAMA_ASSETS = "https://github.com/ggml-org/llama.cpp/releases/download/"
STRATA_RELEASES = "https://api.github.com/repos/Niko1221/Strata/releases"


def _offer(component, title, version, current, size, **extra) -> dict:
    return {"component": component, "title": title, "version": version, "current": current,
            "bytes": size or 0, **extra}


def _release_info(release: dict, repo: str) -> dict:
    tag = release.get("tag_name", "")
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+", tag):
        return {}
    return {"notes": (release.get("body") or "").strip()[:24000],
            "release_url": f"https://github.com/{repo}/releases/tag/{tag}"}


def _with_strata_releases(offers):
    if not offers:
        return offers
    try:
        response = httpx.get(STRATA_RELEASES, params={"per_page": 12}, timeout=8)
        response.raise_for_status()
        releases = response.json()
    except (httpx.HTTPError, ValueError):
        return offers
    for offer in offers:
        prefix = f"{offer['package']}-{offer['version']}-"
        release = next((r for r in releases if not r.get("draft") and
                        any(asset["name"].startswith(prefix) for asset in r["assets"])), None)
        if release:
            offer.update(_release_info(release, "Niko1221/Strata"))
    return offers


def _llama_version(binary: str) -> int:
    result = subprocess.run([binary, "--version"], capture_output=True, timeout=15, check=True,
                            encoding="utf-8", errors="replace", env=engine_env(binary),
                            creationflags=CREATE_NO_WINDOW)
    output = result.stdout + result.stderr
    m = re.search(r"\bbuild (\d+)\b", output) or re.search(r"(?m)^version:\s*(\d+)(?:\s|$)", output)
    if not m:
        raise ValueError("Impossibile leggere il numero di build di llama.cpp.")
    return int(m[1])


def _nvidia_driver() -> int | None:
    """Versione principale del driver NVIDIA, o None se non c'è una GPU NVIDIA utilizzabile."""
    try:
        output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"\s*(\d+)", output)
    return int(m[1]) if m else None


def _vulkan_gpu() -> bool:
    """GPU AMD o Intel Arc: la build Vulkan di llama.cpp le usa (le integrate di base vanno meglio su CPU)."""
    try:
        output = subprocess.check_output(
            [str(WINDOWS_POWERSHELL), "-NoProfile", "-Command",
             "(Get-CimInstance Win32_VideoController).Name"],
            text=True, timeout=20, creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"\b(AMD|Radeon|Arc)\b", output, re.I))


def _cuda_backend(driver: int) -> str:
    return "cuda13" if driver >= 595 else "cuda12"


def _hardware_backend() -> str:
    """Build da scaricare quando Lumen installa llama.cpp per la prima volta su questo PC."""
    driver = _nvidia_driver()
    if driver:
        return _cuda_backend(driver)
    return "vulkan" if _vulkan_gpu() else "cpu"


def _llama_offer() -> list[dict]:
    """Aggiornamento della build in uso oppure, se manca, prima installazione scelta in base all'hardware."""
    binary = find_llama_server()
    current = _llama_version(binary) if binary else 0
    if binary:
        sibling = Path(binary).parent
        backend = "cpu"
        if (sibling / "ggml-vulkan.dll").exists() and not (sibling / "ggml-cuda.dll").exists():
            backend = "vulkan"
        elif (sibling / "ggml-hip.dll").exists():
            raise ValueError("Il download automatico di llama.cpp per questo backend AMD non è disponibile.")
        elif (sibling / "ggml-cuda.dll").exists():
            driver = _nvidia_driver()
            if driver is None:
                raise ValueError("Driver NVIDIA non trovato: impossibile scegliere la build CUDA di llama.cpp.")
            backend = _cuda_backend(driver)
    else:
        backend = _hardware_backend()
    r = httpx.get(LLAMA_RELEASES, params={"per_page": 12}, timeout=15)
    r.raise_for_status()
    for release in r.json():
        tag = release["tag_name"]
        if release.get("draft") or not re.fullmatch(r"b\d+", tag):
            continue
        if int(tag[1:]) <= current:
            return []
        assets = release["assets"]
        if backend.startswith("cuda"):
            major = backend.removeprefix("cuda")
            pattern = rf"llama-{tag}-bin-win-cuda-({major}\.\d+)-x64\.zip"
            package = next((a for a in assets if re.fullmatch(pattern, a["name"])), None)
            if not package:
                continue
            toolkit = re.fullmatch(pattern, package["name"])[1]
            runtimes = f"cudart-llama-bin-win-cuda-{toolkit}-x64.zip"
            runtime = next((a for a in assets if a["name"] == runtimes), None)
            if not runtime:
                continue
            selected = [package, runtime]
        else:
            name = f"llama-{tag}-bin-win-{backend}-x64.zip"
            selected = [a for a in assets if a["name"] == name]
            if not selected:
                continue
        if all(a["browser_download_url"] == f"{LLAMA_ASSETS}{tag}/{a['name']}"
               and re.fullmatch(r"sha256:[0-9a-f]{64}", a.get("digest") or "") for a in selected):
            return [_offer("llamacpp", "llama.cpp", tag, f"b{current}" if current else "", sum(a["size"] for a in selected),
                           assets=selected, binary=binary, description=f"Motore GGUF per Windows · {toolkit if backend.startswith('cuda') else backend.upper()}",
                           **_release_info(release, "ggml-org/llama.cpp"))]
    return []


def _strata_offers() -> list[dict]:
    binary = find_strata()
    if not binary:
        return []
    report = strata.run_json(strata.argv(binary, "update", "--check", "--json", "--want-engine"))
    offers = []
    for component, title, description in (
        ("engine", "Strata Engine", "Motore di inferenza principale per le famiglie che usano il runtime Strata standard."),
        ("control", "Strata Control", "Componente che gestisce Terminal, catalogo, configurazioni e avvio dei motori."),
    ):
        row = report.get(component, {})
        if row.get("status") in ("available", "install") and row.get("offered"):
            current, offered = row.get("installed"), row["offered"]
            if component == "engine":
                current = (current or {}).get("version")
                description += f" Pacchetto {offered.get('variant') or offered.get('backend') or 'del tuo PC'}."
                offered = offered["version"]
            offers.append(_offer(f"strata:{component}", title, offered, current, row["download_bytes"],
                                 description=description, package=f"strata-{component}"))
    for row in report.get("shape_engines", []):
        if row["status"] == "available":
            offers.append(_offer(f"strata:{row['shape']}", f"Strata · {row['title']}", row["offered"],
                                 row["installed"], row["download_bytes"],
                                 description=f"Motore di inferenza dedicato a {row['title']}.", package=row["component"]))
    return _with_strata_releases(offers)


def shape_offer(family: str, variant: str) -> dict | None:
    row = strata.bridge("shape-check", family, variant)
    if row["component"] == "engine":
        if row["status"] in ("available", "install") and row["offered"]:
            return _offer("strata:engine", "Strata Engine", row["offered"]["version"],
                          (row["installed"] or {}).get("version"), row["download_bytes"])
        return None
    if row["status"] not in ("available", "install") or not row["offered"]:
        return None
    return _offer(f"strata:{row['shape']}", f"Strata · {row['title']}", row["offered"],
                  row["installed"], row["download_bytes"], family=family, variant=variant)


def _install_llama(offer: dict, progress) -> None:
    parent = LLAMA_DIR
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix="download-") as temp:
        root = Path(temp)
        package = root / "engine"
        package.mkdir()
        completed = 0
        started = time.monotonic()
        for asset in offer["assets"]:
            archive = root / asset["name"]
            digest = hashlib.sha256()
            with httpx.stream("GET", asset["browser_download_url"], follow_redirects=True, timeout=45) as r:
                r.raise_for_status()
                with archive.open("wb") as file:
                    for chunk in r.iter_bytes(1024 * 1024):
                        file.write(chunk)
                        digest.update(chunk)
                        if file.tell() > asset["size"]:
                            raise ValueError("Il pacchetto supera la dimensione pubblicata.")
                        done = completed + file.tell()
                        progress({"event": "progress", "done": done, "total": offer["bytes"],
                                  "phase": "download", "bytes_per_second": done / max(time.monotonic() - started, .01)})
            if f"sha256:{digest.hexdigest()}" != asset["digest"]:
                raise ValueError("L’hash del pacchetto llama.cpp non corrisponde a quello pubblicato.")
            progress({"event": "phase", "phase": "verify"})
            with zipfile.ZipFile(archive) as z:
                for entry in z.infolist():
                    path = PurePosixPath(entry.filename)
                    if path.is_absolute() or ".." in path.parts or ":" in entry.filename or "\\" in entry.filename:
                        raise ValueError("Il pacchetto contiene un percorso non valido.")
                z.extractall(package)
            completed += asset["size"]
        progress({"event": "phase", "phase": "test"})
        binaries = list(package.rglob("llama-server.exe"))
        build = int(offer["version"][1:])
        if len(binaries) != 1 or _llama_version(str(binaries[0])) != build:
            raise ValueError("La nuova build di llama.cpp non ha superato la verifica di avvio.")
        if find_llama_server() != offer["binary"] or (offer["binary"] and _llama_version(offer["binary"]) >= build):
            raise ValueError("Il binario di llama.cpp è cambiato durante il download.")
        relative = binaries[0].relative_to(package)
        target = parent / offer["version"]
        if target.exists():
            if not (target / relative).is_file() or _llama_version(str(target / relative)) != build:
                raise ValueError("La cartella della nuova build contiene un’installazione incompleta.")
        else:
            package.rename(target)
        save_settings({"engines": {"llamacpp": {"binary": str(target / relative)}}})


def _install_strata(offer: dict, progress) -> None:
    component = offer["component"].split(":", 1)[1]
    if component not in ("engine", "control"):
        args = [offer["family"], offer["variant"]] if "family" in offer else ["", component]
        result = strata.bridge("shape-update", *args, offer["version"], timeout=3600, progress=progress)
        if result["status"] not in ("installed", "updated", "current"):
            raise RuntimeError(result.get("note") or "Strata non ha installato il motore richiesto.")
        return
    binary = find_strata()
    if not binary:
        raise RuntimeError("Strata non è più disponibile al percorso configurato.")
    strata.bridge("component-update", component, offer["version"], timeout=3600, progress=progress)


class Updates:
    def __init__(self) -> None:
        self.offers: dict[str, dict] = {}
        self.errors: dict[str, str] = {}
        self.jobs: dict[str, dict] = {}
        self.checked = -float("inf")
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None

    async def status(self, refresh: bool = False) -> dict:
        async with self.lock:
            if (refresh or time.monotonic() - self.checked >= 600) and self.task is None:
                results = await asyncio.gather(asyncio.to_thread(_llama_offer), asyncio.to_thread(_strata_offers),
                                               return_exceptions=True)
                self.offers.clear()
                self.errors.clear()
                for name, result in zip(("llamacpp", "strata"), results):
                    if isinstance(result, Exception):
                        self.errors[name] = str(result)
                    else:
                        self.offers.update((offer["component"], offer) for offer in result)
                self.checked = time.monotonic()
            return {"offers": [public_offer(offer) for offer in self.offers.values()],
                    "errors": self.errors.copy(), "jobs": self.jobs.copy()}

    async def auto_install_llama(self) -> None:
        """Su un PC senza llama.cpp Lumen scarica da sé la build adatta all'hardware (gli altri engine no:
        quelli li installa l'utente). Senza rete o con un errore resta l'offerta, da riprovare a mano."""
        if await asyncio.to_thread(find_llama_server):
            return
        await self.status(refresh=True)
        offer = self.offers.get("llamacpp")
        if offer and not offer.get("current"):
            try:
                await self.start("llamacpp", offer["version"])
            except (EngineBusy, ValueError):
                pass

    async def start(self, component: str, version: str, family: str = "", variant: str = "") -> dict:
        jobs = await self.start_batch([{"component": component, "version": version, "family": family, "variant": variant}])
        return jobs[component]

    async def start_batch(self, requested: list[dict]) -> dict:
        async with self.lock:
            if self.task is not None:
                raise EngineBusy("Un aggiornamento è già in corso.")
            if not requested:
                raise ValueError("Seleziona almeno un componente.")
            selected = {}
            for item in requested:
                component, version = item.get("component"), item.get("version")
                family, variant = item.get("family"), item.get("variant")
                offer = self.offers.get(component)
                if family and variant and component.startswith("strata:"):
                    offer = await asyncio.to_thread(shape_offer, family, variant)
                if not offer or (offer["component"], offer["version"]) != (component, version):
                    raise ValueError("La versione offerta è cambiata. Verifica gli aggiornamenti.")
                selected[component] = offer
            batch_id = time.time_ns()
            self.jobs = {
                component: {"status": "queued", "phase": "", "done": 0, "total": offer.get("bytes", 0),
                            "title": offer["title"], "version": offer["version"], "id": str(batch_id)}
                for component, offer in selected.items()
            }
            self.task = asyncio.create_task(self._run(selected))
            return {key: job.copy() for key, job in self.jobs.items()}

    @staticmethod
    def _progress(job: dict, event: dict) -> None:
        phase = event.get("phase")
        if phase in ("download", "verify", "test", "switch", "install", "stage"):
            job["phase"] = phase
        if event.get("event") == "progress":
            job.update(done=event["done"], total=event["total"], speed=event.get("bytes_per_second", 0))

    async def _run(self, selected: dict[str, dict]) -> None:
        loop = asyncio.get_running_loop()
        try:
            for component, offer in selected.items():
                job = self.jobs[component]
                job.update(status="running", phase="prepare")
                try:
                    if component.startswith("strata:"):
                        async with manager._access:
                            state = manager.status()
                            if state.get("engine") == "strata" and state["status"] in ("starting", "ready"):
                                raise EngineBusy("Arresta il modello Strata prima di aggiornare questo componente.")
                            manager.strata_updating = True
                    installer = _install_llama if component == "llamacpp" else _install_strata
                    def progress(event, job=job):
                        loop.call_soon_threadsafe(self._progress, job, event)
                    await asyncio.to_thread(installer, offer, progress)
                    job.update(status="done", done=job["total"])
                except Exception as exc:
                    job.update(status="error", error=str(exc))
                finally:
                    manager.strata_updating = False
        finally:
            self.checked = -float("inf")
            self.task = None


def public_offer(offer: dict) -> dict:
    return {k: v for k, v in offer.items() if k not in ("assets", "binary")}


updates = Updates()
