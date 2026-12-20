"""HackRF Studio main window."""
from __future__ import annotations

import datetime as _dt
import os
import sys
import threading
import time

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__, updater
from .adsb import ADSB_FREQ, ADSB_RATE, AdsbReceiver, AdsbTracker
from .aircraft_view import AircraftView
from .audio import AudioOutput
from .catalog import find_nearest
from .decoders.ais import AIS_CENTER, AisReceiver
from .decoders.hub import auto_decoders
from .decoders_view import DecodersView
from .dsp import MODES
from .engine import RadioEngine
from .presets_view import Preset, PresetsView
from .scanner import Channel, Scanner
from .scanner_view import ScannerView
from .sources import (FileInfo, FileSource, HackRFSource, SimulatedSource, SourceError,
                      guess_dtype, inspect_file)
from .survey import guess_listen
from .survey_view import SurveyView
from .views import SpectrumView

AIS_RATE = 2e6
ICON = os.path.join(os.path.dirname(__file__), "web", "app_icon.png")

SAMPLE_RATES = [2e6, 4e6, 8e6, 10e6, 12.5e6, 16e6, 20e6]
STEPS = [("1 kHz", 1e3), ("5 kHz", 5e3), ("6.25 kHz", 6.25e3), ("8.33 kHz", 8.333e3),
         ("10 kHz", 10e3), ("12.5 kHz", 12.5e3), ("25 kHz", 25e3), ("100 kHz", 100e3),
         ("200 kHz", 200e3), ("1 MHz", 1e6)]


def fmt_hz(hz: float) -> str:
    return f"{hz / 1e6:,.6f} MHz"


def fmt_bw(hz: float) -> str:
    return f"{hz / 1e3:g} kHz"


