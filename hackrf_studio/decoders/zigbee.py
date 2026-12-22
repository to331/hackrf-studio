"""IEEE 802.15.4 receiver (2.4 GHz O-QPSK, 250 kb/s): Zigbee, Thread and wireless road sensors.

Wireless vehicle detectors glued into the pavement at some traffic lights, street-light
controllers, and most smart-home sensors share this radio format.  Sixteen channels (11-26)
sit 5 MHz apart from 2405 to 2480 MHz; at 20 Msps four are heard at once and the receiver
steps through four tunings.

It reads frame headers only: channel, network (PAN) number, device addresses, frame type,
whether the content is encrypted, and signal level.  Contents are not decoded, and
encrypted ones never could be.  A frame counts only if its checksum (FCS) is right.

`modulate()` only makes test signals and the simulator's signals; the app never transmits.
"""
from __future__ import annotations

import math
import threading
import time

import numpy as np
from scipy import fft as _fft

from .rxqueue import QueuedReceiver

FS_IN = 20e6
FS = 4e6                      # per channel: 2 samples per chip
SPS = 64                      # samples per 16 us symbol (32 chips)
CHANNELS = {k: 2405e6 + 5e6 * (k - 11) for k in range(11, 27)}
STEPS = [(2412.5e6, (11, 12, 13, 14)), (2432.5e6, (15, 16, 17, 18)),
         (2452.5e6, (19, 20, 21, 22)), (2472.5e6, (23, 24, 25, 26))]
KINDS = {0: "Beacon", 1: "Data", 2: "Ack", 3: "Command"}

# chip sequence of symbol 0; 1-7 are it rotated right by 4 chips each, 8-15 have the odd (Q) chips inverted
_S0 = np.array([int(c) for c in "11011001110000110101001000101110"], np.int8)
CHIPS = np.array([np.roll(_S0, 4 * (s % 8)) ^ (np.arange(32) % 2 * (s >= 8)) for s in range(16)], np.int8)


def _oqpsk(chips: np.ndarray, sps: int = 2) -> np.ndarray:
    """Half-sine O-QPSK: even chips on I, odd on Q, each pulse two chips long, Q one chip later."""
    v = 2.0 * chips.astype(np.float32) - 1.0
    n = chips.size * sps
    pulse = np.sin(np.pi * (np.arange(2 * sps) + 0.5) / (2 * sps))
    i = (v[0::2, None] * pulse).ravel()
    q = np.concatenate([np.zeros(sps, np.float32), (v[1::2, None] * pulse).ravel()])
    out = q * 1j
    out[:n] += i
    return out.astype(np.complex64)


_REF = np.array([_oqpsk(c)[:SPS] for c in CHIPS])               # (16, 64)
_REF_N = float(np.linalg.norm(_REF[0]))


def fcs(data: bytes) -> bytes:
    """802.15.4 checksum: CRC-16 (x^16 + x^12 + x^5 + 1, bit-reversed, start 0), low byte first."""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ (0x8408 if c & 1 else 0)
    return c.to_bytes(2, "little")


def modulate(frame: bytes, fs: float = FS_IN) -> np.ndarray:
    """A whole packet (preamble, SFD, length, frame, FCS) at 0 Hz, unit amplitude."""
    psdu = frame + fcs(frame)
    if len(psdu) > 127:
        raise ValueError("frame too long")
    raw = bytes(4) + b"\xa7" + bytes([len(psdu)]) + psdu
    syms = [n for b in raw for n in (b & 15, b >> 4)]
    sps = fs / 2e6
    if abs(sps - round(sps)) > 1e-9:
        raise ValueError("the sample rate must be a multiple of 2 MHz")
    return _oqpsk(np.concatenate([CHIPS[s] for s in syms]), int(round(sps)))


def _addr(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b[::-1]) if len(b) == 8 else f"0x{int.from_bytes(b, 'little'):04x}"


def parse_frame(f: bytes) -> dict | None:
    """MAC header of a frame (FCS removed) -> dict; None if the header makes no sense."""
    if len(f) < 3:
        return None
    fc = f[0] | f[1] << 8
    typ, dm, ver, sm = fc & 7, fc >> 10 & 3, fc >> 12 & 3, fc >> 14 & 3
    if typ not in KINDS or dm == 1 or sm == 1 or ver == 3:
        return None
    out = {"kind": KINDS[typ], "encrypted": bool(fc & 8), "seq": f[2], "pan": None, "src": "", "dst": "", "size": len(f)}
    i = 3
    if ver == 2:                                      # 2015 frames: other header rules, only the type is certain
        out["seq"] = None if fc & 0x100 else f[2]
        return out
    try:
        if dm:
            n = 2 if dm == 2 else 8
            out["pan"] = int.from_bytes(f[i:i + 2], "little")
            out["dst"] = _addr(f[i + 2:i + 2 + n])
            i += 2 + n
        if sm:
            n = 2 if sm == 2 else 8
            if not (fc & 0x40 and dm):
                out["pan"] = int.from_bytes(f[i:i + 2], "little")
                i += 2
            out["src"] = _addr(f[i:i + n])
            i += n
    except ValueError:
        return None
    return None if i > len(f) else out


