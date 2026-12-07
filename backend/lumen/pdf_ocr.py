"""Riconoscimento locale del testo con il motore OCR di Windows."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from threading import BoundedSemaphore

from .config import CREATE_NO_WINDOW, WINDOWS_POWERSHELL

log = logging.getLogger(__name__)
_slots = BoundedSemaphore(2)
_script = Path(__file__).with_suffix(".ps1")


def recognize(path: Path, pages: list[int], *, cancelled: Callable[[], bool] | None = None) -> dict[int, str]:
    if not pages or os.name != "nt":
        return {}
    cmd = [str(WINDOWS_POWERSHELL), "-NoProfile", "-NonInteractive", "-File", str(_script), "-PdfPath", str(path.resolve())]
    if cancelled is None:
        _slots.acquire()
    else:
        while not _slots.acquire(timeout=0.25):
            if cancelled():
                raise InterruptedError("Lettura del PDF interrotta.")
    try:
        timeout = min(1800, 30 + 2 * len(pages))
        if cancelled is None:
            result = subprocess.run(cmd, input=json.dumps(pages).encode(), capture_output=True,
                                    timeout=timeout, creationflags=CREATE_NO_WINDOW)
            output = result.stdout
        else:
            output = _run_cancellable(cmd, pages, timeout, cancelled)
    except subprocess.TimeoutExpired as e:
        output = e.stdout or b""
        log.warning("Tempo esaurito durante l’OCR PDF.")
    except InterruptedError:
        raise
    except OSError:
        log.warning("Impossibile avviare l’OCR di Windows.")
        return {}
    finally:
        _slots.release()
    requested = set(pages)
    recognized: dict[int, str] = {}
    for line in output.decode("utf-8", errors="replace").split("\n"):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        number, text = item.get("page"), item.get("text")
        if type(number) is int and number in requested and isinstance(text, str):
            recognized[number] = text.strip()
    return recognized


def _run_cancellable(cmd: list[str], pages: list[int], timeout: int, cancelled: Callable[[], bool]) -> bytes:
    if cancelled():
        raise InterruptedError("Lettura del PDF interrotta.")
    deadline = time.monotonic() + timeout
    payload = json.dumps(pages).encode()
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=CREATE_NO_WINDOW) as proc:
        try:
            while True:
                try:
                    return proc.communicate(payload, timeout=0.25)[0]
                except subprocess.TimeoutExpired:
                    payload = None
                    if cancelled():
                        raise InterruptedError("Lettura del PDF interrotta.")
                    if time.monotonic() >= deadline:
                        raise
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
