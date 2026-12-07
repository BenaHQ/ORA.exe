"""Trascrizione locale con il server audio.cpp installato sul computer."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import httpx

from . import models_hub
from .config import WINDOWS_POWERSHELL, find_audio_server
from .local_process import worker_process

AUDIO_EXT = frozenset({".wav", ".mp3", ".flac", ".m4a", ".aac", ".wma"})
PCM_RATE = 16000
_slot = threading.Lock()


class TranscriptionError(ValueError):
    pass


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str
    speaker: str | None

    @staticmethod
    def clock(seconds: float) -> str:
        minutes, remaining = divmod(seconds, 60)
        return f"{int(minutes):02d}:{remaining:05.2f}"

    def render(self) -> str:
        speaker = f" · {self.speaker}" if self.speaker else ""
        return f"[{self.clock(self.start)}–{self.clock(self.end)}{speaker}] {self.text}"


@dataclass(frozen=True)
class Transcript:
    model: str
    text: str
    segments: list[Segment]

    def render(self) -> str:
        return "\n".join(segment.render() for segment in self.segments) or self.text


def _read_result(payload: dict, model: str) -> Transcript:
    segments = []
    rate = payload.get("sample_rate") or PCM_RATE
    if not isinstance(rate, int) or rate <= 0:
        rate = PCM_RATE
    for item in payload.get("speaker_turns") or payload.get("segments") or []:
        if not isinstance(item, dict):
            continue
        begin, end, text = item.get("start_sample"), item.get("end_sample"), item.get("text")
        if not (type(begin) is int and type(end) is int and 0 <= begin <= end and isinstance(text, str) and text.strip()):
            continue
        speaker = item.get("speaker_id")
        segments.append(Segment(begin / rate, end / rate, text.strip(), speaker if isinstance(speaker, str) else None))
    raw = payload.get("text")
    text = " ".join(segment.text for segment in segments) if segments else raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise TranscriptionError("Il modello non ha rilevato parlato nel file audio.")
    return Transcript(model, text, segments)


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled and cancelled():
        raise InterruptedError("Trascrizione interrotta.")


def _is_pcm(path: Path) -> bool:
    try:
        with wave.open(str(path), "rb") as wav:
            return (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (PCM_RATE, 1, 2)
    except (OSError, EOFError, wave.Error):
        return False


def _prepare_audio(source: BinaryIO, suffix: str, folder: Path, cancelled: Callable[[], bool] | None) -> Path:
    original = folder / ("audio" + suffix)
    with original.open("wb") as file:
        while block := source.read(1024 * 1024):
            _check_cancelled(cancelled)
            file.write(block)
    if suffix == ".wav" and _is_pcm(original):
        return original
    if os.name != "nt":
        raise TranscriptionError("Per questo sistema usa audio WAV PCM mono a 16 kHz.")
    normalized = folder / "pcm.wav"
    normalized.touch()
    script = Path(__file__).with_name("audio_normalize.ps1")
    command = [str(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-File", str(script),
               "-SourcePath", str(original), "-TargetPath", str(normalized)]
    with worker_process(command, folder, folder / "conversion.log", cancelled) as proc:
        try:
            status = proc.wait(180)
        except subprocess.TimeoutExpired as error:
            raise TranscriptionError("Tempo esaurito durante la conversione audio.") from error
    _check_cancelled(cancelled)
    if status or not _is_pcm(normalized):
        raise TranscriptionError("Windows non ha potuto decodificare il file. Prova con un WAV PCM mono a 16 kHz.")
    return normalized


def _request(binary: str, model: dict, audio: Path, folder: Path,
             cancelled: Callable[[], bool] | None) -> Transcript:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    model_key = "lumen-asr-" + uuid.uuid4().hex
    config = folder / "audio-server.json"
    config.write_text(json.dumps({
        "host": "127.0.0.1", "port": port, "backend": "cpu", "threads": min(os.cpu_count() or 2, 6),
        "lazy_load": True, "max_loaded_models": 1,
        "models": [{"id": model_key, "family": model["meta"]["audio_family"], "path": str(Path(model["path"]).resolve()),
                    "task": "asr", "mode": "offline"}],
    }), encoding="utf-8")
    command = [binary, "--config", str(config), "--no-ui"]
    try:
        with (worker_process(command, Path(binary).parent, folder / "audio-server.log", cancelled) as proc,
              httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=httpx.Timeout(15, read=900),
                           trust_env=False) as client):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                _check_cancelled(cancelled)
                if proc.poll() is not None:
                    raise TranscriptionError("audio.cpp si è chiuso all’avvio. Controlla l’installazione del motore audio.")
                try:
                    ready = client.get("/v1/models", timeout=.8)
                except httpx.TransportError:
                    time.sleep(.15)
                    continue
                if ready.is_success and any(row.get("id") == model_key for row in ready.json().get("data", [])):
                    break
                time.sleep(.15)
            else:
                raise TranscriptionError("Il motore audio locale non è pronto.")

            with audio.open("rb") as clip:
                answer = client.post("/v1/audio/transcriptions/details", data={"model": model_key},
                                     files={"file": ("audio.wav", clip, "audio/wav")})
                if answer.status_code == 404:
                    clip.seek(0)
                    answer = client.post("/v1/audio/transcriptions", data={"model": model_key},
                                         files={"file": ("audio.wav", clip, "audio/wav")})
            _check_cancelled(cancelled)
            if not answer.is_success:
                detail = answer.json().get("error", {}).get("message") if "json" in answer.headers.get("content-type", "") else ""
                raise TranscriptionError(f"audio.cpp ha restituito un errore ({answer.status_code}). {detail or ''}".strip())
            return _read_result(answer.json(), model["name"])
    except (httpx.HTTPError, OSError) as error:
        _check_cancelled(cancelled)
        raise TranscriptionError("Connessione con il motore audio locale interrotta.") from error


def transcribe(source: BinaryIO, filename: str, *, model_id: str | None = None,
               cancelled: Callable[[], bool] | None = None) -> Transcript:
    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_EXT:
        raise TranscriptionError("Scegli un file WAV, MP3, FLAC, M4A, AAC o WMA.")
    binary = find_audio_server()
    if not binary:
        raise TranscriptionError("Installa audio.cpp per trascrivere i file audio in locale.")
    models = models_hub.scan_local(aliases=bool(model_id))
    model = next((item for item in models if item["kind"] == "transcription" and not item["load_error"]
                  and (model_id is None or item["id"] == model_id)), None)
    if not model:
        raise TranscriptionError("MOSS Transcribe non è presente nel catalogo locale.")
    while not _slot.acquire(timeout=.15):
        _check_cancelled(cancelled)
    try:
        with tempfile.TemporaryDirectory(prefix="lumen-audio-") as temp:
            folder = Path(temp)
            audio = _prepare_audio(source, suffix, folder, cancelled)
            return _request(binary, model, audio, folder, cancelled)
    except InterruptedError:
        raise
    except OSError as error:
        raise TranscriptionError("Impossibile preparare il file per il motore audio locale.") from error
    finally:
        _slot.release()


def transcribe_file(path: Path, *, cancelled: Callable[[], bool] | None = None) -> Transcript:
    with path.open("rb") as source:
        return transcribe(source, path.name, cancelled=cancelled)
