"""Which edition is running: the standard one, or the GPU edition that installs beside it.

The GPU edition is the same app with NVIDIA CUDA (CuPy) bundled. It has its own
folder, .exe name, shortcuts, settings and update download, so both can be
installed side by side and compared. Your frequency list, recordings and logs are
shared between them.

The edition is set by `edition.txt` next to the bundled app (written by the GPU
build), or by the environment variable HACKRF_STUDIO_EDITION=gpu for a source run.
"""
from __future__ import annotations

import os
import sys


def _detect() -> str:
    env = os.environ.get("HACKRF_STUDIO_EDITION", "").strip().lower()
    if env:
        return "gpu" if env == "gpu" else "standard"
    for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(os.path.abspath(sys.executable))):
        if base:
            try:
                with open(os.path.join(base, "edition.txt"), encoding="utf-8") as f:
                    return "gpu" if f.read().strip().lower() == "gpu" else "standard"
            except OSError:
                pass
    return "standard"


EDITION = _detect()
IS_GPU = EDITION == "gpu"

APP_NAME = "HackRF Studio GPU" if IS_GPU else "HackRF Studio"
EXE_NAME = APP_NAME + ".exe"
ASSET_NAME = "HackRF-Studio-GPU-Windows.zip" if IS_GPU else "HackRF-Studio-Windows.zip"
SETTINGS_APP = "HackRFStudioGPU" if IS_GPU else "HackRFStudio"


def settings():
    """QSettings for this edition. The GPU edition starts from a copy of the standard
    edition's settings the first time it runs, so it opens set up the same way."""
    from PySide6 import QtCore
    s = QtCore.QSettings("HackRFStudio", SETTINGS_APP)
    if IS_GPU and not s.value("edition_seeded", False, type=bool):
        old = QtCore.QSettings("HackRFStudio", "HackRFStudio")
        for k in old.allKeys():
            if k not in ("window_state", "geometry"):
                s.setValue(k, old.value(k))
        s.setValue("edition_seeded", True)
        s.sync()
    return s


def create_shortcuts(exe: str | None = None) -> str:
    """Windows: Desktop and Start menu shortcuts named after this edition. Returns a message."""
    if os.name != "nt":
        return "Shortcuts are only made on Windows."
    import subprocess
    exe = (exe or sys.executable).replace("'", "''")
    ps = (
        "$s=New-Object -ComObject WScript.Shell;"
        "foreach($d in @([Environment]::GetFolderPath('Desktop'),"
        "(Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs'))){"
        f"$l=$s.CreateShortcut((Join-Path $d '{APP_NAME}.lnk'));"
        f"$l.TargetPath='{exe}';$l.WorkingDirectory='{os.path.dirname(exe)}';"
        f"$l.IconLocation='{exe},0';$l.Description='{APP_NAME} (receive only)';$l.Save()}}"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, text=True, errors="replace", timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        return f"Couldn't make the shortcuts: {(r.stderr or r.stdout).strip()[:300]}"
    return f"Added \"{APP_NAME}\" to the Desktop and the Start menu."
