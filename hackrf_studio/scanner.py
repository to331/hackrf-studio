"""Frequency scanner.

Runs on the radio thread (the engine calls `step()` after every block), so it
knows exactly when a retune took effect. Channels that fit in the receiver's
bandwidth are checked together from one spectrum, so a whole service such as
FRS or marine VHF is watched at once without retuning. When a channel is
busy the scanner tunes the listening channel to it, stays while it is
active, then waits `hang_s` seconds and moves on.
"""
from __future__ import annotations

import collections
import math
import threading
import time
from dataclasses import dataclass

import numpy as np

from .dsp import MODES, psd_db


@dataclass
class Channel:
    freq: float          # Hz
    mode: str
    bw: float
    name: str


@dataclass
class Window:
    center: float
    channels: list[Channel]


def plan_windows(channels: list[Channel], fs: float) -> list[Window]:
    """Group channels into receiver tunings that keep each channel clear of the
    band edges and of the HackRF's centre (DC) spike."""
    half = 0.4 * fs
    todo = sorted(channels, key=lambda c: c.freq)
    out: list[Window] = []
    while todo:
        first = todo[0]
        guard = first.bw / 2 + 60e3
        # put the lowest channel near the low edge so the window covers as much as possible
        center = first.freq + half - first.bw / 2
        if center - first.freq < guard:            # very narrow receiver: just offset it
            center = first.freq + guard
        inside, rest = [], []
        for c in todo:
            d = c.freq - center
            if -half + c.bw / 2 <= d <= half - c.bw / 2 and abs(d) >= c.bw / 2 + 60e3:
                inside.append(c)
            else:
                rest.append(c)
        if not inside:                             # can't happen often; take the channel alone
            inside, rest = [first], todo[1:]
            center = first.freq - guard
        out.append(Window(center, inside))
        todo = rest
    return out


