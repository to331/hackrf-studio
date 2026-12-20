"""IQ sources: a real HackRF One (via SoapySDR), a recorded file, or a simulator.

All sources deliver complex64 samples scaled to roughly +-1.0 full scale.
This app only ever opens the HackRF for *receive*.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass

import numpy as np


class SourceError(RuntimeError):
    pass


class IQSource:
    """Common interface. Methods are only called from the radio thread."""

    name = "source"
    can_tune = True
    can_set_rate = True
    sample_rate: float = 2.4e6
    center_freq: float = 100e6

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def read(self, n: int) -> np.ndarray: raise NotImplementedError
    def set_center_freq(self, hz: float) -> None: self.center_freq = float(hz)
    def set_sample_rate(self, sps: float) -> None: self.sample_rate = float(sps)
    def set_gain(self, name: str, value: float) -> None: ...

    # Playback-only helpers (no-ops elsewhere)
    position_fraction: float | None = None
    def seek_fraction(self, f: float) -> None: ...


# --------------------------------------------------------------------------
# HackRF One through SoapySDR
# --------------------------------------------------------------------------
class HackRFSource(IQSource):
    name = "HackRF One"

    # HackRF gain stages as exposed by SoapyHackRF
    GAIN_RANGES = {"LNA": (0, 40, 8), "VGA": (0, 62, 2), "AMP": (0, 14, 14)}

    def __init__(self, sample_rate=10e6, center_freq=100e6, serial: str | None = None):
        try:
            import SoapySDR  # noqa: F401
        except ImportError as e:  # pragma: no cover - depends on install
            raise SourceError(
                "SoapySDR Python bindings are not installed. Install the conda "
                "environment from environment.yml (see README)."
            ) from e
        self._soapy = SoapySDR
        args = {"driver": "hackrf"}
        if serial:
            args["serial"] = serial
        found = SoapySDR.Device.enumerate(args)
        if len(found) == 0:
            raise SourceError(
                "No HackRF found. Check the USB cable, and on Windows install the "
                "WinUSB driver with Zadig (see README)."
            )
        # Open with the enumerated kwargs: some SoapySDR builds (e.g. conda-forge
        # 0.8 on Windows) reject a plain Python dict here ("make() no match").
        self.dev = SoapySDR.Device(found[0])
        self.sample_rate = float(sample_rate)
        self.center_freq = float(center_freq)
        self.stream = None
        self._apply_rate()
        self.dev.setFrequency(SoapySDR.SOAPY_SDR_RX, 0, self.center_freq)
        self.gains = {"LNA": 16, "VGA": 20, "AMP": 0}
        for k, v in self.gains.items():
            self.set_gain(k, v)
        self._buf = np.zeros(1 << 18, np.complex64)

    @staticmethod
    def list_devices() -> list[str]:
        try:
            import SoapySDR
        except ImportError:
            return []
        out = []
        for d in SoapySDR.Device.enumerate("driver=hackrf"):
            keys = list(d.keys())
            out.append(str(d["serial"]) if "serial" in keys else "hackrf")
        return out

    def _apply_rate(self):
        S = self._soapy
        self.dev.setSampleRate(S.SOAPY_SDR_RX, 0, self.sample_rate)
        # Let the driver pick the matching baseband filter (~0.75 * rate)
        bw = self.dev.listBandwidths(S.SOAPY_SDR_RX, 0)
        target = 0.75 * self.sample_rate
        if bw:
            best = min(bw, key=lambda b: (abs(b - target), -b))
            self.dev.setBandwidth(S.SOAPY_SDR_RX, 0, best)

    def start(self):
        S = self._soapy
        self.stream = self.dev.setupStream(S.SOAPY_SDR_RX, S.SOAPY_SDR_CF32)
        self.dev.activateStream(self.stream)

    def stop(self):
        if self.stream is not None:
            stream, self.stream = self.stream, None
            try:
                self.dev.deactivateStream(stream)
            except Exception:
                pass  # e.g. the HackRF was unplugged
            try:
                self.dev.closeStream(stream)
            except Exception:
                pass

    def close(self):
        """Release the HackRF so other programs (or a restart) can open it."""
        try:
            self.stop()
        finally:
            dev, self.dev = self.dev, None
            if dev is not None:
                try:
                    self._soapy.Device.unmake(dev)
                except Exception:
                    pass

    def read(self, n: int) -> np.ndarray:
        if self._buf.size < n:
            self._buf = np.zeros(n, np.complex64)
        got = 0
        out = np.empty(n, np.complex64)
        deadline = time.monotonic() + 1.0
        while got < n:
            sr = self.dev.readStream(self.stream, [self._buf], n - got, timeoutUs=200_000)
            if sr.ret > 0:
                out[got: got + sr.ret] = self._buf[: sr.ret]
                got += sr.ret
            elif sr.ret == self._soapy.SOAPY_SDR_OVERFLOW:
                continue  # dropped samples; keep going
            elif sr.ret == self._soapy.SOAPY_SDR_TIMEOUT:
                if time.monotonic() > deadline:
                    raise SourceError("HackRF stopped sending samples (timeout).")
            else:
                raise SourceError(f"readStream error {sr.ret}")
        return out

    def set_center_freq(self, hz: float) -> None:
        self.center_freq = float(hz)
        self.dev.setFrequency(self._soapy.SOAPY_SDR_RX, 0, self.center_freq)

    def set_sample_rate(self, sps: float) -> None:
        restart = self.stream is not None
        if restart:
            self.stop()
        self.sample_rate = float(sps)
        self._apply_rate()
        if restart:
            self.start()

    def set_gain(self, name: str, value: float) -> None:
        self.gains[name] = value
        self.dev.setGain(self._soapy.SOAPY_SDR_RX, 0, name, float(value))


# --------------------------------------------------------------------------
# Recorded file playback (SigMF or raw hackrf_transfer .cs8 / .cf32)
# --------------------------------------------------------------------------
@dataclass
class FileInfo:
    data_path: str
    dtype: str          # "ci8" | "cf32" | "ci16"
    sample_rate: float
    center_freq: float


RAW_DTYPES = {"ci8": (np.int8, 2), "ci16": (np.int16, 2), "cf32": (np.float32, 2)}


def inspect_file(path: str) -> FileInfo | None:
    """Return file info if it can be fully described from SigMF metadata."""
    base, ext = os.path.splitext(path)
    meta = base + ".sigmf-meta"
    if ext in (".sigmf-meta", ".sigmf-data") and os.path.exists(meta):
        with open(meta, "r", encoding="utf-8") as f:
            m = json.load(f)
        g = m.get("global", {})
        dt = g.get("core:datatype", "cf32_le").split("_")[0]
        cap = (m.get("captures") or [{}])[0]
        return FileInfo(base + ".sigmf-data", dt, float(g.get("core:sample_rate", 2e6)),
                        float(cap.get("core:frequency", 0.0)))
    return None


def guess_dtype(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".cs8": "ci8", ".s8": "ci8", ".iq8": "ci8", ".cs16": "ci16",
            ".cf32": "cf32", ".cfile": "cf32", ".fc32": "cf32"}.get(ext, "ci8")


class FileSource(IQSource):
    name = "File playback"
    can_tune = False
    can_set_rate = False

    def __init__(self, info: FileInfo, loop: bool = True):
        if info.dtype not in RAW_DTYPES:
            raise SourceError(f"Unsupported sample format: {info.dtype}")
        self.info = info
        self.loop = loop
        self.sample_rate = info.sample_rate
        self.center_freq = info.center_freq
        np_type, _ = RAW_DTYPES[info.dtype]
        self._raw = np.memmap(info.data_path, dtype=np_type, mode="r")
        self.total = self._raw.size // 2
        if self.total == 0:
            raise SourceError("The file is empty.")
        self.pos = 0
        self.paused = False
        self.speed = 1.0
        self._t_next = None
        self._seek_to = None
        self.finished = False

    @property
    def position_fraction(self):  # type: ignore[override]
        return self.pos / self.total

    def seek_fraction(self, f: float) -> None:
        self._seek_to = int(max(0.0, min(1.0, f)) * (self.total - 1))

    def set_center_freq(self, hz: float) -> None:
        pass  # fixed by the recording

    def set_sample_rate(self, sps: float) -> None:
        pass

    def start(self):
        self._t_next = time.monotonic()

    def _convert(self, raw: np.ndarray) -> np.ndarray:
        f = raw.astype(np.float32)
        if self.info.dtype == "ci8":
            f /= 128.0
        elif self.info.dtype == "ci16":
            f /= 32768.0
        return f.view(np.complex64)

    def read(self, n: int) -> np.ndarray:
        if self._seek_to is not None:
            self.pos, self._seek_to = self._seek_to, None
        # pace playback in real time so audio and waterfall run at true speed
        dur = n / (self.sample_rate * self.speed)
        now = time.monotonic()
        if self._t_next is None or self._t_next < now - 0.5:
            self._t_next = now
        delay = self._t_next - now
        if delay > 0:
            time.sleep(delay)
        self._t_next += dur
        if self.paused:
            return np.zeros(n, np.complex64)
        out = np.zeros(n, np.complex64)
        got = 0
        while got < n:
            take = min(n - got, self.total - self.pos)
            if take > 0:
                out[got:got + take] = self._convert(np.asarray(self._raw[2 * self.pos: 2 * (self.pos + take)]))
                got += take
                self.pos += take
            if self.pos >= self.total:
                if self.loop:
                    self.pos = 0
                else:
                    self.finished = True
                    self.paused = True
                    self.pos = self.total - 1
                    break
        return out


# --------------------------------------------------------------------------
# Simulator (lets you try the app with no hardware attached)
# --------------------------------------------------------------------------
class SimulatedSource(IQSource):
    """Fake band with a broadcast FM station, an AM carrier and an NFM channel.

    The stations sit at fixed *absolute* frequencies so tuning around works:
        100.1 MHz  WFM, tone melody
        100.6 MHz  AM,  1 kHz tone
         99.7 MHz  NFM, 600 Hz tone, keyed on/off
       1090.0 MHz  ADS-B from a few made-up aircraft circling `adsb_home`
    """

    name = "Simulator"
    STATIONS = [(100.1e6, "WFM"), (100.6e6, "AM"), (99.7e6, "NFM")]

    def __init__(self, sample_rate=2.4e6, center_freq=100.0e6):
        self.sample_rate = float(sample_rate)
        self.center_freq = float(center_freq)
        self.t = 0.0
        self.rng = np.random.default_rng()
        self._t_next = None
        self.phases = [0.0] * len(self.STATIONS)
        self.noise_db = -70.0
        self.adsb_home = (41.978, -87.905)
        self._planes = None

    def start(self):
        self._t_next = time.monotonic()

    def read(self, n: int) -> np.ndarray:
        fs = self.sample_rate
        now = time.monotonic()
        if self._t_next is None or self._t_next < now - 0.5:
            self._t_next = now
        if self._t_next > now:
            time.sleep(self._t_next - now)
        self._t_next += n / fs

        t = self.t + np.arange(n) / fs
        nf = 10 ** (self.noise_db / 20) / math.sqrt(2)
        x = (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) * nf
        for i, (f_abs, mode) in enumerate(self.STATIONS):
            off = f_abs - self.center_freq
            if abs(off) > fs / 2 * 0.9:
                continue
            if mode == "WFM":
                notes = np.array([440.0, 554.4, 659.3, 880.0])
                tone = notes[(np.floor(t * 2) % 4).astype(int)]
                audio = 0.8 * np.sin(2 * np.pi * tone * t)
                inst = off + 75e3 * audio
                amp = 10 ** (-30 / 20)
            elif mode == "AM":
                audio = 0.6 * np.sin(2 * np.pi * 1000.0 * t)
                inst = np.full(n, off)
                amp = 10 ** (-38 / 20) * (1 + audio)
            else:
                keyed = (np.floor(t) % 3) < 2
                audio = np.sin(2 * np.pi * 600.0 * t)
                inst = off + 2.5e3 * audio
                amp = 10 ** (-45 / 20) * keyed
            ph = self.phases[i] + 2 * np.pi * np.cumsum(inst) / fs
            self.phases[i] = float(ph[-1] % (2 * np.pi))
            x = x + amp * np.exp(1j * ph)
        if abs(self.center_freq - 1090e6) < fs / 2 and round(fs / 1e6) in (2, 4, 8):
            x = x + self._adsb_bursts(n, fs)
        self.t += n / fs
        return x.astype(np.complex64)

    # ---- fake aircraft -------------------------------------------------------
    def _adsb_bursts(self, n: int, fs: float) -> np.ndarray:
        from . import adsb
        dt = n / fs
        if self._planes is None:
            lat0, lon0 = self.adsb_home
            r = self.rng
            calls = ["SIM101", "SIM202", "SIM303", "SIM404", "SIM505", "SIM606"]
            self._planes = []
            for i, cs in enumerate(calls):
                ang = r.uniform(0, 2 * np.pi)
                dist = r.uniform(0.1, 0.8)  # degrees
                self._planes.append({
                    "icao": 0xA00000 + i * 0x1111, "cs": cs,
                    "lat": lat0 + dist * np.cos(ang), "lon": lon0 + dist * np.sin(ang) * 1.3,
                    "alt": int(r.uniform(3000, 38000) // 25 * 25), "spd": r.uniform(180, 480),
                    "trk": r.uniform(0, 360), "turn": r.uniform(-1.5, 1.5), "vr": int(r.choice([0, 0, 1280, -960])),
                    "odd": False, "next": 0.0,
                })
        out = np.zeros(n, np.complex64)
        off = 1090e6 - self.center_freq
        for p in self._planes:
            # move the plane
            p["trk"] = (p["trk"] + p["turn"] * dt) % 360
            d_nm = p["spd"] * dt / 3600.0
            p["lat"] += d_nm / 60.0 * np.cos(np.radians(p["trk"]))
            p["lon"] += d_nm / 60.0 * np.sin(np.radians(p["trk"])) / max(np.cos(np.radians(p["lat"])), 0.1)
            p["alt"] = int(min(max(p["alt"] + p["vr"] * dt / 60.0, 1000), 41000))
            # roughly 6 messages per second per aircraft, at random times
            k = self.rng.poisson(6 * dt)
            for _ in range(k):
                kind = self.rng.choice(["pos", "pos", "pos", "vel", "vel", "id"])
                if kind == "pos":
                    msg = adsb.encode_position(p["icao"], p["lat"], p["lon"], int(p["alt"] // 25 * 25), p["odd"])
                    p["odd"] = not p["odd"]
                elif kind == "vel":
                    msg = adsb.encode_velocity(p["icao"], p["spd"], p["trk"], p["vr"])
                else:
                    msg = adsb.encode_ident(p["icao"], p["cs"])
                env = adsb.modulate(msg, fs)
                if env.size >= n:
                    continue
                start = int(self.rng.integers(0, n - env.size))
                amp = 10 ** (self.rng.uniform(-45, -25) / 20)
                ph = np.exp(1j * (self.rng.uniform(0, 2 * np.pi) + 2 * np.pi * off * np.arange(env.size) / fs))
                out[start:start + env.size] += (amp * env * ph).astype(np.complex64)
        return out
