"""Streaming DSP building blocks: mixer, decimators, demodulators, PSD.

Every block keeps its own state between calls, so IQ can be fed in
arbitrary-sized chunks without clicks or phase jumps.
"""
from __future__ import annotations

import math

import numpy as np
from scipy import signal

AUDIO_RATE = 48_000


# --------------------------------------------------------------------------
# Basic blocks
# --------------------------------------------------------------------------
class Mixer:
    """Phase-continuous frequency shifter (multiplies by exp(-j*2*pi*f*t)).

    The oscillator for a block length is computed once and cached; each block
    then costs only two complex multiplies per sample.
    """

    def __init__(self, sample_rate: float, offset_hz: float = 0.0):
        self.fs = float(sample_rate)
        self.phase = 0.0
        self.offset = float(offset_hz)
        self._cache: tuple[int, float, np.ndarray] | None = None

    def set_offset(self, offset_hz: float) -> None:
        self.offset = float(offset_hz)

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.offset == 0.0:
            return x
        n = x.size
        step = -2.0 * math.pi * self.offset / self.fs
        c = self._cache
        if c is None or c[0] != n or c[1] != step:
            osc = np.exp(1j * step * np.arange(n, dtype=np.float64)).astype(np.complex64)
            self._cache = c = (n, step, osc)
        y = x * c[2]
        y *= np.complex64(complex(math.cos(self.phase), math.sin(self.phase)))
        self.phase = float((self.phase + step * n) % (2.0 * math.pi))
        return y


class FirDecimator:
    """Stateful polyphase FIR low-pass + decimate-by-D.

    Cost is ~len(taps) multiply-adds per *output* sample, so it is cheap
    enough to run at the HackRF's full 20 Msps in numpy.
    """

    def __init__(self, taps: np.ndarray, decim: int):
        d = int(decim)
        taps = np.asarray(taps, dtype=np.float32)
        q = int(math.ceil(taps.size / d))
        padded = np.zeros(q * d, dtype=np.float32)
        padded[: taps.size] = taps
        self.D = d
        self.Q = q
        self.Lp = q * d
        # branch r holds taps h[q*D + r]
        self.branches = [padded[r::d].copy() for r in range(d)]
        self.hist = np.zeros(self.Lp - 1, dtype=np.complex64)
        self.n0 = self.Lp - 1  # index (into hist+x) of next output's newest sample

    def process(self, x: np.ndarray) -> np.ndarray:
        xx = np.concatenate((self.hist, x.astype(np.complex64, copy=False)))
        m = xx.size
        d, q = self.D, self.Q
        if m - 1 < self.n0:
            k = 0
        else:
            k = (m - 1 - self.n0) // d + 1
        if k > 0:
            # real and imaginary parts filtered separately with float32 taps: numpy's
            # complex convolve is ~3x slower than two real ones
            yr = np.zeros(k, dtype=np.float32)
            yi = np.zeros(k, dtype=np.float32)
            span = (k + q - 1) * d
            re, im = xx.real, xx.imag
            for r, h_r in enumerate(self.branches):
                a = self.n0 - r - (q - 1) * d
                yr += np.convolve(re[a: a + span: d], h_r, mode="valid")[:k]
                yi += np.convolve(im[a: a + span: d], h_r, mode="valid")[:k]
            y = np.empty(k, dtype=np.complex64)
            y.real = yr
            y.imag = yi
        else:
            y = np.zeros(0, dtype=np.complex64)
        keep = self.Lp - 1
        self.n0 = self.n0 + k * d - (m - keep)
        self.hist = xx[m - keep:].copy() if keep else np.zeros(0, np.complex64)
        return y


def lowpass_taps(cutoff_norm: float, transition_norm: float) -> np.ndarray:
    """cutoff and transition are fractions of the sample rate (0..0.5)."""
    n = int(math.ceil(4.0 / max(transition_norm, 1e-3)))
    n = max(n | 1, 15)  # odd, at least 15 taps
    return signal.firwin(n, cutoff_norm * 2.0, window=("kaiser", 7.0)).astype(np.float32)


