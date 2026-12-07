"""Generazione locale di PNG con un bundle Qwen Image 2.1 già presente."""
from __future__ import annotations

import re
import secrets
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import models_hub
from .config import find_image_cli, load_settings
from .local_process import worker_process

TIMEOUT = 900
DEFAULT_STEPS = 20
_slot = threading.Lock()
_encoder = re.compile(r"qwen[-_]image[-_]2[._-]1.*text[-_ ]?encoder|qwen3[-_]vl[-_]8b[-_]instruct", re.I)
_vae = re.compile(r"qwen[-_]image[-_]2[._-]1.*vae", re.I)


class GenerationError(ValueError):
    pass


class ImageRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    prompt: str = Field(min_length=1, max_length=4000)
    model_id: str | None = None
    width: int = Field(default=512, ge=256, le=1024)
    height: int = Field(default=512, ge=256, le=1024)
    steps: int = Field(default=DEFAULT_STEPS, ge=4, le=50)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)

    @field_validator("width", "height")
    @classmethod
    def latent_size(cls, size: int) -> int:
        if size % 64:
            raise ValueError("Le dimensioni devono essere multipli di 64 pixel.")
        return size


@dataclass(frozen=True)
class GeneratedImage:
    data: bytes
    seed: int
    width: int
    height: int
    model: str


def _components() -> dict[str, Path]:
    encoders, vaes = [], []
    for folder in load_settings()["model_dirs"]:
        root = Path(folder)
        if not root.is_dir():
            continue
        for pattern in ("*.safetensors", "*.gguf"):
            for path in root.rglob(pattern):
                if ".staging" in path.parts or path.suffix.lower() not in (".safetensors", ".gguf"):
                    continue
                if _encoder.search(path.stem) and "mmproj" not in path.stem.lower():
                    encoders.append(path)
                elif (_vae.search(path.stem) or (path.name == "diffusion_pytorch_model.safetensors"
                      and path.parent.name == "vae"
                      and any(part.lower().endswith("--qwen-image-2.1") for part in path.parts))):
                    vaes.append(path)
    components = {}
    for name, candidates in (("encoder", encoders), ("vae", vaes)):
        existing = []
        for path in candidates:
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > 0 and path.is_file():
                existing.append((size, str(path).lower(), path))
        if existing:
            components[name] = min(existing)[-1]
    return components


def describe_models(models: list[dict]) -> None:
    images = [model for model in models if model.get("kind") == "image"]
    if not images:
        return
    components = _components()
    engine = find_image_cli()
    for model in images:
        model["image_components"] = {name: path.name for name, path in components.items()}
        model["image_missing"] = [label for key, label in (("encoder", "Encoder di testo"), ("vae", "VAE"))
                                  if key not in components]
        if not engine:
            model["image_missing"].append("stable-diffusion.cpp")
        model["image_available"] = not (model["image_missing"] or model.get("load_error"))


def generate(request: ImageRequest, *, cancelled: Callable[[], bool] | None = None) -> GeneratedImage:
    def check_cancelled() -> None:
        if cancelled and cancelled():
            raise InterruptedError("Generazione interrotta.")

    check_cancelled()
    binary = find_image_cli()
    if not binary:
        raise GenerationError("Installa stable-diffusion.cpp per generare immagini in locale.")
    models = models_hub.scan_local(aliases=bool(request.model_id))
    model = next((item for item in models if item.get("kind") == "image" and not item.get("load_error")
                  and (request.model_id is None or item["id"] == request.model_id)), None)
    if not model:
        raise GenerationError("Qwen Image 2.1 non è disponibile nel catalogo locale.")
    components = _components()
    if "encoder" not in components or "vae" not in components:
        raise GenerationError("Per Qwen Image 2.1 servono anche il suo encoder di testo e il VAE.")
    seed = request.seed if request.seed is not None else secrets.randbelow(2**31)
    while not _slot.acquire(timeout=.15):
        check_cancelled()
    try:
        with tempfile.TemporaryDirectory(prefix="lumen-image-") as temp:
            root = Path(temp)
            output, log = root / "immagine.png", root / "motore.log"
            command = [binary, "--diffusion-model", str(Path(model["path"]).absolute()),
                       "--llm", str(components["encoder"].absolute()), "--vae", str(components["vae"].absolute()),
                       "--offload-to-cpu", "--mmap", "--backend", "te=cpu,vae=cpu", "--flash-attn", "off,diffusion=on",
                       "--vae-tiling", "--width", str(request.width), "--height", str(request.height),
                       "--steps", str(request.steps), "--cfg-scale", "6", "--sampling-method", "euler", "--seed", str(seed),
                       "--threads", "6", "--prompt", request.prompt, "--output", str(output)]
            with worker_process(command, root, log, cancelled) as process:
                try:
                    status = process.wait(TIMEOUT)
                except subprocess.TimeoutExpired as error:
                    raise GenerationError("Tempo esaurito durante la generazione.") from error
            check_cancelled()
            if status or not output.is_file():
                tail = log.read_text(encoding="utf-8", errors="replace")[-2600:]
                if re.search(r"out of memory|allocat.{0,30}fail|cuda error.*memory", tail, re.I):
                    raise GenerationError("Memoria insufficiente durante la generazione. Prova con dimensioni più piccole.")
                errors = [line.strip() for line in tail.splitlines() if "[E]" in line or "error" in line.lower()]
                reason = " " + errors[-1][:220] if errors else ""
                raise GenerationError(f"Il motore locale non ha generato l’immagine.{reason}")
            try:
                with Image.open(output) as image:
                    if image.format != "PNG" or image.size != (request.width, request.height):
                        raise GenerationError("Il motore ha prodotto un’immagine con dimensioni o formato inattesi.")
                    image.verify()
            except (UnidentifiedImageError, OSError, SyntaxError) as error:
                raise GenerationError("Il PNG generato non è leggibile.") from error
            return GeneratedImage(output.read_bytes(), seed, request.width, request.height, model["name"])
    finally:
        _slot.release()
