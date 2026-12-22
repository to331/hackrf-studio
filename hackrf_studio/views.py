"""Spectrum plot + waterfall, sharing one frequency axis (in MHz)."""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

pg.setConfigOptions(imageAxisOrder="row-major", antialias=False)


class SpectrumView(QtWidgets.QWidget):
    """Emits `tuneRequested(hz)` when the user clicks or drags the tuning line."""

    tuneRequested = QtCore.Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.center = 100e6
        self.rate = 2.4e6
        self.nbins = 0
        self.history = 400
        self.avg_alpha = 0.4
        self.avg: np.ndarray | None = None
        self.peak: np.ndarray | None = None
        self.peak_hold = False
        self.wf: np.ndarray | None = None
        self._x = None

        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)

        # --- spectrum ---------------------------------------------------------
        self.spec = pg.PlotWidget()
        self.spec.setLabel("left", "Power", units="dBFS")
        self.spec.setLabel("bottom", "Frequency (MHz)")
        self.spec.showGrid(x=True, y=True, alpha=0.25)
        self.spec.setYRange(-110, -10)
        self.spec.setMouseEnabled(x=True, y=False)
        self.spec.getPlotItem().getAxis("bottom").enableAutoSIPrefix(False)
        self.curve = self.spec.plot(pen=pg.mkPen("#4fc3f7", width=1), fillLevel=-200,
                                    brush=pg.mkBrush(79, 195, 247, 40))
        self.peak_curve = self.spec.plot(pen=pg.mkPen("#ffb74d", width=1))
        self.channel = pg.LinearRegionItem(movable=False, brush=pg.mkBrush(255, 255, 255, 30),
                                           pen=pg.mkPen(None))
        self.channel.setZValue(-10)
        self.spec.addItem(self.channel)
        self.tune_line = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#ff5252", width=1.5),
                                         hoverPen=pg.mkPen("#ff8a80", width=3))
        self.tune_line.sigPositionChangeFinished.connect(
            lambda l: self.tuneRequested.emit(l.value() * 1e6))
        self.spec.addItem(self.tune_line)
        split.addWidget(self.spec)

        # --- waterfall --------------------------------------------------------
        self.wfw = pg.PlotWidget()
        self.wfw.hideAxis("left")
        self.wfw.setMouseEnabled(x=True, y=False)
        self.wfw.setXLink(self.spec)
        self.wfw.getPlotItem().getAxis("bottom").enableAutoSIPrefix(False)
        self.img = pg.ImageItem()
        self.img.setColorMap(pg.colormap.get("inferno"))
        self.wfw.addItem(self.img)
        self.wf_line = pg.InfiniteLine(angle=90, movable=False,
                                       pen=pg.mkPen((255, 82, 82, 140), width=1, style=QtCore.Qt.DashLine))
        self.wfw.addItem(self.wf_line)
        self.wf_levels = (-100.0, -40.0)
        split.addWidget(self.wfw)
        split.setSizes([300, 500])

        for w in (self.spec, self.wfw):
            w.scene().sigMouseClicked.connect(lambda ev, w=w: self._clicked(ev, w))

    # ------------------------------------------------------------------ setup
    def set_band(self, center: float, rate: float, nbins: int | None = None):
        changed = (nbins is not None and nbins != self.nbins) or rate != self.rate
        moved = center != self.center
        self.center, self.rate = center, rate
        if nbins is not None:
            self.nbins = nbins
        if self.nbins:
            self._x = (center + (np.arange(self.nbins) - self.nbins / 2) * rate / self.nbins) / 1e6
        if changed or moved or self.wf is None:
            self.avg = None
            self.peak = None
            self.wf = np.full((self.history, max(self.nbins, 1)), self.wf_levels[0], np.float32)
            self._place_image()
            lo, hi = (center - rate / 2) / 1e6, (center + rate / 2) / 1e6
            self.spec.setXRange(lo, hi, padding=0)
            self.spec.setLimits(xMin=lo, xMax=hi)
            self.wfw.setLimits(xMin=lo, xMax=hi)

    def _place_image(self):
        lo = (self.center - self.rate / 2) / 1e6
        self.img.setRect(QtCore.QRectF(lo, 0, self.rate / 1e6, self.history))
        self.wfw.setYRange(0, self.history, padding=0)

    def set_channel(self, listen_hz: float, bw_hz: float, mode: str):
        f = listen_hz / 1e6
        if mode == "USB":
            lo, hi = f, f + bw_hz / 1e6
        elif mode == "LSB":
            lo, hi = f - bw_hz / 1e6, f
        else:
            lo, hi = f - bw_hz / 2e6, f + bw_hz / 2e6
        self.channel.setRegion((lo, hi))
        if not self.tune_line.moving:
            self.tune_line.setValue(f)
        self.wf_line.setValue(f)

    def set_levels(self, lo: float, hi: float):
        self.wf_levels = (lo, hi)
        self.spec.setYRange(lo - 10, hi + 10)

    def set_history(self, rows: int):
        self.history = rows
        self.wf = None
        self.set_band(self.center, self.rate)

    def reset_peak(self):
        self.peak = None

    # ------------------------------------------------------------------ data
    def push(self, spectra: list[np.ndarray]):
        if not spectra:
            return
        if spectra[-1].size != self.nbins:
            self.set_band(self.center, self.rate, spectra[-1].size)
        spectra = [p for p in spectra if p.size == self.nbins]     # skip rows from before an FFT size change
        for p in spectra:
            if self.avg is None:
                self.avg = p.copy()
            else:
                self.avg += self.avg_alpha * (p - self.avg)
        k = min(len(spectra), self.history)                          # scroll once per batch, not per row
        self.wf[:-k] = self.wf[k:]
        self.wf[-k:] = spectra[-k:]
        self.curve.setData(self._x, self.avg)
        if self.peak_hold:
            self.peak = self.avg.copy() if self.peak is None else np.maximum(self.peak, self.avg)
            self.peak_curve.setData(self._x, self.peak)
        else:
            self.peak_curve.setData([], [])
        self.img.setImage(self.wf, autoLevels=False, levels=self.wf_levels)
        self._place_image()

    def auto_levels(self) -> tuple[float, float] | None:
        if self.avg is None:
            return None
        floor = float(np.percentile(self.avg, 20))
        top = float(np.max(self.avg))
        return floor - 5, max(top + 5, floor + 30)

    # ------------------------------------------------------------------ mouse
    def _clicked(self, ev, w):
        if ev.button() != QtCore.Qt.LeftButton or ev.double():
            return
        vb = w.getPlotItem().vb
        if not vb.sceneBoundingRect().contains(ev.scenePos()):
            return
        x = vb.mapSceneToView(ev.scenePos()).x()
        self.tuneRequested.emit(x * 1e6)