class DecimationChain:
    """Multi-stage decimation from `fs_in` down to roughly `target_rate`.

    The last stage applies the channel filter (`channel_bw` Hz wide).
    Returns samples at `self.out_rate` (not necessarily equal to target).
    """

    def __init__(self, fs_in: float, target_rate: float, channel_bw: float):
        self.stages: list[FirDecimator] = []
        rate = float(fs_in)
        factors = []
        ratio = rate / target_rate
        while ratio >= 2.0:
            d = int(min(8, math.floor(ratio)))
            factors.append(d)
            ratio /= d
        final_rate = fs_in / max(1, math.prod(factors))
        keep = 0.5 * final_rate  # band that must stay alias-free through the early stages
        for i, d in enumerate(factors):
            out = rate / d
            last = i == len(factors) - 1
            if last:
                cutoff = min(channel_bw / 2.0, 0.45 * out) / rate
                trans = max(0.1 * out / rate, cutoff * 0.25)
            else:
                # aliases only need to stay out of +-keep, so the transition can be wide
                cutoff = 0.5 * out / rate
                trans = max(out - 2.0 * keep, 0.2 * out) / rate
            self.stages.append(FirDecimator(lowpass_taps(cutoff, trans), d))
            rate = out
        if not factors:  # already at/below target: just channel filter
            cutoff = min(channel_bw / 2.0, 0.45 * rate) / rate
            self.stages.append(FirDecimator(lowpass_taps(cutoff, max(cutoff * 0.25, 0.02)), 1))
        self.out_rate = rate

    def process(self, x: np.ndarray) -> np.ndarray:
        for st in self.stages:
            x = st.process(x)
        return x


class Resampler:
    """Stateful linear-interpolation resampler for already band-limited audio."""

    def __init__(self, fs_in: float, fs_out: float):
        self.step = fs_in / fs_out
        self.pos = 0.0
        self.last = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if x.size == 0:
            return x.astype(np.float32)
        xx = np.concatenate(([self.last], x)).astype(np.float64)
        n_avail = xx.size - 1  # can interpolate up to index n_avail
        t = np.arange(self.pos, n_avail, self.step)
        i = t.astype(np.int64)
        frac = t - i
        y = xx[i] * (1.0 - frac) + xx[np.minimum(i + 1, n_avail)] * frac
        self.pos = (t[-1] + self.step - n_avail) if t.size else self.pos - n_avail
        self.last = xx[-1]
        return y.astype(np.float32)


class IIR:
    """Stateful wrapper around scipy lfilter."""

    def __init__(self, b, a):
        self.b, self.a = np.asarray(b, float), np.asarray(a, float)
        self.zi = np.zeros(max(len(self.a), len(self.b)) - 1)

    def process(self, x: np.ndarray) -> np.ndarray:
        y, self.zi = signal.lfilter(self.b, self.a, x, zi=self.zi)
        return y


def deemphasis(fs: float, tau: float) -> IIR:
    """Single-pole FM de-emphasis (75 us Americas/Korea, 50 us Europe)."""
    a1 = math.exp(-1.0 / (fs * tau))
    return IIR([1.0 - a1], [1.0, -a1])


def dc_block(fs: float, corner_hz: float = 30.0) -> IIR:
    r = math.exp(-2.0 * math.pi * corner_hz / fs)
    return IIR([1.0, -1.0], [1.0, -r])


# --------------------------------------------------------------------------
# Demodulator
# --------------------------------------------------------------------------
MODES = {
    # mode: (intermediate rate target, default bandwidth Hz, allowed bandwidths)
    "WFM": (250_000, 200_000, [150_000, 200_000, 250_000]),
    "NFM": (50_000, 12_500, [6_250, 12_500, 25_000]),
    "AM": (50_000, 10_000, [5_000, 8_000, 10_000, 15_000]),
    "USB": (50_000, 3_000, [2_400, 3_000]),
    "LSB": (50_000, 3_000, [2_400, 3_000]),
    "CW": (50_000, 500, [250, 500, 1_000]),
}

CW_PITCH = 700.0   # Hz: a CW carrier at the tuned frequency is heard as this tone


