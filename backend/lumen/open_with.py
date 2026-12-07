"""Apre la cartella di lavoro di una chat in un editor o in un terminale installato sul PC."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

LOCAL = Path(os.environ.get("LOCALAPPDATA", ""))
PROGRAMS = [Path(os.environ.get(k, "")) for k in ("ProgramFiles", "ProgramFiles(x86)")]

# id → (nome, eseguibili da cercare nel PATH, percorsi tipici)
APPS: dict[str, tuple[str, tuple[str, ...], tuple[Path, ...]]] = {
    "vscode": ("Visual Studio Code", ("code.cmd", "code"),
               (LOCAL / "Programs/Microsoft VS Code/Code.exe", *(p / "Microsoft VS Code/Code.exe" for p in PROGRAMS))),
    "cursor": ("Cursor", ("cursor.cmd", "cursor"), (LOCAL / "Programs/cursor/Cursor.exe",)),
    "windsurf": ("Windsurf", ("windsurf.cmd", "windsurf"), (LOCAL / "Programs/Windsurf/Windsurf.exe",)),
    "terminal": ("Terminale", ("wt.exe",), (LOCAL / "Microsoft/WindowsApps/wt.exe",)),
}


def _find(app: str) -> str | None:
    _, names, paths = APPS[app]
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return next((str(p) for p in paths if str(p) and p.is_file()), None)


def available() -> list[dict]:
    out = [{"id": "explorer", "name": "Esplora file"}]
    for app, (name, _, _) in APPS.items():
        if _find(app):
            out.append({"id": app, "name": name})
    if not any(item["id"] == "terminal" for item in out):
        out.append({"id": "terminal", "name": "PowerShell"})
    return out


def open_folder(app: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if app == "explorer":
        os.startfile(str(folder))  # noqa: S606
        return
    if app not in APPS:
        raise ValueError("Applicazione non supportata.")
    binary = _find(app)
    if app == "terminal":
        if binary:
            subprocess.Popen([binary, "-d", str(folder)])
        else:
            subprocess.Popen(["powershell.exe", "-NoExit", "-Command", "Set-Location -LiteralPath $args[0]", str(folder)],
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    if not binary:
        raise ValueError(f"{APPS[app][0]} non è installato.")
    flags = subprocess.CREATE_NO_WINDOW if binary.lower().endswith(".cmd") else 0
    subprocess.Popen([binary, str(folder)], creationflags=flags)
