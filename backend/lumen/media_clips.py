"""Preparazione di clip audio e video locali per EmbeddingGemma 2."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import shutil
import subprocess
import tempfile
import wave
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Literal

from .config import CREATE_NO_WINDOW, DATA_DIR, ROOT

AUDIO_EXT = {".wav", ".mp3", ".flac", ".m4a", ".ogg"}
VIDEO_EXT = {".mp4", ".webm"}
MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4",
        ".ogg": "audio/ogg", ".mp4": "video/mp4", ".webm": "video/webm"}
FORMAT = {".wav": "wav", ".mp3": "mp3", ".flac": "flac", ".m4a": "mov", ".ogg": "ogg", ".mp4": "mov",
          ".webm": "matroska"}
VIDEO_FPS = "0.5"
MAX_REFERENCE_BYTES = 64 * 1024 * 1024
MAX_DURATION_MS = 6 * 3600 * 1000
VIDEO_WINDOW_MS = 12_000
AUDIO_WINDOW_MS = 20_000
ReferenceTrack = Literal["visual", "soundtrack"]


def binaries() -> tuple[str, str] | None:
    suffix = ".exe" if os.name == "nt" else ""
    for data in dict.fromkeys((DATA_DIR, ROOT / "data")):
        root = data / "engines" / "ffmpeg"
        for folder in (root, *sorted(root.glob("*/bin"), reverse=True)):
            encoder, probe = (folder / f"{name}{suffix}" for name in ("ffmpeg", "ffprobe"))
            if encoder.is_file() and probe.is_file():
                return str(encoder), str(probe)
    encoder, probe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    return (encoder, probe) if encoder and probe else None


def _binaries() -> tuple[str, str]:
    result = binaries()
    if result is None:
        raise ValueError("Per elaborare audio e video servono ffmpeg e ffprobe.")
    return result


def _input(path: Path) -> list[str]:
    # Accetta solo il contenitore locale previsto, senza URL o playlist annidate.
    return ["-protocol_whitelist", "file", "-f", FORMAT[path.suffix.lower()], "-i", str(path.resolve())]


def _run(args: list[str], *, timeout: float = 30) -> bytes:
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Tempo esaurito o decodificatore multimediale non disponibile.") from exc
    if result.returncode:
        raise ValueError("Impossibile decodificare il file multimediale.")
    return result.stdout


def _duration_ms(path: Path, *, soundtrack: bool = False) -> int:
    _, probe = _binaries()
    suffix = path.suffix.lower()
    use_audio = soundtrack or suffix in AUDIO_EXT
    streams = _run([probe, "-v", "error", "-select_streams", "a:0" if use_audio else "V:0",
                    "-show_entries", "format=duration:stream=codec_type", "-of", "json", *_input(path)])
    result = json.loads(streams)
    if not result.get("streams"):
        raise ValueError("Il file non contiene una traccia audio leggibile." if use_audio else
                         "Il file non contiene una traccia video leggibile.")
    try:
        duration = float(result["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("Durata multimediale non disponibile.") from exc
    if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION_MS / 1000:
        raise ValueError("I file multimediali devono durare fino a sei ore.")
    return max(1, round(duration * 1000))


def segments(path: Path) -> tuple[str, list[tuple[int, int]]]:
    suffix = path.suffix.lower()
    length = _duration_ms(path)
    window, stride = (VIDEO_WINDOW_MS, 10_000) if suffix in VIDEO_EXT else (AUDIO_WINDOW_MS, 17_000)
    offsets = range(0, max(1, length - window + stride), stride)
    return MIME[suffix], [(start, min(start + window, length)) for start in offsets]


def stamp(path: Path) -> tuple[int, int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=32)
def digest(path: Path, version: tuple) -> str:
    with path.open("rb") as file:
        value = hashlib.file_digest(file, "sha256").hexdigest()
    if stamp(path) != version:
        raise ValueError("Il file multimediale è cambiato durante la lettura.")
    return value


def soundtrack_present(path: Path, expected_hash: str) -> bool:
    _, probe = _binaries()
    version = stamp(path)
    if digest(path, version) != expected_hash:
        raise ValueError("Il video non corrisponde alla versione indicizzata.")
    streams = _run([probe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index",
                    "-of", "json", *_input(path)])
    if stamp(path) != version:
        raise ValueError("Il video è cambiato durante la lettura.")
    return bool(json.loads(streams).get("streams"))


def input_part(path: Path, start_ms: int, end_ms: int, mime: str, expected_hash: str, *,
               soundtrack: bool = False) -> dict:
    encoder, _ = _binaries()
    version = stamp(path)
    if digest(path, version) != expected_hash:
        raise ValueError("Il file multimediale non corrisponde alla versione indicizzata.")
    args = [encoder, "-v", "error", "-nostdin", "-ss", f"{start_ms / 1000:.3f}", *_input(path),
            "-t", f"{(end_ms - start_ms) / 1000:.3f}"]
    if mime.startswith("video/") and not soundtrack:
        payload = _run([*args, "-map", "0:V:0", "-an", "-sn",
                        "-vf", f"fps={VIDEO_FPS}:round=up,scale=320:320:force_original_aspect_ratio=decrease:force_divisible_by=2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-threads", "2",
                        "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"])
        part = {"type": "input_video", "input_video": {"url": "data:video/mp4;base64," +
                                                     base64.b64encode(payload).decode("ascii")}}
    else:
        payload = _run([*args, "-map", "0:a:0", "-vn", "-sn", "-ar", "16000", "-ac", "1",
                        "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"])
        with io.BytesIO() as data:
            with wave.open(data, "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                out.writeframes(payload)
            part = {"type": "input_audio", "input_audio": {"data": base64.b64encode(data.getvalue()).decode("ascii"),
                                                          "format": "wav"}}
    if not payload or stamp(path) != version:
        raise ValueError("Clip multimediale vuota o modificata durante la lettura.")
    return {"content": [part]}


def reference_part(source: BinaryIO, filename: str, start_ms: int, duration_ms: int,
                   track: ReferenceTrack) -> tuple[dict, dict]:
    suffix = Path(filename).suffix.lower()
    if suffix not in MIME:
        raise ValueError("Formato non supportato. Usa WAV, MP3, FLAC, M4A, OGG, MP4 o WebM.")
    video = suffix in VIDEO_EXT
    if track == "soundtrack" and not video:
        raise ValueError("La selezione della traccia è disponibile per i file video.")
    soundtrack = track == "soundtrack"
    window = VIDEO_WINDOW_MS if video and not soundtrack else AUDIO_WINDOW_MS
    if not 0 <= start_ms < MAX_DURATION_MS or not 1000 <= duration_ms <= window:
        raise ValueError(f"Scegli un inizio valido e una durata tra 1 e {window // 1000} secondi.")
    with tempfile.TemporaryDirectory(prefix="lumen-reference-") as directory:
        path = Path(directory) / f"reference{suffix}"
        remaining = MAX_REFERENCE_BYTES
        sha = hashlib.sha256()
        with path.open("wb") as target:
            while chunk := source.read(min(remaining + 1, 1024 * 1024)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Il file di riferimento supera 64 MiB.")
                target.write(chunk)
                sha.update(chunk)
        length = _duration_ms(path, soundtrack=soundtrack)
        if start_ms >= length:
            raise ValueError("L’inizio della clip supera la durata del file.")
        end_ms = min(start_ms + duration_ms, length)
        item = input_part(path, start_ms, end_ms, MIME[suffix], sha.hexdigest(), soundtrack=soundtrack)
    return item, {"start_ms": start_ms, "end_ms": end_ms,
                  "track": track if video else "audio"}


def clock(ms: int) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes:02d}:{seconds:02d}"