class Demodulator:
    """Channelize at `offset_hz` from the IQ centre and demodulate to audio."""

    def __init__(self, fs: float, mode: str = "WFM", offset_hz: float = 0.0,
                 bandwidth: float | None = None, deemph_tau: float = 75e-6):
        self.fs = float(fs)
        self.mode = mode
        self.deemph_tau = deemph_tau
        self.bandwidth = bandwidth or MODES[mode][1]
        self.offset = float(offset_hz)
        self.mixer = Mixer(fs, offset_hz)
        self._build()
        self.squelch_db = -200.0
        self.level_db = -200.0
        self._agc = 1.0
        self.audio_gain = 1.0                  # AGC gain applied to the last block (decoders undo it)
        self.mpx: np.ndarray | None = None     # last FM discriminator output (decoders tap this)

    def _build(self):
        target = MODES[self.mode][0]
        bw = self.bandwidth
        ssb = self.mode in ("USB", "LSB", "CW")
        cw = self.mode == "CW"
        self.bfo = CW_PITCH if cw else 0.0
        self.mixer.set_offset(self.offset - self.bfo)
        # SSB: keep both sidebands here, then shift the wanted one to 0 Hz
        # and low-pass it to select it. CW is the same with a narrow filter
        # centred on the pitch tone.
        chan = 2 * (CW_PITCH + bw) if cw else (2 * bw if ssb else bw)
        self.chain = DecimationChain(self.fs, target, chan)
        self.if_rate = self.chain.out_rate
        if ssb:
            if cw:
                shift = CW_PITCH
            else:
                shift = bw / 2.0 if self.mode == "USB" else -bw / 2.0
            self.ssb_down = Mixer(self.if_rate, shift)   # sideband -> centred on 0 Hz
            self.ssb_up = Mixer(self.if_rate, -shift)    # and back after filtering
            ssb_lp = lowpass_taps(bw / 2.0 / self.if_rate, 0.15 * bw / self.if_rate)
            self.ssb_filter = FirDecimator(ssb_lp, 1)
        self.prev = np.complex64(1.0)
        self.deemph = deemphasis(self.if_rate, self.deemph_tau) if self.mode == "WFM" else None
        self.dcb = dc_block(self.if_rate)
        # post-demod audio low-pass before resampling to 48 kHz
        audio_bw = {"WFM": 15_000, "NFM": min(self.bandwidth / 2, 5_000),
                    "AM": min(self.bandwidth / 2, 7_500), "USB": self.bandwidth,
                    "LSB": self.bandwidth, "CW": CW_PITCH + self.bandwidth}[self.mode]
        audio_bw = min(audio_bw, 0.45 * AUDIO_RATE, 0.45 * self.if_rate)
        b = signal.firwin(63, audio_bw / (self.if_rate / 2))
        self.audio_lp = IIR(b, [1.0])
        self.resampler = Resampler(self.if_rate, AUDIO_RATE)

    # -- parameters -------------------------------------------------------
    def set_offset(self, offset_hz: float) -> None:
        self.offset = float(offset_hz)
        self.mixer.set_offset(offset_hz - self.bfo)

    def set_mode(self, mode: str, bandwidth: float | None = None) -> None:
        self.mode = mode
        self.bandwidth = bandwidth or MODES[mode][1]
        self._build()

    def set_bandwidth(self, bw: float) -> None:
        self.bandwidth = float(bw)
        self._build()

    # -- processing --------------------------------------------------------
    def process(self, iq: np.ndarray) -> np.ndarray:
        x = self.chain.process(self.mixer.process(iq))
        if x.size == 0:
            return np.zeros(0, np.float32)
        p = float(np.mean(np.abs(x) ** 2)) + 1e-20
        self.level_db = 10.0 * math.log10(p)

        if self.mode == "WFM" or self.mode == "NFM":
            prev = np.concatenate(([self.prev], x[:-1]))
            self.prev = x[-1]
            a = np.angle(x * np.conj(prev)).astype(np.float64)
            # scale so that peak deviation -> ~1.0
            dev = 75_000.0 if self.mode == "WFM" else max(self.bandwidth / 4.0, 2_500.0)
            a *= self.if_rate / (2.0 * math.pi * dev)
            self.mpx = a
            if self.deemph is not None:
                a = self.deemph.process(a)
            a = self.dcb.process(a)
        elif self.mode == "AM":
            a = self.dcb.process(np.abs(x).astype(np.float64))
            a = self._apply_agc(a)
        else:  # SSB
            y = self.ssb_up.process(self.ssb_filter.process(self.ssb_down.process(x)))
            a = self._apply_agc(y.real.astype(np.float64))

        a = self.audio_lp.process(a)
        out = self.resampler.process(a)
        if self.level_db < self.squelch_db:
            out = np.zeros_like(out)
        return np.clip(out, -1.0, 1.0).astype(np.float32)

    def _apply_agc(self, a: np.ndarray) -> np.ndarray:
        peak = float(np.max(np.abs(a))) + 1e-12
        target = 0.5 / peak
        # fast attack, slow decay
        self._agc = target if target < self._agc else self._agc + 0.05 * (target - self._agc)
        self.audio_gain = self._agc
        return a * self._agc


# --------------------------------------------------------------------------
# Spectrum
# --------------------------------------------------------------------------
_windows: dict[int, np.ndarray] = {}


def psd_db(iq: np.ndarray, nfft: int, max_frames: int = 16) -> np.ndarray | None:
    """Averaged, fft-shifted power spectrum in dBFS for one block of IQ."""
    frames = min(iq.size // nfft, max_frames)
    if frames < 1:
        return None
    w = _windows.get(nfft)
    if w is None:
        w = signal.windows.blackmanharris(nfft).astype(np.float32)
        _windows[nfft] = w
    # spread the frames across the whole block
    step = iq.size // frames
    idx = (np.arange(frames) * step)[:, None] + np.arange(nfft)[None, :]
    seg = iq[idx] * w
    spec = np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)
    p = np.mean(np.abs(spec) ** 2, axis=0) / (np.sum(w) ** 2)
    return (10.0 * np.log10(p + 1e-20)).astype(np.float32)
