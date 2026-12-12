"""EmbeddingGemma 2 in un processo llama.cpp locale, indipendente dalla chat."""
from __future__ import annotations

import base64
import heapq
import io
import math
import operator
import os
import secrets
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from . import media_clips
from .config import CREATE_NO_WINDOW, DATA_DIR, find_llama_server, load_settings

VECTOR = struct.Struct("<256f")
SIMILARITY_FLOOR = 0.64
SIMILARITY_MARGIN = 0.075
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
IMAGE_MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
QUANTS = ("Q8_0", "BF16", "F16", "UD-Q6_K_XL", "UD-Q5_K_XL", "UD-Q4_K_XL")


class Unavailable(RuntimeError):
    pass


class RejectedMedia(RuntimeError):
    pass


@dataclass(frozen=True)
class Model:
    path: Path
    projector: Path | None
    revision: str


def installed() -> Model | None:
    roots = [DATA_DIR / "models", *(Path(root) for root in load_settings()["model_dirs"])]
    text_only = None
    for root in dict.fromkeys(roots):
        snapshots = root / "models--unsloth--embeddinggemma-2-GGUF" / "snapshots"
        for folder in (root / "embeddinggemma-2", root, *sorted(snapshots.glob("*"), reverse=True)):
            for quant in QUANTS:
                weights = folder / f"embeddinggemma-2-{quant}.gguf"
                try:
                    stamp = weights.stat()
                except OSError:
                    continue
                if not weights.is_file() or stamp.st_size < 1_000_000:
                    continue
                projector = next((p for p in (folder / f"mmproj-{q}.gguf" for q in QUANTS[:3]) if p.is_file()), None)
                revision = f"embeddinggemma-2/v1/{quant}/{stamp.st_size}/{stamp.st_mtime_ns}"
                model = Model(weights, projector, revision)
                if projector is not None:
                    return model
                if text_only is None:
                    text_only = model
                break
    return text_only


def _image_format(image: Image.Image) -> str:
    mime = IMAGE_MIME.get(image.format)
    if not mime or image.width * image.height > MAX_IMAGE_PIXELS or image.n_frames != 1:
        raise ValueError("Carica un’immagine PNG, JPEG o WebP statica da non più di 32 megapixel.")
    return mime


def image_mime(path: Path) -> str:
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("L’immagine supera 32 MiB.")
    try:
        with Image.open(path) as image:
            mime = _image_format(image)
            image.load()
            return mime
    except (OSError, Image.DecompressionBombError) as e:
        raise ValueError("L’immagine non è leggibile.") from e


def image_input(file: bytes) -> dict:
    if len(file) > MAX_IMAGE_BYTES:
        raise ValueError("L’immagine supera 32 MiB.")
    try:
        with Image.open(io.BytesIO(file)) as original:
            _image_format(original)
            image = ImageOps.exif_transpose(original)
            image.thumbnail((768, 768))
            canvas = Image.new("RGB", image.size, "white")
            rgba = image.convert("RGBA")
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            with io.BytesIO() as data:
                canvas.save(data, format="JPEG", quality=90)
                url = "data:image/jpeg;base64," + base64.b64encode(data.getvalue()).decode("ascii")
    except (OSError, Image.DecompressionBombError) as e:
        raise ValueError("L’immagine non è leggibile.") from e
    return {"content": [{"type": "image_url", "image_url": {"url": url}}]}


def text_input(text: str, *, query: bool = False) -> str:
    prefix = "task: search result | query: " if query else "title: none | text: "
    return prefix + text.encode("utf-8")[:4800].decode("utf-8", errors="ignore")


def rank[T](query: bytes, candidates: Iterable[tuple[T, bytes]], limit: int) -> list[tuple[T, float]]:
    vector = VECTOR.unpack(query)
    scored = ((key, sum(map(operator.mul, vector, VECTOR.unpack(other))))
              for key, other in candidates if len(other) == VECTOR.size)
    top = heapq.nlargest(limit, scored, key=lambda match: match[1])
    if not top:
        return []
    floor = max(SIMILARITY_FLOOR, top[0][1] - SIMILARITY_MARGIN)
    return [(key, score) for key, score in top if score >= floor]