class _Channelizer:
    """20 Msps -> several 4 Msps channels, with overlap-save FFTs."""

    N, D = 5120, 5

    def __init__(self, offsets):
        self.n = self.N // self.D                    # output bins per block
        self.keep = 3 * self.n // 4
        self.hop = self.keep * self.D
        f = np.fft.fftfreq(self.n, 1 / FS)
        self.bins = [(np.round(np.fft.fftfreq(self.n) * self.n).astype(int) + int(round(o / FS_IN * self.N))) % self.N
                     for o in offsets]
        # flat to 1.2 MHz, gone by 1.9 MHz
        self.win = (0.5 + 0.5 * np.cos(np.pi * np.clip((np.abs(f) - 1.2e6) / 0.7e6, 0, 1))).astype(np.float32) / self.D
        self.shift = [int(round(o / FS_IN * self.N)) for o in offsets]
        self.reset()

    def reset(self):
        self.buf = np.zeros(self.N - self.hop, np.complex64)
        self.k = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate([self.buf, x])
        m = max(0, (buf.size - self.N) // self.hop + 1)
        out = np.zeros((len(self.bins), m * self.keep), np.complex64)
        if m:
            fr = np.lib.stride_tricks.sliding_window_view(buf, self.N)[::self.hop][:m]
            y = _fft.fft(fr, axis=1)
            skip = (self.n - self.keep) // 2
            ks = self.k + np.arange(m)
            for c, (b, s) in enumerate(zip(self.bins, self.shift)):
                z = _fft.ifft(y[:, b] * self.win, axis=1)[:, skip:skip + self.keep]
                # each block starts hop samples later: keep the mixer's phase running
                z = z * np.exp(-2j * np.pi * ((ks * self.hop * s) % self.N) / self.N).astype(np.complex64)[:, None]
                out[c] = z.ravel()
            self.k += m
        self.buf = buf[m * self.hop:].copy()
        return out


class _Channel:
    """Finds and decodes packets on one 4 Msps channel."""

    MAX = (12 + 2 * 127) * SPS

    def __init__(self, number: int):
        self.number = number
        self.reset()

    def reset(self):
        self.buf = np.zeros(0, np.complex64)

    def process(self, y: np.ndarray) -> list[dict]:
        x = np.concatenate([self.buf, y])
        out = []
        nb = x.size // SPS
        if nb < 8:
            self.buf = x
            return out
        b = x[:nb * SPS].reshape(nb, SPS)
        p = np.einsum("ij,ij->i", b.real, b.real) + np.einsum("ij,ij->i", b.imag, b.imag)
        c = np.einsum("ij,ij->i", b[:-1].conj(), b[1:])
        rho = np.abs(c) / (0.5 * (p[:-1] + p[1:]) + 1e-20)
        # the preamble is symbol 0 eight times: blocks one symbol apart repeat
        good = rho > 0.5
        run = good[:-3] & good[1:-2] & good[2:-1] & good[3:]
        keep_from = max(0, (nb - 8) * SPS)
        k = 0
        for h in np.flatnonzero(run):
            if h < k:
                continue
            a = max(0, (h - 2) * SPS)
            got, end = self._packet(x, a, h, c)
            if got is None:
                keep_from = min(keep_from, a)       # runs past the end: finish it with the next block
                break
            if got:
                out.append(got)
            k = max(h + 1, end // SPS)
        self.buf = x[keep_from:].copy()
        return out

    def _packet(self, x, a, h, c):
        """-> (dict | {} | None, end sample).  None: needs more samples."""
        f0 = np.angle(np.sum(c[h:h + 4])) / (2 * math.pi * SPS)          # cycles/sample, +- 1/128 ambiguous
        need = a + 14 * SPS
        if need > x.size:
            return None, 0
        seg = x[a:need]
        t = np.arange(seg.size)
        best = (0.0, 0.0, 0)
        for amb in (0, -1, 1, -2, 2):                                    # +-62.5 kHz steps
            f = f0 + amb / SPS
            if abs(f * FS) > 150e3:
                continue
            z = seg * np.exp(-2j * np.pi * f * t).astype(np.complex64)
            m = np.abs(np.correlate(z[:5 * SPS], _REF[0], "valid"))
            i = int(m[SPS:].argmax()) + SPS
            if m[i] > best[0]:
                best = (float(m[i]), f, i)
        v, f, i = best
        e = float(np.linalg.norm(seg[i:i + SPS]))
        if v < 0.6 * e * _REF_N:
            return {}, 0
        # symbols from here: preamble zeros, then the SFD (7, 10), then the length
        syms, q = self._symbols(x, a + i, 13, f)
        end = 0
        for j in range(syms.size - 3):
            if syms[j] == 7 and syms[j + 1] == 10:
                n = int(syms[j + 2]) | int(syms[j + 3]) << 4
                break
            if syms[j] != 0:
                return {}, 0
        else:
            return {}, 0
        if not 5 <= n <= 127:
            return {}, 0
        start = a + i + (j + 4) * SPS
        end = start + 2 * n * SPS
        if end + 4 > x.size:
            return None, 0
        s, q = self._symbols(x, start, 2 * n, f)
        d = (s[0::2] | s[1::2] << 4).astype(np.uint8).tobytes()
        if fcs(d[:-2]) != d[-2:]:
            return {}, 0
        m = parse_frame(d[:-2])
        if m is None:
            return {}, end
        pw = float(np.mean(np.abs(x[start:end]) ** 2))
        m.update(channel=self.number, freq=CHANNELS[self.number], rssi_db=10 * math.log10(pw + 1e-20),
                 cfo_hz=f * FS, quality=float(q.mean()))
        return m, end

    @staticmethod
    def _symbols(x, start, n, f):
        n = min(n, (x.size - start) // SPS)
        z = x[start:start + n * SPS] * np.exp(-2j * np.pi * f * np.arange(n * SPS)).astype(np.complex64)
        z = z.reshape(n, SPS)
        c = np.abs(z @ _REF.conj().T)
        s = c.argmax(1)
        return s, c[np.arange(n), s] / (np.linalg.norm(z, axis=1) * _REF_N + 1e-20)


class ZigbeeReceiver(QueuedReceiver):
    """engine.extra object at 20 Msps.  retune(hz) steps through the four tunings every `dwell_s`;
    without it (a recording) the channels inside the recording are heard."""

    THREAD_NAME = "zigbee"

    def __init__(self, fs: float = FS_IN, center: float = STEPS[0][0], retune=None, center_getter=None,
                 dwell_s: float = 3.0, threaded: bool = True):
        if abs(fs - FS_IN) > 1:
            raise ValueError("Zigbee and road sensors need 20 Msps.")
        super().__init__(fs, threaded)
        self.retune_cb, self.center_getter, self.dwell_s = retune, center_getter, dwell_s
        self.step = 0
        self.frames = 0
        self._since = time.monotonic()
        self._want = None
        self._tune(center, STEPS[0][1] if retune is not None else
                   [k for k, f in CHANNELS.items() if abs(f - center) <= 8.5e6])
        if not self.chans:
            raise ValueError("No Zigbee channel (2405-2480 MHz) is inside this recording.")
        self._start_thread()

    def _tune(self, center: float, chans) -> None:
        self.center = center
        self.chz = _Channelizer([CHANNELS[k] - center for k in chans])
        self.chans = [_Channel(k) for k in chans]

    # ---- radio thread
    def process(self, iq) -> None:
        if self.retune_cb is not None and not self._stop:
            if self._want is not None:
                c = self.center_getter() if self.center_getter is not None else self._want
                if c is None or abs(float(c) - self._want) > 1.0:
                    return                              # a block from before the retune
                with self._lock:
                    self._q.append(f"tune{self.step}")
                    self._cv.notify()
                self._want = None
                self._since = time.monotonic()
                if self._thread is None:
                    self._reset()
                return
            if time.monotonic() - self._since > self.dwell_s:
                self.step = (self.step + 1) % len(STEPS)
                self._want = STEPS[self.step][0]
                self.retune_cb(self._want)
                return
        super().process(iq)

    # ---- worker
    def _work(self, x: np.ndarray, wall: float) -> None:
        y = self.chz.process(x)
        for ch, row in zip(self.chans, y):
            got = ch.process(row)
            for m in got:
                m["time"] = wall
            self.frames += len(got)
            self._emit(got)

    def _reset(self) -> None:
        if self.retune_cb is not None and self.center != STEPS[self.step][0]:
            self._tune(*STEPS[self.step])
            return
        self.chz.reset()
        for c in self.chans:
            c.reset()

    def stats(self) -> dict:
        s = self.base_stats()
        s.update(frames=self.frames, channels=[c.number for c in self.chans], center=self.center)
        return s


class ZigbeeTracker:
    """Devices heard, by network and address."""

    def __init__(self, expire_s: float = 30 * 60):
        self.lock = threading.Lock()
        self.expire_s = expire_s
        self.devices: dict = {}
        self.version = 0
        self.total = 0

    def handle(self, m: dict) -> None:
        with self.lock:
            self.total += 1
            self.version += 1
            if not m.get("src"):                     # acknowledgements carry no address
                return
            key = (m["channel"], m["pan"], m["src"])
            d = self.devices.get(key)
            if d is None:
                d = self.devices[key] = {"channel": m["channel"], "freq": m["freq"], "pan": m["pan"], "src": m["src"],
                                         "first": m["time"], "count": 0, "kinds": set(), "encrypted": False}
            d["count"] += 1
            d["kinds"].add(m["kind"])
            d["encrypted"] |= m["encrypted"]
            d.update(last=m["time"], rssi_db=m["rssi_db"])

    def snapshot(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self.lock:
            for k in [k for k, d in self.devices.items() if now - d["last"] > self.expire_s]:
                del self.devices[k]
            return sorted((dict(d, kinds=sorted(d["kinds"])) for d in self.devices.values()), key=lambda d: -d["last"])

    def clear(self) -> None:
        with self.lock:
            self.devices.clear()
            self.total = 0
            self.version += 1
