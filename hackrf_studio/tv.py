"""Digital TV (ATSC 1.0, North America): channel plan and the GNU Radio receiver process.

HackRF Studio doesn't demodulate 8VSB itself: GNU Radio's gr-dtv does, in the library's
atsc_receiver.grc flowgraph, run headless from radioconda.  It sends the MPEG transport
stream to udp://127.0.0.1:1234 and the Digital TV tab plays it with Qt Multimedia (its
bundled LGPL FFmpeg decodes MPEG-2 video and AC-3 audio; both patents have expired).
Free over-the-air ATSC 1.0 only. ATSC 3.0 (HEVC / AC-4, often encrypted) is not supported.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

UDP_PORT = 1234
STREAM_URL = f"udp://127.0.0.1:{UDP_PORT}"
FLOWGRAPH = os.path.join("02_radio_receivers", "atsc_receiver.grc")


def channel_low_edge(rf: int) -> float:
    """US RF channel -> lower edge in Hz (VHF-lo 2-6, VHF-hi 7-13, UHF 14-36 after the repack)."""
    if 2 <= rf <= 4:
        return (54 + 6 * (rf - 2)) * 1e6
    if 5 <= rf <= 6:
        return (76 + 6 * (rf - 5)) * 1e6
    if 7 <= rf <= 13:
        return (174 + 6 * (rf - 7)) * 1e6
    if 14 <= rf <= 36:
        return (470 + 6 * (rf - 14)) * 1e6
    raise ValueError(f"RF channel {rf} is not a US TV channel (2-36)")


def channel_center(rf: int) -> float:
    return channel_low_edge(rf) + 3e6


def pilot(rf: int) -> float:
    """The ATSC pilot carrier, 309.44 kHz above the lower edge: the easy thing to spot."""
    return channel_low_edge(rf) + 309.440559e3


CHANNELS = list(range(2, 37))


def flowgraph_path() -> str | None:
    from . import grc
    for base in (grc.user_folder(), grc.BUNDLED):
        p = os.path.join(base, FLOWGRAPH)
        if os.path.exists(p):
            return p
    return None


def tools(companion: str) -> tuple[str | None, str | None]:
    """python and grcc from the same install as gnuradio-companion."""
    d = os.path.dirname(companion)
    roots = [d, os.path.dirname(d), os.path.dirname(os.path.dirname(d))]
    py = grcc = None
    for r in roots:
        for cand in ("python.exe", "python3", "python", os.path.join("bin", "python3")):
            p = os.path.join(r, cand)
            if py is None and os.path.isfile(p):
                py = p
        for cand in ("grcc.exe", "grcc", os.path.join("Scripts", "grcc.exe"), os.path.join("bin", "grcc")):
            p = os.path.join(r, cand)
            if grcc is None and os.path.isfile(p):
                grcc = p
    return py or shutil.which("python3"), grcc or shutil.which("grcc")


def receiver_command(companion: str, freq: float, gains=(0, 32, 24)) -> tuple[list[list[str]], str]:
    """Commands to compile and run the ATSC flowgraph, and the folder to run them in.
    gains = (rf, if, bb): any rf gain above 0 turns the HackRF amp (+14 dB) on."""
    from . import grc
    fg = flowgraph_path()
    if fg is None:
        raise FileNotFoundError("The GNU Radio library has no atsc_receiver.grc yet.")
    py, grcc = tools(companion)
    if not py or not grcc:
        raise FileNotFoundError("Couldn't find GNU Radio's python and grcc next to gnuradio-companion.")
    work = os.path.join(grc.user_folder(), "_run")
    os.makedirs(work, exist_ok=True)
    name = os.path.splitext(os.path.basename(fg))[0]
    rf, if_, bb = gains
    return ([[grcc, "-o", work, fg],
             [py, "-u", os.path.join(work, name + ".py"), "--freq", f"{freq:.0f}",
              "--rf-gain", str(rf), "--if-gain", str(if_), "--bb-gain", str(bb)]], work)


def run_hidden(cmd: list[str], **kw) -> subprocess.Popen:
    if sys.platform == "win32":
        kw.setdefault("creationflags", 0x08000000)            # CREATE_NO_WINDOW
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)
