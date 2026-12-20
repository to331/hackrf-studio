"""Self-update from GitHub Releases.

Each release on https://github.com/to331/hackrf-studio carries a
HackRF-Studio-Windows.zip built by GitHub Actions. The standalone .exe build
downloads it, unpacks it next to itself and restarts. A source install (run
with run_windows.bat) just gets a link to the release page.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass

from . import __version__

REPO = "to331/hackrf-studio"
ASSET_NAME = "HackRF-Studio-Windows.zip"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
USER_AGENT = f"HackRFStudio/{__version__} (+https://github.com/{REPO})"


@dataclass
class Release:
    version: str
    page_url: str
    asset_url: str | None
    asset_size: int
    notes: str


def parse_version(v: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", v)[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> str:
    return os.path.dirname(os.path.abspath(sys.executable))


def latest_release(timeout: float = 10.0) -> Release:
    req = urllib.request.Request(API_LATEST, headers={
        "Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    asset = next((a for a in d.get("assets", []) if a.get("name") == ASSET_NAME), None)
    return Release(
        version=str(d.get("tag_name", "0")).lstrip("vV"),
        page_url=d.get("html_url", RELEASES_PAGE),
        asset_url=asset.get("browser_download_url") if asset else None,
        asset_size=int(asset.get("size", 0)) if asset else 0,
        notes=(d.get("body") or "").strip(),
    )


def download(url: str, dest: str, progress=None, cancelled=lambda: False) -> None:
    """Stream `url` to `dest`. progress(done_bytes, total_bytes) is called as it goes."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancelled():
                raise InterruptedError("Download cancelled")
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)


def prepare_update(zip_path: str) -> str:
    """Unpack a downloaded release; returns the folder holding the new app."""
    work = tempfile.mkdtemp(prefix="hackrf_studio_update_")
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(work)
    for root, _dirs, files in os.walk(work):
        if "HackRF Studio.exe" in files:
            return root
    raise RuntimeError("The downloaded update doesn't contain HackRF Studio.exe.")


def launch_installer_and_quit(new_dir: str) -> None:
    """Windows .exe build only: copy `new_dir` over this app once it exits, then restart it."""
    dst = app_dir()
    exe = os.path.join(dst, "HackRF Studio.exe")
    bat = os.path.join(os.path.dirname(new_dir), "apply_update.bat")
    with open(bat, "w", encoding="mbcs" if os.name == "nt" else "utf-8") as f:
        f.write(
            "@echo off\r\n"
            f"set PID={os.getpid()}\r\n"
            ":wait\r\n"
            'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul && (timeout /t 1 /nobreak >nul & goto wait)\r\n'
            # /E copies everything (no deletes in the app folder); retries cover AV scanners
            f'robocopy "{new_dir}" "{dst}" /E /IS /IT /R:10 /W:1 /NFL /NDL /NJH /NJS /NP >nul\r\n'
            f'start "" "{exe}"\r\n'
        )
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True)
