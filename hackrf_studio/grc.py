"""GNU Radio menu: open the bundled HackRF flowgraph library in GNU Radio Companion.

The app lets go of the HackRF first (only one program can use it at a time). GNU Radio
itself is not bundled: on Windows it comes from radioconda, found here in the usual
install places, on PATH, or wherever the user pointed Settings at.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLED = os.path.join(HERE, "gnuradio")


def user_folder() -> str:
    return os.path.join(os.path.expanduser("~"), "Documents", "HackRF Studio", "GNU Radio")


def _field(text: str, name: str) -> str:
    m = re.search(rf"^\s+{name}:\s*(.+)$", text, re.M)
    return m.group(1).strip().strip("'\"") if m else ""


def flowgraph_info(path: str) -> dict:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(4000)
    except OSError:
        head = ""
    name = os.path.splitext(os.path.basename(path))[0]
    return {"path": path, "title": _field(head, "title") or name.replace("_", " ").capitalize(),
            "description": _field(head, "description"), "bundled": os.path.dirname(path) == BUNDLED}


def library(extra: list[str] | None = None) -> list[dict]:
    """Bundled flowgraphs, then the user's own (Documents\\HackRF Studio\\GNU Radio), by title."""
    out = []
    for folder in [BUNDLED, user_folder()] + list(extra or []):
        if os.path.isdir(folder):
            files = sorted(glob.glob(os.path.join(folder, "**", "*.grc"), recursive=True))
            out += sorted((flowgraph_info(p) for p in files), key=lambda d: d["title"].lower())
    return out


def candidates() -> list[str]:
    """Where gnuradio-companion usually is."""
    names = ["gnuradio-companion.exe", "gnuradio-companion.bat", "gnuradio-companion.cmd", "gnuradio-companion"]
    roots = []
    if sys.platform == "win32":
        for base in (os.path.expanduser("~"), os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramData", ""),
                     os.environ.get("ProgramFiles", ""), "C:\\"):
            if base:
                for d in ("radioconda", "miniforge3", "Miniforge3", "mambaforge", "GNURadio-3.10", "gnuradio"):
                    roots += [os.path.join(base, d, "Scripts"), os.path.join(base, d, "Library", "bin"),
                              os.path.join(base, d, "bin")]
    else:
        roots += [os.path.expanduser("~/radioconda/bin"), "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"]
    return [os.path.join(r, n) for r in roots for n in names]


def find_companion(configured: str = "") -> str | None:
    if configured and os.path.isfile(configured):
        return configured
    for n in ("gnuradio-companion", "gnuradio-companion.exe"):
        p = shutil.which(n)
        if p:
            return p
    return next((c for c in candidates() if os.path.isfile(c)), None)


def launch(companion: str, flowgraph: str | None = None) -> subprocess.Popen:
    """Open GRC (optionally with a flowgraph).  A copy of a bundled flowgraph is opened from the
    user's folder so edits and GRC's generated .py files don't land inside the app."""
    args = [companion]
    if flowgraph:
        if os.path.dirname(flowgraph) == BUNDLED:
            os.makedirs(user_folder(), exist_ok=True)
            dst = os.path.join(user_folder(), os.path.basename(flowgraph))
            if not os.path.exists(dst):
                shutil.copy2(flowgraph, dst)
            flowgraph = dst
        args.append(flowgraph)
    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200          # DETACHED_PROCESS | NEW_PROCESS_GROUP
    if companion.lower().endswith((".bat", ".cmd")):
        args = ["cmd", "/c"] + args
    return subprocess.Popen(args, cwd=os.path.dirname(flowgraph) if flowgraph else None, **kw)
