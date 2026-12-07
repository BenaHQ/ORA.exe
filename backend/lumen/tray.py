"""Icona nella tray di Windows: il server resta attivo anche a finestra chiusa, da qui si riapre o si esce."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from .config import ROOT


def find_browser() -> str | None:
    pf, pf86, local = os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), os.environ.get("LOCALAPPDATA", "")
    for c in (
        rf"{pf}\Google\Chrome\Application\chrome.exe",
        rf"{local}\Google\Chrome\Application\chrome.exe",
        rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
        rf"{pf}\Microsoft\Edge\Application\msedge.exe",
    ):
        if c and Path(c).is_file():
            return c
    return shutil.which("chrome") or shutil.which("msedge")


def open_window(url: str) -> None:
    """Apre l'app in una finestra senza barre del browser (o nel browser predefinito)."""
    exe = find_browser()
    if exe:
        subprocess.Popen([exe, f"--app={url}", "--window-size=1440,920"])
    else:
        os.startfile(url)  # type: ignore[attr-defined]


class Tray:
    def __init__(self, port: int, on_exit) -> None:
        self.url = f"http://127.0.0.1:{port}"
        self.on_exit = on_exit
        self.model: str | None = None
        self.icon = None

    # -- stato del modello, letto dall'API come farebbe la UI
    def _status(self) -> dict:
        try:
            return httpx.get(f"{self.url}/api/engine/status", timeout=2).json()
        except Exception:
            return {}

    def _poll(self) -> None:
        while self.icon is not None:
            s = self._status()
            name = s.get("model_name") if s.get("status") in ("ready", "starting") else None
            if s.get("status") == "starting" and name:
                name += " (caricamento…)"
            if name != self.model:
                self.model = name
                self.icon.title = f"Lumen Studio · {name}" if name else "Lumen Studio · nessun modello"
                self.icon.update_menu()
            time.sleep(3)

    # -- azioni del menu
    def _open(self, *_):
        open_window(self.url)

    def _unload(self, *_):
        try:
            httpx.post(f"{self.url}/api/engine/unload", timeout=90).raise_for_status()
        except Exception:
            return
        self.model = None
        self.icon.title = "Lumen Studio · nessun modello"
        self.icon.update_menu()

    def _quit(self, *_):
        self.icon.title = "Lumen Studio · chiusura…"
        try:
            httpx.post(f"{self.url}/api/engine/unload", timeout=90)
        except Exception:
            pass
        self.on_exit()
        icon, self.icon = self.icon, None
        icon.stop()

    def run(self) -> None:
        import pystray
        from PIL import Image

        img = Image.open(ROOT / "assets" / "lumen.png")
        M = pystray.MenuItem
        menu = pystray.Menu(
            M("Apri Lumen Studio", self._open, default=True),
            pystray.Menu.SEPARATOR,
            M(lambda _: f"Modello: {self.model}" if self.model else "Nessun modello caricato", None, enabled=False),
            M("Scarica il modello (libera la VRAM)", self._unload, enabled=lambda _: bool(self.model)),
            pystray.Menu.SEPARATOR,
            M("Esci da Lumen Studio", self._quit),
        )
        self.icon = pystray.Icon("LumenStudio", img, "Lumen Studio", menu)
        threading.Thread(target=self._poll, daemon=True).start()
        self.icon.run()