def image_revision(model: Model) -> str:
    if model.projector is None:
        return ""
    try:
        stamp = model.projector.stat()
    except OSError:
        return ""
    return f"{model.revision}/{model.projector.name}/{stamp.st_size}/{stamp.st_mtime_ns}"


class LocalEncoder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.client: httpx.Client | None = None
        self.model: Model | None = None
        self.last_use = 0.0
        self.retry_after = 0.0
        self.failed_model: Model | None = None

    def _stop(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None
        process, self.process = self.process, None
        self.model = None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)

    def close(self) -> None:
        with self.lock:
            self._stop()

    def release_idle(self) -> None:
        with self.lock:
            if self.process and time.monotonic() - self.last_use > 90:
                self._stop()

    def _start(self, model: Model) -> None:
        binary = find_llama_server()
        if not binary:
            raise Unavailable("llama.cpp non è installato.")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        key = secrets.token_urlsafe(24)
        # L'encoder non eredita opzioni llama.cpp destinate al modello della chat.
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("LLAMA_ARG_", "MTMD_"))}
        command = [binary, "-m", str(model.path), "--embeddings", "--pooling", "mean",
                   "--host", "127.0.0.1", "--port", str(port), "--api-key", key, "--log-disable",
                   "--device", "none", "-ngl", "0", "-t", "4", "-tb", "4", "-np", "1",
                   "-c", "8192", "-b", "8192", "-ub", "8192", "--no-warmup"]
        if model.projector:
            command += ["--mmproj", str(model.projector), "--no-mmproj-offload"]
            decoder = media_clips.binaries()
            if decoder:
                command += ["--video-fps", media_clips.VIDEO_FPS]
                if Path(decoder[0]).parent == Path(decoder[1]).parent:
                    command += ["--video-ffmpeg-dir", str(Path(decoder[0]).parent)]
        self.process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False,
                                   headers={"Authorization": f"Bearer {key}"}, timeout=18)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline and self.process.poll() is None:
            try:
                if self.client.get("/health", timeout=0.5).status_code == 200 and self.process.poll() is None:
                    self.model = model
                    return
            except httpx.RequestError:
                pass
            time.sleep(0.1)
        raise Unavailable("Avvio di EmbeddingGemma 2 non riuscito.")

    def encode(self, model: Model, inputs: list[str | dict]) -> list[bytes]:
        with self.lock:
            if self.failed_model == model and self.retry_after > time.monotonic():
                raise Unavailable("EmbeddingGemma 2 temporaneamente non disponibile.")
            try:
                if self.model != model or self.process is None or self.process.poll() is not None:
                    self._stop()
                    self._start(model)
                multimodal = any(isinstance(item, dict) for item in inputs)
                response = self.client.post("/v1/embeddings", json={"input": inputs, "encoding_format": "float"},
                                            timeout=36 if multimodal else 18)
                if multimodal and response.status_code in (400, 413, 415, 422):
                    raise RejectedMedia("Il motore non ha accettato il contenuto multimediale.")
                response.raise_for_status()
                items = sorted(response.json()["data"], key=lambda item: item["index"])
                if [item["index"] for item in items] != list(range(len(inputs))):
                    raise ValueError("Risposta embedding incompleta.")
                vectors = []
                for item in items:
                    values = item["embedding"]
                    if len(values) != 768:
                        raise ValueError("Dimensione EmbeddingGemma 2 inattesa.")
                    values = values[:256]
                    norm = math.hypot(*values)
                    if not math.isfinite(norm) or norm == 0:
                        raise ValueError("Vettore embedding non valido.")
                    vectors.append(VECTOR.pack(*(value / norm for value in values)))
                self.last_use = time.monotonic()
                self.failed_model = None
                return vectors
            except (httpx.HTTPError, OSError, TypeError, KeyError, ValueError, Unavailable) as exc:
                self._stop()
                self.failed_model = model
                self.retry_after = time.monotonic() + 12
                raise Unavailable("EmbeddingGemma 2 temporaneamente non disponibile.") from exc


encoder = LocalEncoder()