class FrequencyBox(QtWidgets.QDoubleSpinBox):
    """MHz entry with a big font and a configurable step."""

    def __init__(self):
        super().__init__()
        self.setDecimals(6)
        self.setRange(1.0, 6000.0)
        self.setSuffix(" MHz")
        self.setKeyboardTracking(False)
        self.setAccelerated(True)
        f = self.font()
        f.setPointSize(f.pointSize() + 5)
        f.setBold(True)
        self.setFont(f)
        self.setMinimumHeight(36)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"HackRF Studio {__version__}  (receive only)")
        self.resize(1400, 860)
        self.settings = QtCore.QSettings("HackRFStudio", "HackRFStudio")

        self.audio = AudioOutput()
        self.engine = RadioEngine(self.audio)
        self.file_info: FileInfo | None = None

        self.view = SpectrumView()
        self.view.tuneRequested.connect(self.on_click_tune)
        self.tracker = AdsbTracker()
        hub = self.engine.decoders
        self.aircraft = AircraftView(self.tracker, self.settings, ships=hub.ais, aprs=hub.aprs)
        self.aircraft.startRequested.connect(self.start_adsb)
        self.aircraft.stopRequested.connect(self.stop_adsb)
        self.aircraft.aisStartRequested.connect(self.start_ais)
        self.aircraft.aisStopRequested.connect(self.stop_ais)
        self.decoders = DecodersView(self.settings)
        self.decoders.enabledChanged.connect(self.engine.decoders.set_enabled)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self.view, "Spectrum && waterfall")
        self.tabs.addTab(self.aircraft, "🗺 Map (aircraft, ships, APRS)")
        self.tabs.addTab(self.decoders, "📟 Decoders")
        self.setCentralWidget(self.tabs)
        self._ticks = 0
        self._scan_current = None

        self._build_controls()
        self.scanner_view = ScannerView(self.presets.groups, self.settings)
        self.scanner_view.startRequested.connect(self.start_scan)
        self.scanner_view.stopRequested.connect(self.stop_scan)
        self.scanner_view.tuneRequested.connect(self.on_scan_hit_tune)
        self.tabs.addTab(self.scanner_view, "🔎 Scanner")
        self.survey = SurveyView(self.presets.all_presets, self.settings)
        self.survey.deviceNeeded.connect(self.on_survey_needs_device)
        self.survey.tuneRequested.connect(self.on_survey_tune)
        self.tabs.addTab(self.survey, "📊 Band survey")
        if os.path.isfile(ICON):
            self.setWindowIcon(QtGui.QIcon(ICON))
        self._build_menu()
        self._build_status()
        self._load_settings()

        self._updateFound.connect(self._on_update_found)
        self._updateFailed.connect(self._on_update_failed)
        self._downloadProgress.connect(self._on_download_progress)
        self._downloadDone.connect(self._on_download_done)

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start(33)

        if not self.audio.available:
            self.status(f"No audio output available ({self.audio.error}). Spectrum still works.", 0)

        # quiet update check at most once a day
        last = float(self.settings.value("last_update_check", 0) or 0)
        if time.time() - last > 20 * 3600:
            QtCore.QTimer.singleShot(4000, lambda: self.check_updates(quiet=True))

    # ================================================================ UI build
    def _build_controls(self):
        panel = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(panel)
        v.setSpacing(8)

        # ---- Source --------------------------------------------------------
        g = QtWidgets.QGroupBox("Source")
        f = QtWidgets.QFormLayout(g)
        self.src_combo = QtWidgets.QComboBox()
        self.src_combo.addItems(["HackRF One", "Simulator (no hardware)"])
        f.addRow("Device", self.src_combo)
        self.rate_combo = QtWidgets.QComboBox()
        for r in SAMPLE_RATES:
            self.rate_combo.addItem(f"{r / 1e6:g} Msps", r)
        self.rate_combo.setToolTip("Bandwidth shown on screen. Higher rates use more CPU.\n"
                                   "8-10 Msps is a good default for HackRF.")
        self.rate_combo.currentIndexChanged.connect(self.on_rate)
        f.addRow("Sample rate", self.rate_combo)
        row = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton("▶ Start")
        self.start_btn.setCheckable(True)
        self.start_btn.toggled.connect(self.on_start_toggled)
        self.open_btn = QtWidgets.QPushButton("Open recording…")
        self.open_btn.clicked.connect(self.on_open_file)
        row.addWidget(self.start_btn)
        row.addWidget(self.open_btn)
        f.addRow(row)
        v.addWidget(g)

        # ---- Tuning --------------------------------------------------------
        g = QtWidgets.QGroupBox("Tuning")
        f = QtWidgets.QFormLayout(g)
        self.freq_box = FrequencyBox()
        self.freq_box.valueChanged.connect(lambda mhz: self.tune(mhz * 1e6, recenter=True))
        f.addRow(self.freq_box)
        self.step_combo = QtWidgets.QComboBox()
        for name, val in STEPS:
            self.step_combo.addItem(name, val)
        self.step_combo.currentIndexChanged.connect(
            lambda _: self.freq_box.setSingleStep(self.step_combo.currentData() / 1e6))
        f.addRow("Step (arrow keys / wheel)", self.step_combo)
        self.center_lbl = QtWidgets.QLabel("-")
        f.addRow("Hardware centre", self.center_lbl)
        v.addWidget(g)

        # ---- Gain ----------------------------------------------------------
        self.gain_group = g = QtWidgets.QGroupBox("RF gain (HackRF)")
        f = QtWidgets.QFormLayout(g)
        self.lna = self._slider(0, 40, 8, 16, lambda x: self.engine.set_gain("LNA", x), "dB")
        f.addRow("LNA (IF)", self.lna[0])
        self.vga = self._slider(0, 62, 2, 20, lambda x: self.engine.set_gain("VGA", x), "dB")
        f.addRow("VGA (baseband)", self.vga[0])
        self.amp = QtWidgets.QCheckBox("RF amp (+14 dB)")
        self.amp.setToolTip("Front-end amplifier. Leave off near strong transmitters:\n"
                            "too much signal can damage the HackRF input (max ~ -5 dBm).")
        self.amp.toggled.connect(lambda on: self.engine.set_gain("AMP", 14 if on else 0))
        f.addRow(self.amp)
        v.addWidget(g)

        # ---- Demodulator ---------------------------------------------------
        g = QtWidgets.QGroupBox("Listen")
        f = QtWidgets.QFormLayout(g)
        self.mode_combo = QtWidgets.QComboBox()
        self.mode_combo.addItems(list(MODES))
        self.mode_combo.setItemData(0, "Wideband FM (broadcast radio)", QtCore.Qt.ToolTipRole)
        self.mode_combo.setItemData(1, "Narrowband FM (two-way radio, ham, weather)", QtCore.Qt.ToolTipRole)
        self.mode_combo.setItemData(2, "AM (airband, shortwave broadcast)", QtCore.Qt.ToolTipRole)
        self.mode_combo.currentTextChanged.connect(self.on_mode)
        f.addRow("Mode", self.mode_combo)
        self.bw_combo = QtWidgets.QComboBox()
        self.bw_combo.activated.connect(self.on_bw)
        f.addRow("Bandwidth", self.bw_combo)
        self.vol = self._slider(0, 100, 1, 50, self.on_volume, "%")
        f.addRow("Volume", self.vol[0])
        self.sq = self._slider(-120, 0, 1, -120, lambda x: self.engine.set_squelch(
            -200.0 if x <= -120 else float(x)), "dB")
        self.sq[1].setToolTip("Mutes audio when the channel power is below this level.\n"
                              "Far left = squelch off.")
        f.addRow("Squelch", self.sq[0])
        self.meter = QtWidgets.QProgressBar()
        self.meter.setRange(-120, 0)
        self.meter.setFormat("%v dB")
        self.meter.setTextVisible(True)
        f.addRow("Channel level", self.meter)
        self.mute = QtWidgets.QCheckBox("Mute")
        self.mute.toggled.connect(lambda m: setattr(self.audio, "muted", m))
        f.addRow(self.mute)
        v.addWidget(g)

        # ---- Recording -----------------------------------------------------
        g = QtWidgets.QGroupBox("Record")
        f = QtWidgets.QFormLayout(g)
        self.fmt_combo = QtWidgets.QComboBox()
        self.fmt_combo.addItem("8-bit IQ (ci8, smallest)", "ci8")
        self.fmt_combo.addItem("32-bit float IQ (cf32)", "cf32")
        f.addRow("IQ format", self.fmt_combo)
        dir_row = QtWidgets.QHBoxLayout()
        self.dir_edit = QtWidgets.QLineEdit()
        b = QtWidgets.QPushButton("…")
        b.setFixedWidth(28)
        b.clicked.connect(self.on_pick_dir)
        dir_row.addWidget(self.dir_edit)
        dir_row.addWidget(b)
        f.addRow("Folder", dir_row)
        row = QtWidgets.QHBoxLayout()
        self.rec_iq_btn = QtWidgets.QPushButton("● Record IQ")
        self.rec_iq_btn.setCheckable(True)
        self.rec_iq_btn.toggled.connect(self.on_rec_iq)
        self.rec_wav_btn = QtWidgets.QPushButton("● Record audio")
        self.rec_wav_btn.setCheckable(True)
        self.rec_wav_btn.toggled.connect(self.on_rec_wav)
        row.addWidget(self.rec_iq_btn)
        row.addWidget(self.rec_wav_btn)
        f.addRow(row)
        self.rec_lbl = QtWidgets.QLabel("")
        self.rec_lbl.setWordWrap(True)
        f.addRow(self.rec_lbl)
        v.addWidget(g)

        # ---- Playback ------------------------------------------------------
        self.play_group = g = QtWidgets.QGroupBox("Playback")
        f = QtWidgets.QFormLayout(g)
        self.file_lbl = QtWidgets.QLabel("")
        self.file_lbl.setWordWrap(True)
        f.addRow(self.file_lbl)
        self.pos_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.pos_slider.setRange(0, 1000)
        self.pos_slider.sliderReleased.connect(
            lambda: self._file_src() and self._file_src().seek_fraction(self.pos_slider.value() / 1000))
        f.addRow("Position", self.pos_slider)
        row = QtWidgets.QHBoxLayout()
        self.pause_btn = QtWidgets.QPushButton("Pause")
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self.on_pause)
        self.loop_chk = QtWidgets.QCheckBox("Loop")
        self.loop_chk.setChecked(True)
        self.loop_chk.toggled.connect(lambda on: self._file_src() and setattr(self._file_src(), "loop", on))
        self.speed_combo = QtWidgets.QComboBox()
        for s in (0.25, 0.5, 1.0, 2.0):
            self.speed_combo.addItem(f"{s:g}×", s)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.currentIndexChanged.connect(self.on_speed)
        self.speed_combo.setToolTip("Waterfall speed. Audio is only correct at 1×.")
        row.addWidget(self.pause_btn)
        row.addWidget(self.loop_chk)
        row.addWidget(self.speed_combo)
        f.addRow(row)
        close_btn = QtWidgets.QPushButton("Close recording")
        close_btn.clicked.connect(self.on_close_file)
        f.addRow(close_btn)
        g.setVisible(False)
        v.addWidget(g)

        # ---- Display -------------------------------------------------------
        g = QtWidgets.QGroupBox("Display")
        f = QtWidgets.QFormLayout(g)
        self.fft_combo = QtWidgets.QComboBox()
        for n in (1024, 2048, 4096, 8192, 16384):
            self.fft_combo.addItem(str(n), n)
        self.fft_combo.setCurrentIndex(1)
        self.fft_combo.currentIndexChanged.connect(
            lambda _: self.engine.set_fft_size(self.fft_combo.currentData()))
        f.addRow("FFT size", self.fft_combo)
        self.avg_slider = self._slider(1, 100, 1, 40, lambda x: setattr(self.view, "avg_alpha", x / 100), "%")
        self.avg_slider[1].setToolTip("Lower = smoother spectrum line")
        f.addRow("Response", self.avg_slider[0])
        self.lo_slider = self._slider(-140, 0, 1, -100, lambda _: self.on_levels(), "dB")
        self.hi_slider = self._slider(-140, 0, 1, -40, lambda _: self.on_levels(), "dB")
        f.addRow("Floor", self.lo_slider[0])
        f.addRow("Ceiling", self.hi_slider[0])
        row = QtWidgets.QHBoxLayout()
        auto = QtWidgets.QPushButton("Auto levels")
        auto.clicked.connect(self.on_auto_levels)
        self.peak_chk = QtWidgets.QCheckBox("Peak hold")
        self.peak_chk.toggled.connect(self.on_peak)
        row.addWidget(auto)
        row.addWidget(self.peak_chk)
        f.addRow(row)
        v.addWidget(g)
        v.addStretch(1)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(340)
        dock = QtWidgets.QDockWidget("Controls")
        dock.setObjectName("controls")
        dock.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable | QtWidgets.QDockWidget.DockWidgetFloatable)
        dock.setWidget(scroll)
        self.addDockWidget(QtCore.Qt.LeftDockWidgetArea, dock)

        self.presets = PresetsView()
        self.presets.presetActivated.connect(self.on_preset)
        self.presets.addRequested.connect(self.on_add_preset)
        self.presets.scanGroupRequested.connect(self.on_scan_group)
        self.presets.scanPresetRequested.connect(self.on_scan_preset)
        self.presets.recordRequested.connect(self.on_record_preset)
        self.presets.surveyRequested.connect(self.on_survey_range)
        pdock = QtWidgets.QDockWidget("Frequencies")
        pdock.setObjectName("presets")
        pdock.setFeatures(QtWidgets.QDockWidget.DockWidgetMovable | QtWidgets.QDockWidget.DockWidgetFloatable
                          | QtWidgets.QDockWidget.DockWidgetClosable)
        pdock.setWidget(self.presets)
        pdock.setMinimumWidth(300)
        self.addDockWidget(QtCore.Qt.RightDockWidgetArea, pdock)
        self.presets_dock = pdock

        # keyboard shortcuts
        QtGui.QShortcut(QtGui.QKeySequence("Space"), self, activated=self.start_btn.toggle)
        QtGui.QShortcut(QtGui.QKeySequence("M"), self, activated=self.mute.toggle)

    def _slider(self, lo, hi, step, val, cb, unit):
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        s = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        s.setRange(lo // step, hi // step)
        lbl = QtWidgets.QLabel()
        lbl.setMinimumWidth(52)

        def changed(i):
            x = i * step
            lbl.setText(f"{x} {unit}")
            cb(x)
        s.valueChanged.connect(changed)
        s.setValue(val // step)
        lbl.setText(f"{val} {unit}")
        h.addWidget(s)
        h.addWidget(lbl)
        return w, s, step

    def _build_menu(self):
        mb = self.menuBar()
        m = mb.addMenu("&File")
        m.addAction("Open recording…", self.on_open_file, QtGui.QKeySequence("Ctrl+O"))
        m.addAction("Open recordings folder", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(self.dir_edit.text())))
        m.addSeparator()
        m.addAction("Quit", self.close, QtGui.QKeySequence("Ctrl+Q"))
        h = mb.addMenu("&Help")
        h.addAction("Check for updates…", lambda: self.check_updates(quiet=False))
        h.addAction("Release notes on GitHub", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl(updater.RELEASES_PAGE)))
        h.addSeparator()
        h.addAction("About HackRF Studio", self.on_about)

    def on_about(self):
        QtWidgets.QMessageBox.about(
            self, "About HackRF Studio",
            f"<b>HackRF Studio {__version__}</b><br>Receive-only spectrum, listening, recording, "
            f"decoding (RDS, APRS, AIS, ADS-B, SAME, tones, Morse), scanning and band-survey app "
            f"for the HackRF One.<br><br>"
            f"<a href='https://github.com/{updater.REPO}'>github.com/{updater.REPO}</a>")

    # ---- updates -------------------------------------------------------------
    _updateFound = QtCore.Signal(object, bool)
    _updateFailed = QtCore.Signal(str, bool)
    _downloadProgress = QtCore.Signal(int, int)
    _downloadDone = QtCore.Signal(str, str)

    def check_updates(self, quiet: bool):
        if getattr(self, "_checking", False):
            return
        self._checking = True
        if not quiet:
            self.status("Checking for updates…")

        def work():
            try:
                rel = updater.latest_release()
                self._updateFound.emit(rel, quiet)
            except Exception as e:
                self._updateFailed.emit(f"{type(e).__name__}: {e}", quiet)
        threading.Thread(target=work, daemon=True).start()

    def _on_update_failed(self, msg: str, quiet: bool):
        self._checking = False
        if not quiet:
            QtWidgets.QMessageBox.warning(self, "Check for updates", f"Couldn't reach GitHub.\n\n{msg}")

    def _on_update_found(self, rel, quiet: bool):
        self._checking = False
        self.settings.setValue("last_update_check", time.time())
        if not updater.is_newer(rel.version):
            if not quiet:
                QtWidgets.QMessageBox.information(
                    self, "Check for updates", f"You have the latest version ({__version__}).")
            return
        notes = rel.notes[:1500] or "(no notes)"
        if not (updater.is_frozen() and os.name == "nt" and rel.asset_url):
            r = QtWidgets.QMessageBox.question(
                self, "Update available",
                f"HackRF Studio {rel.version} is available (you have {__version__}).\n\n{notes}\n\n"
                "Open the download page?")
            if r == QtWidgets.QMessageBox.Yes:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl(rel.page_url))
            return
        size = f" ({rel.asset_size / 1e6:.0f} MB)" if rel.asset_size else ""
        r = QtWidgets.QMessageBox.question(
            self, "Update available",
            f"HackRF Studio {rel.version} is available (you have {__version__}).\n\n{notes}\n\n"
            f"Download{size} and install it now? The app restarts when it's done.")
        if r == QtWidgets.QMessageBox.Yes:
            self._start_download(rel)

    def _start_download(self, rel):
        self._dl_cancel = False
        dlg = QtWidgets.QProgressDialog("Downloading update…", "Cancel", 0, 100, self)
        dlg.setWindowTitle("HackRF Studio update")
        dlg.setWindowModality(QtCore.Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.canceled.connect(lambda: setattr(self, "_dl_cancel", True))
        self._dl_dialog = dlg
        dest = os.path.join(updater.tempfile.gettempdir(), updater.ASSET_NAME)

        def work():
            try:
                updater.download(rel.asset_url, dest,
                                 progress=lambda d, t: self._downloadProgress.emit(d, t),
                                 cancelled=lambda: self._dl_cancel)
                new_dir = updater.prepare_update(dest)
                self._downloadDone.emit(new_dir, "")
            except Exception as e:
                self._downloadDone.emit("", f"{type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _on_download_progress(self, done: int, total: int):
        if total:
            self._dl_dialog.setValue(int(done * 100 / total))
            self._dl_dialog.setLabelText(f"Downloading update… {done / 1e6:.0f} of {total / 1e6:.0f} MB")

    def _on_download_done(self, new_dir: str, err: str):
        self._dl_dialog.close()
        if err:
            if not self._dl_cancel:
                QtWidgets.QMessageBox.warning(self, "Update failed", err)
            return
        try:
            updater.launch_installer_and_quit(new_dir)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Update failed", f"{type(e).__name__}: {e}")
            return
        self.close()

    def _build_status(self):
        sb = self.statusBar()
        self.ovl_lbl = QtWidgets.QLabel("")
        self.ovl_lbl.setStyleSheet("color: #ff5252; font-weight: bold")
        sb.addPermanentWidget(self.ovl_lbl)

    def status(self, msg: str, ms: int = 6000):
        self.statusBar().showMessage(msg, ms)

    # ================================================================ settings
    def _load_settings(self):
        s = self.settings
        if s.value("geometry"):
            self.restoreGeometry(s.value("geometry"))
        self.dir_edit.setText(s.value("rec_dir", os.path.join(os.path.expanduser("~"), "HackRF Recordings")))
        self.rate_combo.blockSignals(True)
        self.rate_combo.setCurrentIndex(int(s.value("rate_idx", 3)))
        self.rate_combo.blockSignals(False)
        self.step_combo.setCurrentIndex(int(s.value("step_idx", 7)))
        self.freq_box.setSingleStep(self.step_combo.currentData() / 1e6)
        self.mode_combo.setCurrentText(s.value("mode", "WFM"))
        self.on_mode(self.mode_combo.currentText())
        self.lna[1].setValue(int(s.value("lna", 16)) // 8)
        self.vga[1].setValue(int(s.value("vga", 20)) // 2)
        self.vol[1].setValue(int(s.value("vol", 50)))
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(float(s.value("freq", 100.1e6)) / 1e6)
        self.freq_box.blockSignals(False)
        self.engine.listen_freq = self.freq_box.value() * 1e6
        self._sync_view()

    def _save_settings(self):
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("rec_dir", self.dir_edit.text())
        s.setValue("rate_idx", self.rate_combo.currentIndex())
        s.setValue("step_idx", self.step_combo.currentIndex())
        s.setValue("mode", self.mode_combo.currentText())
        s.setValue("lna", self.lna[1].value() * 8)
        s.setValue("vga", self.vga[1].value() * 2)
        s.setValue("vol", self.vol[1].value())
        s.setValue("freq", self.engine.listen_freq)

    # ================================================================ actions
    def _file_src(self) -> FileSource | None:
        s = self.engine.source
        return s if isinstance(s, FileSource) else None

    def on_start_toggled(self, on: bool):
        if not on:
            self._stop_recordings()
            if self.engine.adsb is not None:
                self.stop_adsb()
            if self.engine.ais is not None:
                self.stop_ais()
            if self.engine.scanner is not None:
                self.stop_scan()
            self.engine.stop()
            self.start_btn.setText("▶ Start")
            self.status("Stopped")
            return
        if self.survey.is_running():
            self.survey.stop()
        rate = self.rate_combo.currentData()
        listen = self.engine.listen_freq
        center = listen - self._tune_offset()
        try:
            if self.file_info is not None:
                src = FileSource(self.file_info, loop=self.loop_chk.isChecked())
            elif self.src_combo.currentIndex() == 0:
                src = HackRFSource(rate, center)
                src.set_gain("LNA", self.lna[1].value() * 8)
                src.set_gain("VGA", self.vga[1].value() * 2)
                src.set_gain("AMP", 14 if self.amp.isChecked() else 0)
            else:
                src = SimulatedSource(min(rate, 4e6), center)
                if self.tracker.home:
                    src.adsb_home = self.tracker.home
        except SourceError as e:
            QtWidgets.QMessageBox.warning(self, "Can't start", str(e))
            self.start_btn.blockSignals(True)
            self.start_btn.setChecked(False)
            self.start_btn.blockSignals(False)
            return
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Can't start", f"{type(e).__name__}: {e}")
            self.start_btn.blockSignals(True)
            self.start_btn.setChecked(False)
            self.start_btn.blockSignals(False)
            return
        if isinstance(src, FileSource) and abs(listen - src.center_freq) >= src.sample_rate / 2:
            self.engine.listen_freq = src.center_freq + self._tune_offset()
        self.engine.start(src)
        self.start_btn.setText("■ Stop")
        self.status(f"Receiving from {src.name}")
        self._sync_view()

    def _tune_offset(self) -> float:
        # Keep the HackRF's centre (DC) spike just outside the channel we listen to.
        return self._bandwidth() / 2 + 100e3

    def _bandwidth(self) -> float:
        bw = self.bw_combo.currentData()
        return float(bw) if bw else float(MODES[self.mode_combo.currentText()][1])

    def tune(self, hz: float, recenter: bool):
        """Listen at `hz`. Retunes the hardware when needed (live source only)."""
        if self.engine.adsb is not None and abs(hz - ADSB_FREQ) > 1:
            self.stop_adsb()
        if self.engine.ais is not None:
            self.stop_ais()
        if self.engine.scanner is not None:
            self.stop_scan()
        src = self.engine.source
        self.engine.set_listen_freq(hz)
        if src is not None and src.can_tune:
            half = src.sample_rate / 2
            off = hz - src.center_freq
            if recenter or abs(off) > 0.9 * half or abs(off) < self._bandwidth() / 2:
                new_center = hz - self._tune_offset()
                self.engine.set_center_freq(new_center)
                src.center_freq = new_center  # for immediate display; radio thread applies it
        elif src is None:
            pass
        self.engine.listen_freq = hz
        self._sync_view()

    def on_click_tune(self, hz: float):
        step = self.step_combo.currentData()
        hz = round(hz / step) * step
        src = self.engine.source
        if src is not None and abs(hz - src.center_freq) >= src.sample_rate / 2:
            return
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(hz / 1e6)
        self.freq_box.blockSignals(False)
        self.tune(hz, recenter=False)

    def on_preset(self, p: Preset):
        if p.mode == "ADSB":
            self.aircraft.set_running(True)
            self.start_adsb()
            return
        if p.mode == "AIS":
            self.start_ais()
            return
        if self.engine.adsb is not None:
            self.stop_adsb()
        if self.engine.ais is not None:
            self.stop_ais()
        if self.engine.scanner is not None:
            self.stop_scan()
        src = self.engine.source
        if isinstance(src, FileSource):
            if abs(p.freq - src.center_freq) >= src.sample_rate / 2:
                self.status("That frequency isn't in this recording. Close the recording to tune the HackRF.")
                return
        if p.rate and (src is None or src.can_set_rate):
            i = min(range(self.rate_combo.count()), key=lambda k: abs(self.rate_combo.itemData(k) - p.rate))
            self.rate_combo.setCurrentIndex(i)
        if p.mode in MODES:
            if self.mode_combo.currentText() != p.mode:
                self.mode_combo.setCurrentText(p.mode)
            if p.bw:
                i = self.bw_combo.findData(p.bw)
                if i < 0:
                    self.bw_combo.addItem(fmt_bw(p.bw), p.bw)
                    i = self.bw_combo.count() - 1
                self.bw_combo.setCurrentIndex(i)
                self.on_bw(i)
            self.decoders.set_mode(p.mode)
            self.decoders.set_selection(auto_decoders(p.mode, p.dec))
        if self.tabs.currentWidget() not in (self.view, self.decoders):
            self.tabs.setCurrentWidget(self.view)
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(p.freq / 1e6)
        self.freq_box.blockSignals(False)
        self.tune(p.freq, recenter=True)
        msg = f"{p.name}: {fmt_hz(p.freq)}"
        if p.mode == "VIEW":
            msg += " (spectrum view)"
        if src is None:
            msg += ". Press Start to receive."
        self.status(msg)

    def on_add_preset(self):
        f = self.engine.listen_freq
        mode = self.mode_combo.currentText()
        name, ok = QtWidgets.QInputDialog.getText(self, "Save frequency", f"Name for {fmt_hz(f)} ({mode}):",
                                                  text=f"{f / 1e6:.4f} MHz {mode}")
        if ok and name.strip():
            self.presets.add_user(Preset(f, mode, name.strip(), bw=self._bandwidth()))

    # ---- ADS-B ---------------------------------------------------------------
    def start_adsb(self):
        self.tabs.setCurrentWidget(self.aircraft)
        src = self.engine.source
        if isinstance(src, FileSource):
            if not AdsbReceiver.supported(src.sample_rate, src.center_freq):
                QtWidgets.QMessageBox.warning(
                    self, "ADS-B", "This recording isn't centred on 1090 MHz at 2, 4 or 8 Msps, "
                    "so it can't be decoded. Close it to use the HackRF.")
                self.aircraft.set_running(False)
                return
        else:
            self.rate_combo.blockSignals(True)
            self.rate_combo.setCurrentIndex(self.rate_combo.findData(ADSB_RATE))
            self.rate_combo.blockSignals(False)
            self.engine.listen_freq = ADSB_FREQ
            if src is None:
                self.start_btn.setChecked(True)
                src = self.engine.source
                if src is None:
                    self.aircraft.set_running(False)
                    return
            if src.sample_rate != ADSB_RATE:
                self.engine.set_sample_rate(ADSB_RATE)
                src.sample_rate = ADSB_RATE
            self.engine.set_center_freq(ADSB_FREQ)
            src.center_freq = ADSB_FREQ
            if isinstance(src, HackRFSource):
                # ADS-B is weak and bursty: more gain than for broadcast FM
                self.lna[1].setValue(32 // 8)
                self.vga[1].setValue(40 // 2)
                self.amp.setChecked(True)
            if isinstance(src, SimulatedSource):
                src.adsb_home = self.tracker.home or src.adsb_home
        self.engine.listen_freq = ADSB_FREQ
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(ADSB_FREQ / 1e6)
        self.freq_box.blockSignals(False)
        self.engine.listening = False
        self.audio.clear()
        self.engine.adsb = AdsbReceiver(self.tracker)
        self.aircraft.set_running(True)
        self._sync_view()
        self.status("ADS-B receiver running on 1090 MHz. Aircraft appear within a few seconds of being heard.")

    def stop_adsb(self):
        self.engine.adsb = None
        self.engine.listening = self.speed_combo.currentData() == 1.0
        self.aircraft.set_running(False)

    # ---- AIS (ships) -----------------------------------------------------------
    def start_ais(self):
        self.tabs.setCurrentWidget(self.aircraft)
        if self.engine.adsb is not None:
            self.stop_adsb()
        if self.engine.scanner is not None:
            self.stop_scan()
        src = self.engine.source
        if isinstance(src, FileSource):
            if not AisReceiver.supported(src.sample_rate, src.center_freq):
                QtWidgets.QMessageBox.warning(
                    self, "AIS", "This recording doesn't include both AIS channels (161.975 and 162.025 MHz). "
                    "Close it to use the HackRF.")
                self.aircraft.set_ais_running(False)
                return
        else:
            self.rate_combo.blockSignals(True)
            self.rate_combo.setCurrentIndex(self.rate_combo.findData(AIS_RATE))
            self.rate_combo.blockSignals(False)
            self.engine.listen_freq = 162.0e6
            if src is None:
                self.start_btn.setChecked(True)
                src = self.engine.source
                if src is None:
                    self.aircraft.set_ais_running(False)
                    return
            if src.sample_rate != AIS_RATE and src.can_set_rate:
                self.engine.set_sample_rate(AIS_RATE)
                src.sample_rate = AIS_RATE
            self.engine.set_center_freq(AIS_CENTER)
            src.center_freq = AIS_CENTER
            if isinstance(src, HackRFSource):
                self.lna[1].setValue(32 // 8)
                self.vga[1].setValue(30 // 2)
        self.engine.listen_freq = 162.0e6
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(162.0)
        self.freq_box.blockSignals(False)
        self.engine.listening = False
        self.audio.clear()
        self.engine.ais = AisReceiver(self.engine.decoders.ais, self.engine.decoders.emit)
        self.aircraft.set_ais_running(True)
        self._sync_view()
        self.status("AIS receiver running on 161.975 and 162.025 MHz. Ships near the coast or big lakes "
                    "and rivers show up within a few minutes.")

    def stop_ais(self):
        self.engine.ais = None
        self.engine.listening = self.speed_combo.currentData() == 1.0
        self.aircraft.set_ais_running(False)

    # ---- scanner ---------------------------------------------------------------
    def start_scan(self, sc: Scanner):
        src = self.engine.source
        if isinstance(src, FileSource):
            QtWidgets.QMessageBox.information(self, "Scanner", "Close the recording to scan with the HackRF.")
            self.scanner_view.set_running(None)
            return
        if self.engine.adsb is not None:
            self.stop_adsb()
        if self.engine.ais is not None:
            self.stop_ais()
        if src is None:
            self.start_btn.setChecked(True)
            if self.engine.source is None:
                self.scanner_view.set_running(None)
                return
        self.engine.listening = True
        self._scan_current = None
        self.engine.scanner = sc
        self.scanner_view.set_running(sc)
        self.status(f"Scanning {sc.label}")

    def stop_scan(self):
        self.engine.scanner = None
        self._scan_current = None
        self.scanner_view.set_running(None)

    def on_scan_group(self, group: str):
        self.scanner_view.select(group)
        self.tabs.setCurrentWidget(self.scanner_view)
        self.scanner_view.run_btn.setChecked(True)

    def on_scan_preset(self, p: Preset):
        self.scanner_view.select(None, p.freq, p.to, p.step, p.mode)
        self.tabs.setCurrentWidget(self.scanner_view)
        self.scanner_view.run_btn.setChecked(True)

    def on_scan_hit_tune(self, c: Channel):
        self.stop_scan()
        self.on_preset(Preset(c.freq, c.mode, c.name))

    def _follow_scanner(self):
        """Show the channel the scanner stopped on in the controls."""
        sc = self.engine.scanner
        cur = sc.current if sc else None
        if cur is self._scan_current:
            return
        self._scan_current = cur
        if cur is None:
            return
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(cur.freq / 1e6)
        self.freq_box.blockSignals(False)
        if self.mode_combo.currentText() != cur.mode:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentText(cur.mode)
            self.mode_combo.blockSignals(False)
            self.bw_combo.clear()
            _, _default, options = MODES[cur.mode]
            for bw in options:
                self.bw_combo.addItem(fmt_bw(bw), bw)
            i = self.bw_combo.findData(cur.bw)
            if i < 0:
                self.bw_combo.addItem(fmt_bw(cur.bw), cur.bw)
                i = self.bw_combo.count() - 1
            self.bw_combo.setCurrentIndex(i)
            self.decoders.set_mode(cur.mode)
            self.decoders.set_selection(auto_decoders(cur.mode))
        self._sync_view()

    # ---- recording from the frequency list ------------------------------------------
    def on_record_preset(self, p: Preset, kind: str):
        self.on_preset(p)
        if self.engine.source is None:
            self.start_btn.setChecked(True)
        if self.engine.source is None:
            return
        btn = self.rec_wav_btn if kind == "audio" else self.rec_iq_btn
        if not btn.isChecked():
            btn.setChecked(True)

    # ---- band survey -----------------------------------------------------------------
    def on_survey_range(self, lo: float, hi: float):
        self.survey.set_range(int(lo // 1e6), int(-(-hi // 1e6)))
        self.tabs.setCurrentWidget(self.survey)
        self.status("Press ▶ Start survey to sweep this range (the radio view pauses while it runs).")

    def on_survey_needs_device(self):
        self.survey.simulate = self.src_combo.currentIndex() == 1
        if self.engine.source is not None and not isinstance(self.engine.source, FileSource):
            self.start_btn.setChecked(False)

    def on_survey_tune(self, hz: float):
        near = find_nearest(self.presets.all_presets(), hz, 150e3)
        if near is None:
            f, mode = guess_listen(hz)
            p = Preset(f, mode, f"{f / 1e6:.4f} MHz")
        else:
            p = near
        self.tabs.setCurrentWidget(self.view)
        if self.engine.source is None:
            self.on_preset(p)
            self.start_btn.setChecked(True)
        else:
            self.on_preset(p)

    def on_rate(self, _i):
        if self.engine.source is not None and self.engine.source.can_set_rate:
            if isinstance(self.engine.source, SimulatedSource):
                return
            rate = self.rate_combo.currentData()
            self.engine.set_sample_rate(rate)
            self.engine.source.sample_rate = rate
            self._sync_view()

    def on_mode(self, mode: str):
        self.bw_combo.clear()
        _, default, options = MODES[mode]
        for bw in options:
            self.bw_combo.addItem(fmt_bw(bw), bw)
        self.bw_combo.setCurrentIndex(options.index(default))
        self.engine.set_mode(mode, default)
        self.decoders.set_mode(mode)
        self.decoders.set_selection(auto_decoders(mode))
        self._sync_view()

    def on_bw(self, _i):
        self.engine.set_mode(self.mode_combo.currentText(), self._bandwidth())
        self._sync_view()

    def on_volume(self, x):
        self.audio.volume = (x / 100.0) ** 2  # perceptual-ish curve

    def on_levels(self):
        if hasattr(self, "hi_slider"):
            lo, hi = self.lo_slider[1].value(), self.hi_slider[1].value()
            if hi <= lo:
                hi = lo + 1
            self.view.set_levels(lo, hi)

    def on_auto_levels(self):
        lv = self.view.auto_levels()
        if lv:
            self.lo_slider[1].setValue(int(lv[0]))
            self.hi_slider[1].setValue(int(lv[1]))

    def on_peak(self, on):
        self.view.peak_hold = on
        self.view.reset_peak()

    def on_pick_dir(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Recording folder", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _rec_base(self, kind: str) -> str:
        d = self.dir_edit.text() or "."
        os.makedirs(d, exist_ok=True)
        ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        f = self.engine.listen_freq / 1e6
        return os.path.join(d, f"{kind}_{ts}_{f:.4f}MHz")

    def on_rec_iq(self, on: bool):
        if on:
            if self.engine.source is None:
                self.status("Start the radio first")
                self.rec_iq_btn.setChecked(False)
                return
            base = self._rec_base("iq")
            self.engine.start_iq_recording(base, self.fmt_combo.currentData())
            self.rec_iq_btn.setText("■ Stop IQ")
            self.status(f"Recording IQ to {base}.sigmf-data")
        else:
            self.engine.stop_iq_recording()
            self.rec_iq_btn.setText("● Record IQ")

    def on_rec_wav(self, on: bool):
        if on:
            if self.engine.source is None:
                self.status("Start the radio first")
                self.rec_wav_btn.setChecked(False)
                return
            path = self._rec_base("audio") + ".wav"
            self.engine.start_wav_recording(path)
            self.rec_wav_btn.setText("■ Stop audio")
            self.status(f"Recording audio to {path}")
        else:
            self.engine.stop_wav_recording()
            self.rec_wav_btn.setText("● Record audio")

    def _stop_recordings(self):
        for b in (self.rec_iq_btn, self.rec_wav_btn):
            if b.isChecked():
                b.setChecked(False)

    # ---- playback ----------------------------------------------------------
    def on_open_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open IQ recording", self.dir_edit.text(),
            "IQ recordings (*.sigmf-meta *.sigmf-data *.cs8 *.cf32 *.cfile *.iq *.bin *.raw);;All files (*)")
        if not path:
            return
        info = inspect_file(path)
        if info is None:
            info = self._ask_raw_params(path)
            if info is None:
                return
        if self.start_btn.isChecked():
            self.start_btn.setChecked(False)
        self.file_info = info
        self.play_group.setVisible(True)
        self.gain_group.setEnabled(False)
        self.src_combo.setEnabled(False)
        self.rate_combo.setEnabled(False)
        size = os.path.getsize(info.data_path)
        bps = {"ci8": 2, "ci16": 4, "cf32": 8}[info.dtype]
        secs = size / bps / info.sample_rate
        self.file_lbl.setText(f"<b>{os.path.basename(info.data_path)}</b><br>"
                              f"{fmt_hz(info.center_freq)}, {info.sample_rate / 1e6:g} Msps, "
                              f"{info.dtype}, {secs:.1f} s")
        self.pause_btn.setChecked(False)
        self.start_btn.setChecked(True)

    def _ask_raw_params(self, path: str) -> FileInfo | None:
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Raw IQ file settings")
        f = QtWidgets.QFormLayout(dlg)
        f.addRow(QtWidgets.QLabel("This file has no metadata. hackrf_transfer files are 8-bit (ci8)."))
        fmt = QtWidgets.QComboBox()
        fmt.addItems(["ci8", "ci16", "cf32"])
        fmt.setCurrentText(guess_dtype(path))
        rate = QtWidgets.QDoubleSpinBox()
        rate.setRange(0.001, 40)
        rate.setDecimals(6)
        rate.setValue(10)
        rate.setSuffix(" Msps")
        freq = QtWidgets.QDoubleSpinBox()
        freq.setRange(0, 7000)
        freq.setDecimals(6)
        freq.setValue(self.freq_box.value())
        freq.setSuffix(" MHz")
        f.addRow("Sample format", fmt)
        f.addRow("Sample rate", rate)
        f.addRow("Centre frequency", freq)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return None
        return FileInfo(path, fmt.currentText(), rate.value() * 1e6, freq.value() * 1e6)

    def on_close_file(self):
        if self.start_btn.isChecked():
            self.start_btn.setChecked(False)
        self.file_info = None
        self.play_group.setVisible(False)
        self.gain_group.setEnabled(True)
        self.src_combo.setEnabled(True)
        self.rate_combo.setEnabled(True)

    def on_pause(self, on: bool):
        s = self._file_src()
        if s:
            s.paused = on
            if not on and s.finished:
                s.finished = False
                s.pos = 0
        self.pause_btn.setText("Play" if on else "Pause")

    def on_speed(self, _i):
        s = self._file_src()
        sp = self.speed_combo.currentData()
        if s:
            s.speed = sp
        self.engine.listening = sp == 1.0
        if sp != 1.0:
            self.audio.clear()

    # ================================================================ refresh
    def _sync_view(self):
        src = self.engine.source
        if src is not None:
            self.view.set_band(src.center_freq, src.sample_rate)
            self.center_lbl.setText(fmt_hz(src.center_freq))
        self.view.set_channel(self.engine.listen_freq, self._bandwidth(), self.mode_combo.currentText())

    def on_tick(self):
        e = self.engine
        if e.error:
            msg, e.error = e.error, None
            self._stop_recordings()
            self.start_btn.setChecked(False)
            QtWidgets.QMessageBox.warning(self, "Radio stopped", msg)
            return
        self._ticks += 1
        if self._ticks % 15 == 0 and (e.adsb is not None or e.ais is not None
                                      or self.tabs.currentWidget() is self.aircraft):
            stats = ""
            if e.adsb is not None and e.adsb.demod is not None:
                d = e.adsb.demod
                stats = f"| {d.messages} ADS-B msgs"
                if not e.adsb.rate_ok:
                    stats = "| not tuned to 1090 MHz"
            if e.ais is not None:
                stats += f" | {e.decoders.ais.total_msgs} AIS msgs"
            self.aircraft.refresh(stats)
        events = e.decoders.take_events()
        if events:
            if self.decoders.add_events(events):
                self.status("Weather alert received: see the Decoders tab", 15000)
                i = self.tabs.indexOf(self.decoders)
                self.tabs.tabBar().setTabTextColor(i, QtGui.QColor("#ff8a80"))
        if self._ticks % 10 == 0:
            self.decoders.show_state(dict(e.decoders.state))
        if self.tabs.currentWidget() is self.decoders:
            self.tabs.tabBar().setTabTextColor(self.tabs.indexOf(self.decoders), QtGui.QColor())
        if e.scanner is not None:
            self._follow_scanner()
            if self._ticks % 5 == 0:
                self.scanner_view.refresh()
        if e.source is None:
            return
        spectra = e.take_spectra()
        if spectra:
            if (self.view.center, self.view.rate) != (e.source.center_freq, e.source.sample_rate):
                self._sync_view()
            self.view.push(spectra)
        self.meter.setValue(int(max(-120, min(0, e.signal_level_db))))
        self.ovl_lbl.setText("OVERLOAD: lower gain" if e.overload else "")
        parts = []
        if e.iq_rec is not None:
            r = e.iq_rec
            mb = r.samples * (2 if r.fmt == "ci8" else 8) / 1e6
            parts.append(f"IQ: {r.seconds:.1f} s, {mb:,.0f} MB" + (f", {r.dropped} blocks dropped" if r.dropped else ""))
        if e.wav_rec is not None:
            parts.append(f"Audio: {e.wav_rec.seconds:.1f} s")
        self.rec_lbl.setText(" | ".join(parts))
        fs = self._file_src()
        if fs is not None:
            if not self.pos_slider.isSliderDown():
                self.pos_slider.setValue(int(fs.position_fraction * 1000))
            if fs.finished and not self.pause_btn.isChecked():
                self.pause_btn.setChecked(True)

    def closeEvent(self, ev):
        self.survey.stop()
        self._save_settings()
        self._stop_recordings()
        self.engine.shutdown()
        self.audio.close()
        super().closeEvent(ev)


def main():
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
        QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("HackRF Studio")
    if os.path.isfile(ICON):
        app.setWindowIcon(QtGui.QIcon(ICON))
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    dark, base, text = QtGui.QColor(37, 37, 38), QtGui.QColor(25, 25, 26), QtGui.QColor(220, 220, 220)
    for role, col in [(QtGui.QPalette.Window, dark), (QtGui.QPalette.Base, base),
                      (QtGui.QPalette.AlternateBase, dark), (QtGui.QPalette.Button, dark),
                      (QtGui.QPalette.WindowText, text), (QtGui.QPalette.Text, text),
                      (QtGui.QPalette.ButtonText, text), (QtGui.QPalette.ToolTipBase, base),
                      (QtGui.QPalette.ToolTipText, text),
                      (QtGui.QPalette.Highlight, QtGui.QColor(42, 130, 218)),
                      (QtGui.QPalette.HighlightedText, QtGui.QColor(0, 0, 0))]:
        pal.setColor(role, col)
    app.setPalette(pal)
    w = MainWindow()
    w.show()
    if "--sim" in sys.argv:
        w.src_combo.setCurrentIndex(1)
        w.start_btn.setChecked(True)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
