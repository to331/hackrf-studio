"""Scanner tab: pick what to scan, watch hits."""
from __future__ import annotations

import csv
import datetime as _dt

from PySide6 import QtCore, QtWidgets

from .dsp import MODES
from .scanner import Channel, Scanner, channels_from_presets

CUSTOM = "Custom range…"


class ScannerView(QtWidgets.QWidget):
    startRequested = QtCore.Signal(object)       # Scanner
    stopRequested = QtCore.Signal()
    tuneRequested = QtCore.Signal(object)        # Channel

    def __init__(self, groups_provider, settings: QtCore.QSettings, parent=None):
        super().__init__(parent)
        self.groups_provider = groups_provider    # () -> [(name, [Preset])]
        self.settings = settings
        self.scanner: Scanner | None = None

        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        top = QtWidgets.QGroupBox("What to scan")
        g = QtWidgets.QGridLayout(top)
        self.what = QtWidgets.QComboBox()
        self.what.currentIndexChanged.connect(self._what_changed)
        g.addWidget(self.what, 0, 0, 1, 6)
        self.lo = QtWidgets.QDoubleSpinBox()
        self.hi = QtWidgets.QDoubleSpinBox()
        for w in (self.lo, self.hi):
            w.setRange(1.0, 6000.0)
            w.setDecimals(4)
            w.setSuffix(" MHz")
        self.lo.setValue(float(settings.value("scan_lo", 462.5625)))
        self.hi.setValue(float(settings.value("scan_hi", 467.7125)))
        self.step = QtWidgets.QDoubleSpinBox()
        self.step.setRange(1.0, 1000.0)
        self.step.setDecimals(3)
        self.step.setSuffix(" kHz")
        self.step.setValue(float(settings.value("scan_step", 12.5)))
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems([m for m in MODES])
        self.mode.setCurrentText(str(settings.value("scan_mode", "NFM")))
        self.custom_row = [QtWidgets.QLabel("From"), self.lo, QtWidgets.QLabel("to"), self.hi,
                           QtWidgets.QLabel("step"), self.step, QtWidgets.QLabel("mode"), self.mode]
        row = QtWidgets.QHBoxLayout()
        for w in self.custom_row:
            row.addWidget(w)
        row.addStretch(1)
        g.addLayout(row, 1, 0, 1, 6)
        self.info = QtWidgets.QLabel("")
        self.info.setStyleSheet("color: gray")
        g.addWidget(self.info, 2, 0, 1, 6)
        v.addWidget(top)

        ctl = QtWidgets.QHBoxLayout()
        self.run_btn = QtWidgets.QPushButton("▶ Start scanning")
        self.run_btn.setCheckable(True)
        self.run_btn.toggled.connect(self._toggled)
        ctl.addWidget(self.run_btn)
        self.hold_btn = QtWidgets.QPushButton("Hold")
        self.hold_btn.setCheckable(True)
        self.hold_btn.setToolTip("Stay on the current channel")
        self.hold_btn.toggled.connect(lambda on: self.scanner and setattr(self.scanner, "hold", on))
        self.skip_btn = QtWidgets.QPushButton("Skip")
        self.skip_btn.setToolTip("Move on now and ignore this channel for 10 seconds")
        self.skip_btn.clicked.connect(lambda: self.scanner and setattr(self.scanner, "skip", True))
        self.lock_btn = QtWidgets.QPushButton("Lock out")
        self.lock_btn.setToolTip("Never stop on this channel again (until the scan is restarted)")
        self.lock_btn.clicked.connect(self._lockout)
        for b in (self.hold_btn, self.skip_btn, self.lock_btn):
            ctl.addWidget(b)
        ctl.addSpacing(16)
        ctl.addWidget(QtWidgets.QLabel("Stop when a channel is"))
        self.thr = QtWidgets.QSpinBox()
        self.thr.setRange(3, 40)
        self.thr.setSuffix(" dB")
        self.thr.setValue(int(settings.value("scan_thr", 10)))
        self.thr.setToolTip("How far above the noise a channel must be to count as busy")
        self.thr.valueChanged.connect(lambda x: self.scanner and setattr(self.scanner, "threshold_db", float(x)))
        ctl.addWidget(self.thr)
        ctl.addWidget(QtWidgets.QLabel("above noise; wait"))
        self.hang = QtWidgets.QDoubleSpinBox()
        self.hang.setRange(0.0, 15.0)
        self.hang.setSingleStep(0.5)
        self.hang.setSuffix(" s")
        self.hang.setValue(float(settings.value("scan_hang", 2.0)))
        self.hang.setToolTip("How long to stay after the channel goes quiet (for replies)")
        self.hang.valueChanged.connect(lambda x: self.scanner and setattr(self.scanner, "hang_s", float(x)))
        ctl.addWidget(self.hang)
        ctl.addWidget(QtWidgets.QLabel("after it goes quiet"))
        ctl.addStretch(1)
        v.addLayout(ctl)

        self.status = QtWidgets.QLabel("Not scanning")
        f = self.status.font()
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.status.setFont(f)
        v.addWidget(self.status)

        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(QtWidgets.QLabel("Activity log (double-click to listen):"))
        bar.addStretch(1)
        exp = QtWidgets.QPushButton("Export CSV…")
        exp.clicked.connect(self._export)
        clr = QtWidgets.QPushButton("Clear")
        clr.clicked.connect(lambda: self.table.setRowCount(0))
        bar.addWidget(exp)
        bar.addWidget(clr)
        v.addLayout(bar)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Time", "MHz", "Channel", "Mode", "Strength (dB)", "Seconds"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(self._row_activated)
        v.addWidget(self.table, 1)
        self.reload_groups()

    # ------------------------------------------------------------------
    def reload_groups(self):
        cur = self.what.currentText()
        self.what.blockSignals(True)
        self.what.clear()
        for name, presets in self.groups_provider():
            n = len(channels_from_presets(presets))
            if n:
                self.what.addItem(f"{name} ({n} channels)", name)
        self.what.addItem(CUSTOM, None)
        i = self.what.findText(cur)
        saved = self.settings.value("scan_what", "")
        if i < 0 and saved:
            i = self.what.findData(saved)
        self.what.setCurrentIndex(max(0, i))
        self.what.blockSignals(False)
        self._what_changed()

    def _what_changed(self, _i=None):
        custom = self.what.currentData() is None
        for w in self.custom_row:
            w.setVisible(custom)
        chans = self.channels()
        text = f"{len(chans)} channels" + (
            f", {chans[0].freq / 1e6:.4f} to {chans[-1].freq / 1e6:.4f} MHz" if chans else "")
        if chans and chans[-1].freq - chans[0].freq > 1.5e6:
            text += ".  A higher sample rate checks more of them at once."
        self.info.setText(text)

    def channels(self) -> list[Channel]:
        name = self.what.currentData()
        if name is None:
            lo, hi = self.lo.value() * 1e6, self.hi.value() * 1e6
            step = self.step.value() * 1e3
            if hi < lo:
                lo, hi = hi, lo
            n = min(20000, int(round((hi - lo) / step)) + 1)
            mode = self.mode.currentText()
            bw = min(MODES[mode][1], step)
            return [Channel(lo + i * step, mode, bw, f"{(lo + i * step) / 1e6:.4f}") for i in range(n)]
        for gname, presets in self.groups_provider():
            if gname == name:
                return sorted(channels_from_presets(presets), key=lambda c: c.freq)
        return []

    def select(self, name: str | None, lo=None, hi=None, step=None, mode=None):
        """Pick a group (or a custom range) from outside, e.g. a right-click."""
        if name is not None:
            i = self.what.findData(name)
            if i >= 0:
                self.what.setCurrentIndex(i)
                return
        self.what.setCurrentIndex(self.what.count() - 1)
        if lo is not None:
            self.lo.setValue(lo / 1e6)
            self.hi.setValue(hi / 1e6)
            self.step.setValue(step / 1e3)
            if mode in MODES:
                self.mode.setCurrentText(mode)
        self._what_changed()

    def _toggled(self, on: bool):
        if not on:
            self.stopRequested.emit()
            return
        chans = self.channels()
        if not chans:
            self.set_running(None)
            return
        for k, val in (("scan_lo", self.lo.value()), ("scan_hi", self.hi.value()), ("scan_step", self.step.value()),
                       ("scan_mode", self.mode.currentText()), ("scan_thr", self.thr.value()),
                       ("scan_hang", self.hang.value()), ("scan_what", self.what.currentData() or "")):
            self.settings.setValue(k, val)
        label = self.what.currentText() if self.what.currentData() else \
            f"{self.lo.value():.4f}–{self.hi.value():.4f} MHz"
        sc = Scanner(chans, label, float(self.thr.value()), float(self.hang.value()))
        self.startRequested.emit(sc)

    def set_running(self, sc: Scanner | None):
        self.scanner = sc
        self.run_btn.blockSignals(True)
        self.run_btn.setChecked(sc is not None)
        self.run_btn.setText("■ Stop scanning" if sc else "▶ Start scanning")
        self.run_btn.blockSignals(False)
        self.hold_btn.setChecked(False)
        if sc is None:
            self.status.setText("Not scanning")

    def _lockout(self):
        sc = self.scanner
        if sc and sc.current:
            sc.lockout.add(sc.current.freq)
            sc.skip = True

    def refresh(self):
        sc = self.scanner
        if sc is None:
            return
        for hit in sc.take_new_hits():
            r = self.table.rowCount()
            self.table.insertRow(r)
            ts = _dt.datetime.fromtimestamp(hit["time"]).strftime("%H:%M:%S")
            vals = [ts, f"{hit['freq'] / 1e6:.4f}", hit["name"], hit["mode"], f"{hit['snr']:.0f}", ""]
            for c, val in enumerate(vals):
                self.table.setItem(r, c, QtWidgets.QTableWidgetItem(val))
            self.table.item(r, 0).setData(QtCore.Qt.UserRole, hit)
            self.table.scrollToBottom()
        # update the duration of the latest hits
        for r in range(max(0, self.table.rowCount() - 5), self.table.rowCount()):
            hit = self.table.item(r, 0).data(QtCore.Qt.UserRole)
            if isinstance(hit, dict):
                self.table.item(r, 5).setText(f"{hit['duration']:.0f}")
        st = sc.status()
        c = st["current"]
        if st["state"] == "listening" and c is not None:
            extra = " (hold)" if sc.hold else ""
            self.status.setText(f"🔊 {c.name}  {c.freq / 1e6:.4f} MHz {c.mode}  +{st['snr']:.0f} dB{extra}")
        else:
            where = f", tuning {st['window'] + 1} of {st['windows']}" if st["windows"] > 1 else ""
            self.status.setText(f"Scanning {sc.label}{where}  (pass {st['sweeps'] + 1})")

    def _row_activated(self, row, _col):
        hit = self.table.item(row, 0).data(QtCore.Qt.UserRole)
        if isinstance(hit, dict):
            self.tuneRequested.emit(Channel(hit["freq"], hit["mode"], 0.0, hit["name"]))

    def _export(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export scanner log", "scanner_log.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([self.table.horizontalHeaderItem(c).text() for c in range(self.table.columnCount())])
            for r in range(self.table.rowCount()):
                w.writerow([self.table.item(r, c).text() for c in range(self.table.columnCount())])