class Scanner:
    SETTLE_BLOCKS = 2                              # blocks thrown away after a retune

    def __init__(self, channels: list[Channel], label: str = "", threshold_db: float = 10.0,
                 hang_s: float = 2.0):
        self.channels = channels
        self.label = label
        self.threshold_db = threshold_db
        self.hang_s = hang_s
        self.lockout: set[float] = set()
        self.hold = False                          # stay on the current channel
        self.skip = False                          # leave the current channel now ...
        self.skip_s = 10.0                         # ... and ignore it this long
        self._skipped: dict[float, float] = {}

        self.state = "starting"                    # scanning / listening
        self.windows: list[Window] = []
        self.wi = 0
        self.settle = 0
        self.fs = 0.0
        self.current: Channel | None = None
        self.snr = 0.0
        self.last_active = 0.0
        self.sweeps = 0
        self.hits: collections.deque = collections.deque(maxlen=500)
        self._new_hits: list[dict] = []
        self._hit: dict | None = None
        self._hit_start = 0.0
        self._resume_index = 0
        self.lock = threading.Lock()

    # ---- GUI side -------------------------------------------------------------
    def take_new_hits(self) -> list[dict]:
        with self.lock:
            out, self._new_hits = self._new_hits, []
        return out

    def status(self) -> dict:
        w = self.windows[self.wi] if self.windows and self.wi < len(self.windows) else None
        return {"state": self.state, "current": self.current, "snr": self.snr,
                "windows": len(self.windows), "window": self.wi, "sweeps": self.sweeps,
                "center": w.center if w else None}

    # ---- radio thread ---------------------------------------------------------
    def _nfft(self, fs: float) -> int:
        return int(min(8192, max(512, 2 ** math.ceil(math.log2(fs / 3000.0)))))

    def _levels(self, iq: np.ndarray, fs: float, center: float, chans: list[Channel]) -> list[float]:
        """Level of each channel over the noise floor (dB). A channel that is only the
        edge of a stronger signal next to it counts as quiet."""
        nfft = self._nfft(fs)
        p = psd_db(iq, nfft)
        if p is None:
            return []
        floor = float(np.median(p))
        lin = 10 ** (p / 10)
        df = fs / nfft

        def level(f: float, bw: float) -> float:
            k = (f - center) / df + nfft / 2
            w = max(0.5, 0.3 * bw / df)
            lo, hi = int(max(0, math.floor(k - w))), int(min(nfft, math.floor(k + w) + 1))
            if hi <= lo:
                return -99.0
            return 10 * math.log10(float(np.mean(lin[lo:hi])) + 1e-30) - floor

        out = []
        for c in chans:
            lv = level(c.freq, c.bw)
            if lv > 0:
                side = max(level(c.freq - c.bw, c.bw), level(c.freq + c.bw, c.bw))
                if side > lv + 3:
                    lv = min(lv, 0.0)          # just the skirt of the stronger neighbour
            out.append(lv)
        return out

    def _retune(self, engine, src, center: float):
        src.set_center_freq(center)
        engine._retune_demod()
        self.settle = self.SETTLE_BLOCKS

    def _listen(self, engine, src, c: Channel, snr: float):
        engine.listen_freq = c.freq
        if engine.mode != c.mode or engine.bandwidth != c.bw:
            engine.mode, engine.bandwidth = c.mode, c.bw
            engine._new_demod()
        else:
            engine._retune_demod()
        self.current, self.snr = c, snr
        self.state = "listening"
        self.last_active = self._hit_start = time.monotonic()
        hit = {"time": time.time(), "freq": c.freq, "name": c.name, "mode": c.mode,
               "snr": round(snr, 1), "duration": 0.0}
        self._hit = hit
        with self.lock:
            self.hits.append(hit)
            self._new_hits.append(hit)

    def _next_window(self, engine, src):
        self.wi += 1
        if self.wi >= len(self.windows):
            self.wi = 0
            self.sweeps += 1
        if len(self.windows) > 1:
            self._retune(engine, src, self.windows[self.wi].center)
        self.state = "scanning"

    def step(self, engine, src, iq: np.ndarray) -> None:
        fs = src.sample_rate
        if fs != self.fs or self.state == "starting":
            self.fs = fs
            self.windows = plan_windows(self.channels, fs)
            self.wi = 0
            self.state = "scanning"
            if self.windows:
                self._retune(engine, src, self.windows[0].center)
            return
        if not self.windows:
            return
        if self.settle > 0:
            self.settle -= 1
            return
        win = self.windows[self.wi]
        if self.state == "listening":
            c = self.current
            snr = self._levels(iq, fs, src.center_freq, [c])
            now = time.monotonic()
            if snr:
                self.snr = snr[0]
                if snr[0] > self.threshold_db - 4.0:
                    self.last_active = now
            if self._hit is not None:
                self._hit["duration"] = round(self.last_active - self._hit_start, 1)
            done = self.skip or (not self.hold and now - self.last_active > self.hang_s)
            if self.skip:
                self.skip = False
                self._skipped[c.freq] = now + self.skip_s
            if done:
                self.current = None
                self._hit = None
                # finish this window's other channels before moving on
                self.state = "scanning"
                self._resume_index = win.channels.index(c) + 1 if c in win.channels else 0
            return
        now = time.monotonic()
        start, self._resume_index = self._resume_index, 0
        chans = [c for k, c in enumerate(win.channels) if k >= start and c.freq not in self.lockout
                 and self._skipped.get(c.freq, 0) < now]
        if chans:
            levels = self._levels(iq, fs, src.center_freq, chans)
            busy = [(lv, i) for i, lv in enumerate(levels) if lv > self.threshold_db]
            if busy:
                lv, i = max(busy)                  # the strongest busy channel
                self._listen(engine, src, chans[i], lv)
                return
        self._next_window(engine, src)


def channels_from_presets(presets, default_bw: dict | None = None) -> list[Channel]:
    """Scanner channels from catalog presets (ranges expand to every step)."""
    out = []
    for p in presets:
        if p.mode not in MODES:
            continue
        bw = p.bw or (default_bw or {}).get(p.mode) or MODES[p.mode][1]
        if p.is_range:
            name = p.name.split(" (")[0]
            for f in p.channels():
                out.append(Channel(f, p.mode, bw, name))
        else:
            out.append(Channel(p.freq, p.mode, bw, p.name))
    # drop duplicates (the same frequency listed twice)
    seen, uniq = set(), []
    for c in out:
        key = round(c.freq)
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq
