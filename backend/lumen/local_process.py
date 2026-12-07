"""Ciclo di vita dei motori locali avviati da un'operazione cancellabile."""
from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import CREATE_NO_WINDOW
from .engines import engine_env


@contextmanager
def worker_process(command: list[str], directory: Path, log: Path,
                   cancelled: Callable[[], bool] | None) -> Iterator[subprocess.Popen]:
    if cancelled and cancelled():
        raise InterruptedError("Operazione interrotta.")
    with log.open("wb") as file:
        proc = subprocess.Popen(command, cwd=directory, env=engine_env(command[0]), stdin=subprocess.DEVNULL,
                                stdout=file, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(.15) and proc.poll() is None:
            if cancelled and cancelled():
                proc.terminate()
                return

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    try:
        yield proc
    finally:
        stop.set()
        watcher.join()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
