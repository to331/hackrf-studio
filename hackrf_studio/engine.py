"""Radio engine: one background thread owns the source, DSP and recorders.

The GUI never touches the source directly. It queues commands (plain
callables) that run on the radio thread between blocks, and polls
`take_spectra()` / status properties from a Qt timer.
"""
from __future__ import annotations

import collections
import queue
import threading
import time
import traceback

import numpy as np

from .audio import AudioOutput
from .decoders.hub import DecoderHub
from .dsp import AUDIO_RATE, Demodulator, psd_db
from .recorder import IQRecorder, WavRecorder
from .sources import IQSource


class RadioEngine:
    def __init__(self, audio: AudioOutput | None):
        self.audio = audio
        self.source: IQSource | None = None
        self.demod: Demodulator | None = None
        self.listen_freq = 100.1e6
        self.mode = "WFM"
        self.bandwidth: float | None = None
        self.squelch_db = -200.0
        self.listening = True
        self.fft_size = 2048
        self.fps = 30.0

        self.adsb = None   # AdsbReceiver while the aircraft map is running
        self.ais = None    # AisReceiver while the ship map is running
        self.scanner = None  # Scanner while scanning (it retunes from the radio thread)
        self.decoders = DecoderHub()
        self.iq_rec: IQRecorder | None = None
        self.wav_rec: WavRecorder | None = None

        self.error: str | None = None
        self.overload = False
        self._spectra: collections.deque = collections.deque(maxlen=8)
        self._lock = threading.Lock()
        self._cmds: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._running = False

    # ------------------------------------------------------------------ control
    def start(self, source: IQSource) -> None:
        self.stop()
        self.source = source
        self.error = None
        self._new_demod()
        self._running = True
        self._thread = threading.Thread(target=self._run, name="radio", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
        self._stop_iq_rec()
        if self.source is not None:
            src, self.source = self.source, None
            try:
                src.stop()
            except Exception:
                pass
            close = getattr(src, "close", None)
            if close:
                try:
                    close()  # always release the device, even after an error
                except Exception:
                    pass

    def call(self, fn) -> None:
        """Run `fn()` on the radio thread before the next block."""
        if self._running:
            self._cmds.put(fn)
        else:
            try:
                fn()
            except Exception as e:  # source gone or in a bad state
                self.error = f"{type(e).__name__}: {e}"

    # Convenience wrappers ------------------------------------------------------
    def set_center_freq(self, hz: float):
        def f():
            self.source.set_center_freq(hz)
            self._retune_demod()
        self.call(f)

    def set_sample_rate(self, sps: float):
        def f():
            self.source.set_sample_rate(sps)
            self._new_demod()
        self.call(f)

    def set_gain(self, name: str, value: float):
        self.call(lambda: self.source.set_gain(name, value))

    def set_listen_freq(self, hz: float):
        def f():
            self.listen_freq = float(hz)
            self._retune_demod()
        self.call(f)

    def set_mode(self, mode: str, bandwidth: float | None):
        def f():
            self.mode, self.bandwidth = mode, bandwidth
            self._new_demod()
        self.call(f)

    def set_squelch(self, db: float):
        def f():
            self.squelch_db = db
            if self.demod:
                self.demod.squelch_db = db
        self.call(f)

    def set_fft_size(self, n: int):
        self.call(lambda: setattr(self, "fft_size", int(n)))

    def start_iq_recording(self, base_path: str, fmt: str):
        def f():
            self._stop_iq_rec()
            s = self.source
            self.iq_rec = IQRecorder(base_path, s.sample_rate, s.center_freq, fmt,
                                     description=f"Recorded while listening at {self.listen_freq/1e6:.4f} MHz")
        self.call(f)

    def stop_iq_recording(self):
        self.call(self._stop_iq_rec)

    def start_wav_recording(self, path: str):
        def f():
            self._stop_wav_rec()
            self.wav_rec = WavRecorder(path, AUDIO_RATE)
        self.call(f)

    def stop_wav_recording(self):
        self.call(self._stop_wav_rec)

    def shutdown(self):
        self._stop_wav_rec()
        self.stop()

    # ------------------------------------------------------------------ polling
    def take_spectra(self) -> list[np.ndarray]:
        with self._lock:
            out = list(self._spectra)
            self._spectra.clear()
        return out

    @property
    def signal_level_db(self) -> float:
        return self.demod.level_db if self.demod else -200.0

    # ------------------------------------------------------------------ internals
    def _stop_iq_rec(self):
        if self.iq_rec is not None:
            self.iq_rec.close()
            self.iq_rec = None

    def _stop_wav_rec(self):
        if self.wav_rec is not None:
            self.wav_rec.close()
            self.wav_rec = None

    def _new_demod(self):
        s = self.source
        if s is None:
            return
        self.demod = Demodulator(s.sample_rate, self.mode, self.listen_freq - s.center_freq,
                                 self.bandwidth)
        self.demod.squelch_db = self.squelch_db
        if self.audio:
            self.audio.clear()

    def _retune_demod(self):
        if self.demod and self.source:
            self.demod.set_offset(self.listen_freq - self.source.center_freq)
            self.decoders.reset()

    def _run(self):
        src = self.source
        try:
            src.start()
            last_psd = 0.0
            while self._running:
                while True:
                    try:
                        self._cmds.get_nowait()()
                    except queue.Empty:
                        break
                fs = src.sample_rate
                n = max(16384, int(fs * 0.02)) // 1024 * 1024   # ~20 ms per block
                iq = src.read(n)

                if self.iq_rec is not None:
                    self.iq_rec.push(iq)

                adsb = self.adsb
                if adsb is not None:
                    adsb.process(iq, fs, src.center_freq)
                ais = self.ais
                if ais is not None:
                    ais.process(iq, fs, src.center_freq)
                scanner = self.scanner
                if scanner is not None:
                    scanner.step(self, src, iq)

                now = time.monotonic()
                if now - last_psd >= 1.0 / self.fps:
                    last_psd = now
                    p = psd_db(iq, self.fft_size)
                    if p is not None:
                        with self._lock:
                            self._spectra.append(p)
                    self.overload = bool(np.max(np.abs(iq.view(np.float32))) > 0.98)

                if self.listening and self.demod is not None:
                    off = self.listen_freq - src.center_freq
                    if abs(off) < fs / 2:
                        audio = self.demod.process(iq)
                        self.decoders.process(self.demod, audio)
                    else:
                        audio = np.zeros(int(n * AUDIO_RATE / fs), np.float32)
                    if self.audio:
                        self.audio.write(audio)
                    if self.wav_rec is not None:
                        self.wav_rec.push(audio)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        finally:
            try:
                src.stop()
            except Exception:
                pass
            self._running = False
