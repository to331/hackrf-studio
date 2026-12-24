"""HackRF Studio main window."""
from __future__ import annotations

import datetime as _dt
import importlib
import os
import sys
import threading
import time

import numpy as np

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__, radios, updater
from .adsb import ADSB_FREQ, ADSB_RATE, AdsbReceiver, AdsbTracker
from .aircraft_view import AircraftView
from .alerts_view import AlertsView
from .audio import AudioOutput
from . import accel, edition, skins, styles, sysmon
from .monitor_view import LoadMeter
from .catalog import TAB_MODES, find_nearest
from .decoders.ais import AIS_CENTER, AisReceiver
from .decoders.hub import auto_decoders
from .decoders.remoteid import DroneTracker
from .decoders_view import DecodersView
from .drones import AUTO, AUTO_CYCLE, PLANS, RATE as WIDE_RATE, RemoteIdReceiver, plan_center, plan_for_freq
from .drones_view import DronesView
from .dsp import MODES
from .engine import RadioEngine
from .fpv_view import FpvView
from .presets_view import Preset, PresetsView
from .recordings_view import RecordingsView
from .rfmeter import ChannelPowerScan, PowerTrack
from .scanner import Channel, Scanner
from .scanner_view import ScannerView
from .sources import (FileInfo, FileSource, HackRFSource, SimulatedSource, SoapySource, SourceError,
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


def _app_data_dir() -> str:
    """%APPDATA%\\HackRF Studio (where my_frequencies.json lives); orbit data is cached here."""
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    path = os.path.join(base, "HackRF Studio")
    os.makedirs(path, exist_ok=True)
    return path


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{edition.APP_NAME} {__version__}")
        self.resize(1400, 860)
        self.settings = edition.settings()
        # Tony: always start in the Professional style (the Style menu still switches while running)
        self._style_was = self.settings.value("style", None)
        self.settings.setValue("style", styles.DEFAULT)

        self.audio = AudioOutput()
        self.engine = RadioEngine(self.audio)
        self.file_info: FileInfo | None = None

        self.view = SpectrumView()
        self.view.tuneRequested.connect(self.on_click_tune)
        self.tracker = AdsbTracker()
        self.drone_tracker = DroneTracker()
        hub = self.engine.decoders
        self.aircraft = AircraftView(self.tracker, self.settings, ships=hub.ais, aprs=hub.aprs,
                                     drones=self.drone_tracker)
        self.aircraft.startRequested.connect(self.start_adsb)
        self.aircraft.stopRequested.connect(self.stop_adsb)
        self.aircraft.aisStartRequested.connect(self.start_ais)
        self.aircraft.aisStopRequested.connect(self.stop_ais)
        self.aircraft.droneStartRequested.connect(lambda: self.start_drones(self.drones_view.plan_key()))
        self.aircraft.droneStopRequested.connect(self.stop_drones)
        self.decoders = DecodersView(self.settings)
        self.decoders.enabledChanged.connect(self.engine.decoders.set_enabled)
        self.decoders.picture.faxNow.connect(self.engine.decoders.start_fax)
        self.fpv_view = FpvView(self.settings, lambda: self.dir_edit.text())
        self._fpv_auto = None          # fpvscan.FpvAutoScan while auto-scan runs
        self.fpv_view.watchRequested.connect(lambda hz: (self._fpv_auto_stop(), self.start_video(hz)))
        self.fpv_view.stopRequested.connect(lambda: (self._fpv_auto_stop(), self.stop_video()))
        self.fpv_view.scanRequested.connect(lambda ch, w: (self._fpv_auto_stop(), self.start_fpv_scan(ch, w)))
        self.fpv_view.scanStopRequested.connect(self.stop_fpv_scan)
        self.fpv_view.autoToggled.connect(self.on_fpv_auto)
        self.fpv_view.nextRequested.connect(self.on_fpv_next)
        self.fpv_view.optionsChanged.connect(self.on_video_options)
        self.drones_view = DronesView(self.drone_tracker, self.settings)
        self.drones_view.startRequested.connect(self.start_drones)
        self.drones_view.stopRequested.connect(self.stop_drones)
        self.drones_view.planChanged.connect(self.on_drone_plan)
        self.drones_view.showOnMapRequested.connect(self.on_show_drone)
        self.finder = self.drones_view.finder
        self.finder.deviceNeeded.connect(self.on_finder_needs_device)
        self.finder.watchRequested.connect(self.start_video)
        self.finder.trackRequested.connect(self.start_track)
        self.finder.trackStopRequested.connect(self.stop_track)
        self.finder.toneChanged.connect(lambda on: isinstance(self.engine.tool, PowerTrack)
                                        and setattr(self.engine.tool, "tone", on))
        self.finder.peakResetRequested.connect(lambda: isinstance(self.engine.tool, PowerTrack)
                                               and self.engine.tool.reset_peak())
        self._sim_cap = 4e6          # the simulator runs at up to 4 Msps, except in the 20 Msps drone modes
        self._video_hz: float | None = None
        self._scan_then_watch = False
        from .grouped_tabs import GroupedTabs
        self.tabs = GroupedTabs()
        self.tabs.addTab(self.view, "Spectrum && waterfall")
        self.tabs.addTab(self.aircraft, "🗺 Map (aircraft, ships, APRS, drones)")
        self.tabs.addTab(self.fpv_view, "📹 FPV video")
        self.tabs.addTab(self.drones_view, "🛸 Drones")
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
        self._build_v05_tabs()
        if os.path.isfile(ICON):
            self.setWindowIcon(QtGui.QIcon(ICON))
        self._build_menu()
        self._build_status()
        self._default_layout = (self.saveState(), self.size())
        self._load_settings()
        self.src_combo.currentIndexChanged.connect(self.on_radio_changed)

        self._updateFound.connect(self._on_update_found)
        self._updateFailed.connect(self._on_update_failed)
        self._downloadProgress.connect(self._on_download_progress)
        self._downloadDone.connect(self._on_download_done)

        self._updating = False         # an update is downloading: the radio stays off
        self._reinstall = False        # "Try again" after an update that didn't work
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start(33)

        if not self.audio.available:
            self.status(f"No audio output available ({self.audio.error}). Spectrum still works.", 0)

        # quiet update check at most once a day
        last = self._setting_num("last_update_check", 0.0, float)
        if time.time() - last > 20 * 3600:
            QtCore.QTimer.singleShot(4000, lambda: self.check_updates(quiet=True))

        self._start_gpu()
        if self._style_was not in (None, styles.DEFAULT, "standard"):
            self.apply_style_layout()     # last run ended in another style's layout: put the panels back
        self.apply_look()
        self._shortcutsFound.connect(self._on_shortcuts_found)
        QtCore.QTimer.singleShot(1500, self._startup_questions)
        from . import display_panel                       # something to see: FM radio if a HackRF is there
        QtCore.QTimer.singleShot(600, lambda: display_panel.maybe_start_fm(self))

    # ================================================================ UI build
    def _build_controls(self):
        panel = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(panel)
        v.setSpacing(8)

        # ---- Source --------------------------------------------------------
        g = QtWidgets.QGroupBox("Source")
        f = QtWidgets.QFormLayout(g)
        self.src_combo = QtWidgets.QComboBox()
        self.src_combo.addItem("HackRF One", "hackrf")
        self.src_combo.addItem("Simulator (no hardware)", "sim")
        for r in radios.RADIOS[1:]:
            self.src_combo.addItem(r.name, r.driver)
        self.src_combo.setToolTip("The radio to use. HackRF One does everything; other radios cover less,\n"
                                  "so the tabs they can't use are greyed out.")
        f.addRow("Device", self.src_combo)
        self.rate_combo = QtWidgets.QComboBox()
        for r in SAMPLE_RATES:
            self.rate_combo.addItem(f"{r / 1e6:g} Msps", r)
        self.rate_combo.setToolTip("Bandwidth shown on screen. Higher rates use more CPU.\n"
                                   "8-10 Msps is a good default for HackRF.")
        self.rate_combo.currentIndexChanged.connect(self.on_rate)
        f.addRow("Sample rate", self.rate_combo)
        self.ppm_spin = QtWidgets.QDoubleSpinBox()
        self.ppm_spin.setRange(-100.0, 100.0)
        self.ppm_spin.setDecimals(1)
        self.ppm_spin.setSingleStep(0.1)
        self.ppm_spin.setSuffix(" ppm")
        self.ppm_spin.setToolTip(
            "Frequency correction for the radio's clock (crystal), in parts per million.\n"
            "A HackRF is often 5-20 ppm off: at 450 MHz, 10 ppm is 4.5 kHz, enough for\n"
            "narrow signals and decoders to miss. Tune to a station whose frequency you know:\n"
            "if it shows up too low, raise this; too high, lower it (same sign as SDR#, gqrx, rtl_sdr).\n"
            "Frequencies on screen stay the true ones. Saved; applies to every radio.")
        self.ppm_spin.setValue(self._setting_num("ppm", 0.0, float))
        SoapySource.ppm_default = self.ppm_spin.value()

        def ppm_changed(x):
            SoapySource.ppm_default = float(x)
            self.settings.setValue("ppm", float(x))
            self.engine.set_ppm(float(x))
        self.ppm_spin.valueChanged.connect(ppm_changed)
        f.addRow("Frequency correction", self.ppm_spin)
        row = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton("▶ Start")
        self.start_btn.setCheckable(True)
        self.start_btn.toggled.connect(self.on_start_toggled)
        self.open_btn = QtWidgets.QPushButton("Open recording…")
        self.open_btn.clicked.connect(lambda: self.on_open_file())
        self.reset_btn = QtWidgets.QPushButton("⟲ Reset")
        self.reset_btn.setToolTip("Reset radio: closes and reopens the HackRF with the default gains\n"
                                  "(LNA 16, VGA 20, amp off) and picks up where it was\n"
                                  "(ADS-B, AIS, Remote ID, FPV video…). Use it if anything gets stuck.")
        self.reset_btn.clicked.connect(lambda: self.on_reset_radio())
        row.addWidget(self.start_btn)
        row.addWidget(self.reset_btn)
        row.addWidget(self.open_btn)
        f.addRow(row)
        v.addWidget(g)

        # ---- Tuning --------------------------------------------------------
        g = QtWidgets.QGroupBox("Tuning")
        f = QtWidgets.QFormLayout(g)
        self.freq_box = FrequencyBox()
        self.freq_box.valueChanged.connect(lambda mhz: self.tune(mhz * 1e6, recenter=True))
        f.addRow(self.freq_box)
        at = QtWidgets.QHBoxLayout()
        self.snap_btn = QtWidgets.QPushButton("◎ Snap to signal")
        self.snap_btn.setToolTip("Auto tune: move onto the exact centre of the signal nearest the\n"
                                 "tuned frequency (shortcut S). Handy after clicking near a signal.")
        self.snap_btn.setShortcut("S")
        self.strong_btn = QtWidgets.QPushButton("⚡ Jump to strongest")
        self.strong_btn.setToolTip("Auto tune: jump to the strongest signal on screen (shortcut J).\n"
                                   "Press again for the next strongest.")
        self.strong_btn.setShortcut("J")
        self.snap_btn.clicked.connect(self.on_snap)
        self.strong_btn.clicked.connect(self.on_strongest)
        at.addWidget(self.snap_btn)
        at.addWidget(self.strong_btn)
        f.addRow(at)
        # auto-tune lockouts: frequencies Snap / Jump skip (saved in lockouts.json, tagged)
        from . import lockout as _lockout
        from .lockout_view import lockout_file
        self._lockout_path = lockout_file()
        self.lockouts = _lockout.load(self._lockout_path)
        self._strong_seen: list[tuple[float, float]] = []
        self._strong_t = 0.0
        lo = QtWidgets.QHBoxLayout()
        self.lockout_btn = QtWidgets.QPushButton("🔒 Lock out")
        self.lockout_btn.setToolTip("Lock out the tuned frequency (shortcut L): Snap to signal and\n"
                                    "Jump to strongest will skip it. The width is the current bandwidth;\n"
                                    "the tag comes from the frequency list or the signal identifier.")
        self.lockout_btn.setShortcut("L")
        self.lockout_btn.clicked.connect(self.on_lockout)
        self.lockouts_btn = QtWidgets.QPushButton()
        self.lockouts_btn.setToolTip("See, tag, resize, switch off or remove lockouts.")
        self.lockouts_btn.clicked.connect(self.on_lockouts)
        lo.addWidget(self.lockout_btn)
        lo.addWidget(self.lockouts_btn)
        f.addRow(lo)
        self._lockouts_changed()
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
        self.auto_gain = QtWidgets.QCheckBox("Lower the gain automatically on overload")
        self.auto_gain.setChecked(True)
        self.auto_gain.setToolTip("When the input is clipping (OVERLOAD), switch the RF amp off,\n"
                                  "then lower LNA, then VGA, one step at a time until it stops.\n"
                                  "It never raises the gain: do that yourself for weak signals.")
        f.addRow(self.auto_gain)
        self._user_gains = None        # the user's gains while a mode (ADS-B, AIS, Remote ID) uses its own
        self._ovl_since = None
        self._gain_hold_until = 0.0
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
        self.fft_combo = QtWidgets.QComboBox()          # filled by DisplayControls (bigger sizes: GPU edition)
        f.addRow("FFT size", self.fft_combo)
        self.avg_slider = self._slider(1, 100, 1, 40, lambda x: setattr(self.view, "avg_alpha", x / 100), "%")
        self.avg_slider[1].setToolTip("Lower = smoother spectrum line")
        f.addRow("Response", self.avg_slider[0])
        self.lo_slider = self._slider(-140, 0, 1, -100, lambda _: self.on_levels(), "dB")
        self.hi_slider = self._slider(-140, 0, 1, -40, lambda _: self.on_levels(), "dB")
        f.addRow("Floor", self.lo_slider[0])
        f.addRow("Ceiling", self.hi_slider[0])
        from .display_panel import DisplayControls       # contrast, colours, speed, holds, scopes, More…
        self.display = DisplayControls(self, f)
        v.addWidget(g)
        v.addStretch(1)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        for cb in panel.findChildren(QtWidgets.QComboBox):   # long entries mustn't widen the panel
            cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(10)
        from .explain import add_marks                   # ⓘ notes: what each control is for
        add_marks(self, panel)
        panel.adjustSize()
        scroll.setMinimumWidth(max(340, panel.minimumSizeHint().width()
                                   + scroll.verticalScrollBar().sizeHint().width() + 4))
        from .fold import make_foldable
        make_foldable(panel, self.settings)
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
        m.addAction("Open recording…", lambda: self.on_open_file(), QtGui.QKeySequence("Ctrl+O"))
        m.addAction("Open recordings folder", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(self.dir_edit.text())))
        m.addSeparator()
        m.addAction("Quit", self.close, QtGui.QKeySequence("Ctrl+Q"))
        t = mb.addMenu("&Tools")
        t.addAction("⟲ Reset radio", lambda: self.on_reset_radio(), QtGui.QKeySequence("Ctrl+R"))
        t.addSeparator()
        t.addAction("Import frequencies from Excel or CSV…", self.presets.import_dialog)
        t.addAction("Export My frequencies to Excel or CSV…", self.presets.export_dialog)
        t.addAction("Open the frequency database in Excel", self.open_database)
        t.addSeparator()
        t.addAction("Reset layout", self.on_reset_layout)
        t.addSeparator()
        t.addAction("Decode a recording…", lambda: self.open_replay())
        t.addAction("Identify the signal I'm tuned to", self.identify_here)
        t.addAction("Antenna length calculator…", self.on_antenna_calculator)
        t.addSeparator()
        t.addAction("Restore default settings…", self.on_restore_defaults)
        t.addSeparator()
        t.addAction("GPU acceleration…", self.on_gpu_dialog)
        t.addAction("Create desktop icon", self.on_create_desktop_icon)
        self._build_look_menus(mb)
        self.grc_menu = mb.addMenu("&GNU Radio")
        self.grc_menu.aboutToShow.connect(self._fill_grc_menu)
        self._fill_grc_menu()
        h = mb.addMenu("&Help")
        h.addAction("Check for updates…", lambda: self.check_updates(quiet=False))
        h.addAction("Release notes on GitHub", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl(updater.RELEASES_PAGE)))
        h.addSeparator()
        h.addAction("About HackRF Studio", self.on_about)

    # ---- Tools menu ------------------------------------------------------------------
    def open_database(self):
        """Open HackRF_Frequency_Database.xlsx in Excel: a copy in Documents\\HackRF Studio, so
        edits survive app updates. Rows added or changed there come in with Tools > Import."""
        from .presets_view import user_database_path
        try:
            path = user_database_path(create=True)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Frequency database", f"Couldn't find or copy the database:\n{e}")
            return
        if not path:
            QtWidgets.QMessageBox.warning(self, "Frequency database", "HackRF_Frequency_Database.xlsx isn't "
                                          "in this copy of the app.")
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
        self.status(f"Opened {path}. Add or edit rows there, save, then Tools > Import frequencies from Excel "
                    "to bring them into My frequencies.", 15000)

    def _current_mode(self):
        """What the radio is doing now, so Reset can pick it up again."""
        e = self.engine
        if e.adsb is not None:
            return ("adsb",)
        if e.ais is not None:
            return ("ais",)
        if e.drones is not None:
            return ("rid", e.drones.plan)
        if self._extra_kind == "weather" and self._weather_sat is not None:
            return ("weather", {k: v for k, v in self._weather_sat.items() if not k.startswith("_")})
        if self._extra_kind == "lora":
            return ("lora", self.lora.selected_channels())
        if self._extra_kind == "ism":
            return ("ism", self.sensors.selected_frequency())
        if self._extra_kind == "acars":
            return ("acars", self.acars.selected_channels())
        if self._extra_kind == "meters":
            return ("meters",)
        if self._fpv_auto is not None:
            return ("fpv_auto",)
        if e.video is not None and self._video_hz is not None:
            return ("video", self._video_hz)
        return ("listen", self.engine.listen_freq)

    def on_reset_radio(self, keep_gains: bool = False, delay_ms: int = 700, quiet: bool = False):
        """Close the HackRF, put the default gains back and start again where we were.
        keep_gains: the automatic recovery after a stall keeps the user's gains."""
        if self._file_src() is not None:
            self.status("Reset radio works on the HackRF; close the recording first.")
            return
        was_running = self.engine.source is not None
        mode = self._current_mode()
        self._fpv_auto_stop()
        self._stop_other_modes("")
        if self.engine.scanner is not None:
            self.stop_scan()
        self.start_btn.setChecked(False)          # stops the engine and releases the HackRF
        if not keep_gains:
            self._user_gains = None
            self._set_gains(16, 20, False)
        self._ovl_since = None
        self._gain_hold_until = 0.0
        self._drops = (None, 0, 0.0)
        self.drop_lbl.setText("")
        self.ovl_lbl.setText("")
        self.status("Resetting the radio…")
        if not was_running:
            self.status("Radio reset: default gains (LNA 16, VGA 20, amp off). Press Start when ready.", 8000)
            return

        def again():
            kind = mode[0]
            if kind == "adsb":
                self.aircraft.set_running(True)
                self.start_adsb()
            elif kind == "ais":
                self.start_ais()
            elif kind == "rid":
                self.start_drones(mode[1])
            elif kind == "fpv_auto":
                self.fpv_view.set_auto(True)
            elif kind == "weather":
                self.start_weather(mode[1])
            elif kind == "lora":
                self.start_lora(mode[1])
            elif kind == "ism":
                self.start_sensors(mode[1])
            elif kind == "acars":
                self.start_acars(mode[1])
            elif kind == "meters":
                self.start_meters()
            elif kind == "video":
                self.start_video(mode[1])
            else:
                self.start_btn.setChecked(True)
                if self.engine.source is not None:
                    self.tune(mode[1], recenter=True)
            if self.engine.source is not None and not quiet:
                self.status("Radio reset: HackRF reopened with default gains (LNA 16, VGA 20, amp off).", 8000)
            elif self.engine.source is not None:
                self.status("The HackRF is back: picked up where it was.", 8000)
        QtCore.QTimer.singleShot(delay_ms, again)     # give the USB device a moment to close

    def _auto_recover(self, msg: str) -> bool:
        """A HackRF that stops sending samples (USB hiccup) is reopened automatically, up to 3 times
        in 2 minutes with a growing pause; returns True while a recovery is under way."""
        if "stopped sending samples" not in msg or self._file_src() is not None:
            return False
        if getattr(self, "_updating", False):      # never restart the radio while an update downloads
            return False
        now = time.monotonic()
        tries = [t for t in getattr(self, "_recover_times", []) if now - t < 120]
        if len(tries) >= 3:
            self._recover_times = []
            return False
        tries.append(now)
        self._recover_times = tries
        wait = (1000, 3000, 6000)[len(tries) - 1]
        self.status(f"The HackRF stopped sending samples: reopening it (try {len(tries)} of 3)…", wait + 4000)
        self.on_reset_radio(keep_gains=True, delay_ms=wait, quiet=True)
        return True

    # settings that survive "Restore default settings"
    KEEP_ON_RESTORE = ("last_update_check",)

    def on_restore_defaults(self):
        """Every setting back to stock, then restart. My frequencies (a separate file), recordings
        and the user's copy of the frequency database are left alone."""
        r = QtWidgets.QMessageBox.question(
            self, "Restore default settings",
            "Put every setting back the way it was when HackRF Studio was installed?\n\n"
            "Frequency, mode, sample rate, gains, volume, recordings folder, map location, decoder, "
            "scanner, survey, drone and video options and the window layout go back to stock.\n\n"
            "Kept: My frequencies, your recordings and your copy of the frequency database.\n\n"
            "HackRF Studio will close and start again.",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel, QtWidgets.QMessageBox.Cancel)
        if r != QtWidgets.QMessageBox.Yes:
            return
        s = self.settings
        keep = {k: s.value(k) for k in self.KEEP_ON_RESTORE if s.contains(k)}
        self._restoring_defaults = True          # closeEvent must not save the current settings
        self.close()                             # stops everything and releases the HackRF
        s.clear()
        for k, v in keep.items():
            s.setValue(k, v)
        s.sync()
        prog, args, cwd = self._restart_command()
        ok = QtCore.QProcess.startDetached(prog, args, cwd)
        if isinstance(ok, tuple):
            ok = ok[0]
        if not ok:
            QtWidgets.QMessageBox.information(
                None, "HackRF Studio", "Settings are back to stock. Start HackRF Studio again.")
        QtWidgets.QApplication.quit()

    @staticmethod
    def _restart_command() -> tuple[str, list[str], str]:
        if getattr(sys, "frozen", False):         # the .exe
            return sys.executable, sys.argv[1:], os.path.dirname(sys.executable)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return sys.executable, ["-m", "hackrf_studio"] + sys.argv[1:], root

    # ---- GNU Radio menu ------------------------------------------------------------------------
    def _fill_grc_menu(self):
        from . import grc
        m = self.grc_menu
        m.clear()
        lib = grc.library()
        subs: dict[str, QtWidgets.QMenu] = {}
        mine_started = False
        for d in lib:
            target = m
            if d["bundled"] and d["group"]:
                if d["group"] not in subs:
                    subs[d["group"]] = m.addMenu(d["group"])
                    subs[d["group"]].setToolTipsVisible(True)
                target = subs[d["group"]]
            elif not d["bundled"] and not mine_started:
                m.addSeparator()
                m.addSection("My flowgraphs")
                mine_started = True
            sub = target.addMenu(d["title"] + ("  ✎" if not d["bundled"] and grc.bundled_twin(d["path"]) else ""))
            sub.setToolTipsVisible(True)
            sub.menuAction().setToolTip(d["description"])
            sub.menuAction().setStatusTip(d["description"])
            sub.addAction("✎ Open in GNU Radio Companion (see and edit the blocks)",
                          lambda p=d["path"]: self.open_flowgraph(p))
            sub.addAction("▶ Run it on the radio now", lambda p=d["path"]: self.run_flowgraph(p))
            mine = d["path"] if not d["bundled"] else os.path.join(grc.user_folder(), os.path.relpath(d["path"], grc.BUNDLED))
            if os.path.exists(mine) and grc.bundled_twin(mine) and grc.is_edited(mine):
                sub.addAction("↺ Put back the original", lambda p=mine: self._restore_flowgraph(p))
        if not lib:
            m.addAction("(no flowgraphs found)").setEnabled(False)
        m.setToolTipsVisible(True)
        m.addSeparator()
        if getattr(self, "_grc_run", None):
            m.addAction("■ Stop the running flowgraph", self.stop_flowgraph)
        m.addAction("Open a flowgraph file…", self._open_flowgraph_file)
        m.addAction("Open GNU Radio Companion", lambda: self.open_flowgraph(None))
        m.addAction("Open my flowgraph folder", self._open_grc_folder)
        m.addSeparator()
        m.addAction("Where is GNU Radio?…", self._pick_companion)

    def _companion(self, ask: bool = True) -> str | None:
        from . import grc
        p = grc.find_companion(str(self.settings.value("grc_path", "") or ""))
        if p is None and ask:
            r = QtWidgets.QMessageBox.question(
                self, "GNU Radio not found",
                "GNU Radio Companion wasn't found. On Windows the easy way to get it is radioconda "
                "(github.com/ryanvolz/radioconda), which includes the HackRF drivers.\n\n"
                "Already installed somewhere else? Press Yes to point to gnuradio-companion.")
            if r == QtWidgets.QMessageBox.Yes:
                p = self._pick_companion()
        return p

    def _pick_companion(self):
        p, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Find gnuradio-companion", os.path.expanduser("~"),
            "GNU Radio Companion (gnuradio-companion*);;All files (*)")
        if p:
            self.settings.setValue("grc_path", p)
            self.status(f"GNU Radio Companion: {p}", 6000)
            return p
        return None

    def open_flowgraph(self, path: str | None):
        from . import grc
        comp = self._companion()
        if comp is None:
            return
        self._release_for_gnuradio()
        try:
            proc = grc.launch(comp, path)
        except OSError as e:
            QtWidgets.QMessageBox.warning(self, "GNU Radio", f"Couldn't start GNU Radio Companion:\n{comp}\n\n{e}")
            return
        self.status("Opening GNU Radio Companion… (it can take 10-20 seconds the first time)", 15000)

        def check(proc=proc, comp=comp):
            code = proc.poll()
            said = grc.read_log()
            if code is None or (code == 0 and "Traceback" not in said and "rror" not in said):
                return                                  # still running (the editor is up) or closed normally
            QtWidgets.QMessageBox.warning(
                self, "GNU Radio Companion closed",
                f"GNU Radio Companion stopped right away (exit code {code}).\n\nProgram: {comp}\n\n"
                f"What it said:\n{said or '(nothing)'}\n\nIf this isn't radioconda's "
                "gnuradio-companion, use GNU Radio > Where is GNU Radio? to pick the right one. "
                f"The full log is in {grc.log_path()}.")
        QtCore.QTimer.singleShot(12000, check)

    def run_flowgraph(self, path: str):
        """Compile the user's copy with grcc and run it on the HackRF (its own window, if it has one)."""
        from . import grc
        comp = self._companion()
        if comp is None:
            return
        try:
            cmds, work = grc.run_commands(comp, path)
        except (OSError, FileNotFoundError) as e:
            QtWidgets.QMessageBox.warning(self, "GNU Radio", str(e))
            return
        self.stop_flowgraph()
        if getattr(self, "tv", None) is not None:
            self.tv.stop()
        self._release_for_gnuradio()
        env = QtCore.QProcessEnvironment()
        for k, v in grc.clean_env(comp).items():
            env.insert(k, v)
        title = grc.flowgraph_info(path)["title"]
        self._grc_out = []
        self._grc_run = []

        def step(i):
            p = QtCore.QProcess(self)
            p.setWorkingDirectory(work)
            p.setProcessEnvironment(env)
            p.setProcessChannelMode(QtCore.QProcess.MergedChannels)
            p.readyReadStandardOutput.connect(
                lambda p=p: self._grc_out.append(bytes(p.readAllStandardOutput()).decode("utf-8", "replace")))

            def done(code, _st, p=p, i=i):
                if p in self._grc_run:
                    self._grc_run.remove(p)
                if code == 0 and i + 1 < len(cmds):
                    step(i + 1)
                elif code != 0:
                    QtWidgets.QMessageBox.warning(
                        self, "GNU Radio", f"“{title}” stopped (exit code {code}).\n\nWhat it said:\n"
                        + ("".join(self._grc_out)[-2500:] or "(nothing)"))
                else:
                    self.status(f"“{title}” finished. Press Start here to use the HackRF again.", 8000)
            def failed(err, p=p, i=i):
                if err != QtCore.QProcess.FailedToStart:
                    return                              # crashes and exits arrive through finished
                if p in self._grc_run:
                    self._grc_run.remove(p)
                QtWidgets.QMessageBox.warning(
                    self, "GNU Radio", f"Couldn't start “{title}”:\n{cmds[i][0]}\n\n{p.errorString()}")
            p.finished.connect(done)
            p.errorOccurred.connect(failed)
            self._grc_run.append(p)
            p.start(cmds[i][0], cmds[i][1:])

        step(0)
        self.status(f"Running “{title}” on the HackRF (GNU Radio > Stop to end it)…", 10000)

    def stop_flowgraph(self):
        for p in list(getattr(self, "_grc_run", []) or []):
            for sig in (p.finished, p.errorOccurred):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            p.kill()
            p.waitForFinished(2000)
        self._grc_run = []

    def _restore_flowgraph(self, mine: str):
        from . import grc
        twin = grc.bundled_twin(mine)
        if twin and QtWidgets.QMessageBox.question(
                self, "Put back the original", f"Replace your edited copy with the original?\n\n{mine}") \
                == QtWidgets.QMessageBox.Yes:
            import shutil
            try:
                shutil.copy2(twin, mine)
            except OSError as e:
                QtWidgets.QMessageBox.warning(self, "Put back the original",
                                              f"Couldn't replace your copy (is it open in GNU Radio?):\n{e}")
                return
            self.status("Original flowgraph put back.", 6000)

    def _release_for_gnuradio(self):
        self._stop_transmit()
        if self.start_btn.isChecked():
            self.start_btn.setChecked(False)          # let go of the HackRF so GNU Radio can open it
            self.status("Stopped the radio so GNU Radio can use the HackRF. Press Start here when you're done.", 10000)

    def _open_flowgraph_file(self):
        from . import grc
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open a GNU Radio flowgraph", grc.user_folder(),
                                                     "GNU Radio flowgraphs (*.grc)")
        if p:
            self.open_flowgraph(p)

    def _open_grc_folder(self):
        from . import grc
        os.makedirs(grc.user_folder(), exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(grc.user_folder()))

    # ---- look: Skins (colours), Text (font, size), Style (layout) ------------------
    def _build_look_menus(self, mb):
        self._look_groups = {}

        def group(m, setting, default, items, slot, prefix=""):
            g = QtGui.QActionGroup(self)
            cur = self.settings.value(setting, default)
            for key, name, tip in items:
                act = m.addAction(prefix + name)
                act.setCheckable(True)
                act.setChecked(key == cur)
                act.setToolTip(tip)
                act.setData(key)
                g.addAction(act)
                act.triggered.connect(lambda _c=False, k=key: slot(k))
            self._look_groups[setting] = g

        m = mb.addMenu("S&kins")
        m.setToolTipsVisible(True)
        group(m, "skin", skins.DEFAULT, [(x.key, x.name, x.blurb) for x in skins.SKINS], self.set_skin)
        m = mb.addMenu("Te&xt")
        group(m, "text_font", "style", [(k, n, "") for k, n in styles.FONTS], self.set_text_font)
        m.addSeparator()
        group(m, "text_size", "normal", [(k, n, "") for k, n, _d in styles.SIZES], self.set_text_size, "Size: ")
        m = mb.addMenu("St&yle")
        m.setToolTipsVisible(True)
        group(m, "style", styles.DEFAULT, [(x.key, x.name, x.blurb) for x in styles.STYLES], self.set_style)

    def _check_look(self, setting, key):
        g = self._look_groups.get(setting)
        if g is not None:
            for a in g.actions():
                a.setChecked(a.data() == key)

    def set_skin(self, key: str):
        sk = skins.get(key)
        self.settings.setValue("skin", sk.key)
        self._check_look("skin", sk.key)
        self.apply_look()
        self.status(f"Skin: {sk.name}. {sk.blurb}", 6000)

    def set_text_font(self, key: str):
        self.settings.setValue("text_font", key)
        self._check_look("text_font", key)
        self.apply_look()

    def set_text_size(self, key: str):
        self.settings.setValue("text_size", key)
        self._check_look("text_size", key)
        self.apply_look()

    def set_style(self, key: str):
        st = styles.get(key)
        self.settings.setValue("style", st.key)
        self._check_look("style", st.key)
        self.apply_style_layout(st)
        self.apply_look()
        self.status(f"Style: {st.name}. {st.blurb}", 8000)

    def apply_style_layout(self, st=None):
        """Where the panels and tabs go for a style (Reset layout uses it too)."""
        st = st or styles.get(self.settings.value("style", styles.DEFAULT))
        area = {"left": QtCore.Qt.LeftDockWidgetArea, "right": QtCore.Qt.RightDockWidgetArea}
        ctrl = self.findChild(QtWidgets.QDockWidget, "controls")
        fr = self.presets_dock
        for d in (ctrl, fr):
            d.setFloating(False)
            d.show()
        self.addDockWidget(area[st.controls], ctrl)
        if st.freqs == "tabbed":
            self.addDockWidget(area[st.controls], fr)
            self.tabifyDockWidget(ctrl, fr)
            ctrl.raise_()
        else:
            self.addDockWidget(area[st.freqs], fr)
        self.tabs.setTabPosition({"north": QtWidgets.QTabWidget.North, "south": QtWidgets.QTabWidget.South,
                                  "west": QtWidgets.QTabWidget.West}[st.tabs])
        self._show_front_panel(st.front)

    def _show_front_panel(self, finish: str):
        """The vintage styles' dial, swing meters and push buttons across the top."""
        if not finish:
            if getattr(self, "front_dock", None) is not None:
                self.front_dock.hide()
            return
        if getattr(self, "front_dock", None) is None:
            from .vintage import FrontPanel
            fp = FrontPanel()
            grp = QtWidgets.QButtonGroup(self)
            grp.setExclusive(True)
            for m in ("WFM", "NFM", "AM", "USB", "LSB", "CW"):
                fp.add_key(m, m, lambda _c=False, m=m: self.mode_combo.setCurrentText(m), group=grp)
            fp.keys.addSpacing(18)
            fp.add_key("mute", "MUTE", lambda c: self.mute.setChecked(c))
            fp.add_key("power", "POWER", lambda c: self.start_btn.setChecked(c))
            fp.keys.addStretch(1)
            d = QtWidgets.QDockWidget("Front panel")
            d.setObjectName("front_panel")
            d.setFeatures(QtWidgets.QDockWidget.NoDockWidgetFeatures)
            d.setTitleBarWidget(QtWidgets.QWidget())
            d.setWidget(fp)
            self.addDockWidget(QtCore.Qt.TopDockWidgetArea, d)
            self.front_dock, self.front_panel = d, fp
        self.front_panel.set_finish(finish)
        self.front_dock.show()
        self._sync_front_keys()

    def _sync_front_keys(self):
        fp = getattr(self, "front_panel", None)
        if fp is None or not self.front_dock.isVisible():
            return
        b = fp.buttons
        m = self.mode_combo.currentText()
        if m in b:
            b[m].setChecked(True)
        for k, on in (("mute", self.mute.isChecked()), ("power", self.start_btn.isChecked())):
            if b[k].isChecked() != on:
                b[k].setChecked(on)

    def apply_look(self):
        """Skin colours, Text font/size and Style decoration, on every window and plot."""
        app = QtWidgets.QApplication.instance()
        sk = skins.get(self.settings.value("skin", skins.DEFAULT))
        st = styles.get(self.settings.value("style", styles.DEFAULT))
        if not hasattr(self, "_base_font"):
            self._base_font = QtGui.QFont(app.font())
        f = QtGui.QFont(self._base_font)
        fam = self.settings.value("text_font", "style")
        size = self._base_font.pointSizeF()
        if size <= 0:                                  # a pixel-sized system font has no point size
            size = 9.0
        if fam == "style":
            if st.font and st.font in QtGui.QFontDatabase.families():
                f.setFamily(st.font)
            size += st.font_delta
        elif fam != "system":
            f.setFamily(fam)
        size += styles.size_delta(self.settings.value("text_size", "normal"))
        f.setPointSizeF(max(6.0, size))
        app.setFont(f)
        skins.apply_app(app, sk)
        app.setStyleSheet(styles.stylesheet(st, sk))
        skins.apply_spectrum(self.view, sk)
        rf = QtGui.QFont(f)
        if sk.display_font:
            rf.setFamily(sk.display_font)
        rf.setPointSizeF(f.pointSizeF() + st.readout_pt)
        rf.setBold(True)
        self.freq_box.setFont(rf)
        self.freq_box.setMinimumHeight(int(QtGui.QFontMetrics(rf).height() * 1.5))
        self.freq_box.setStyleSheet(skins.display_style(sk))
        # Band survey: spectrum + its own waterfall
        sv = self.survey
        skins.apply_plot(sv.plot, sk)
        skins.apply_plot(sv.wf, sk, grid=False)
        skins.apply_image(sv.img, sk)
        skins.apply_curve(sv.c_peak, sk, sk.peak)
        skins.apply_curve(sv.c_avg, sk)
        skins.apply_curve(sv.c_live, sk, sk.axis)   # grey, so it doesn't match Average
        # Drone signal finder: spectrum + signal-strength sparkline
        fv = self.finder
        skins.apply_plot(fv.plot, sk)
        skins.apply_plot(fv.spark, sk, grid=False)
        skins.apply_curve(fv.c_peak, sk, sk.peak)
        skins.apply_curve(fv.c_avg, sk)
        skins.apply_curve(fv.spark_curve, sk)
        # Weather satellites: constellation box (axes hidden, background only)
        if getattr(self, "weather", None) is not None:
            skins.apply_plot(self.weather.const, sk, grid=False)

    # ---- GPU acceleration ------------------------------------------------------
    _gpuChanged = QtCore.Signal()

    def _start_gpu(self):
        self._gpuChanged.connect(self._update_gpu_label)
        accel.on_change(self._gpuChanged.emit)
        accel.set_enabled(self.settings.value("gpu_enabled", True, type=bool))
        # the user's manual choices (per job, balance, memory cap) from Tools > GPU acceleration
        accel.load_manual_state(str(self.settings.value("gpu_manual", "") or ""))
        if edition.IS_GPU or accel.available():
            self._gpu_tuner = accel.Tuner()
            self._gpu_tuner.start()
        self._update_gpu_label()

    def _save_gpu_manual(self):
        import json
        self.settings.setValue("gpu_manual", json.dumps(accel.manual_state()))

    def _update_gpu_label(self):
        if not (edition.IS_GPU or accel.available()):
            self.gpu_lbl.setText("")
            return
        i = accel.info()
        if not i.ok:
            self.gpu_lbl.setText("GPU: not found, using the processor")
            self.gpu_lbl.setStyleSheet("color: #ffb74d")
        elif not accel.enabled():
            self.gpu_lbl.setText("GPU: off")
            self.gpu_lbl.setStyleSheet("color: #9e9e9e")
        elif not accel.tuning_done() and not accel.decisions():
            self.gpu_lbl.setText(f"GPU: measuring {i.name}…")
            self.gpu_lbl.setStyleSheet("color: #81c784")
        else:
            n, total = accel.gpu_job_count()
            manual = ", manual" if accel.manual() != accel.Manual() else ""
            self.gpu_lbl.setText(f"GPU: {i.name} ({n}/{total} jobs{manual})")
            self.gpu_lbl.setStyleSheet("color: #81c784")
        self.gpu_lbl.setToolTip(accel.summary() + "\nClick for details and settings.")

    def _startup_questions(self):
        """One at a time: did the last update work, then the shortcuts."""
        if self._report_last_update():
            return                               # updating again: this copy is about to close
        if edition.should_offer_shortcuts(self.settings):
            self._offer_shortcuts()
            return
        if updater.is_frozen():
            edition.remember_copy(self.settings, sys.executable, __version__)
        if edition.should_check_shortcuts(self.settings, __version__):
            def work():
                try:
                    self._shortcutsFound.emit(edition.find_shortcuts_elsewhere())
                except Exception:  # noqa: BLE001 - no PowerShell, timed out...: asked again next start
                    pass
            threading.Thread(target=work, name="find-shortcuts", daemon=True).start()

    _shortcutsFound = QtCore.Signal(object)

    def _on_shortcuts_found(self, found):
        """The desktop icon or Start menu entry opens a different copy than this one: a new zip
        unpacked beside the old folder leaves the old icon opening the old version."""
        if not found:
            edition.shortcuts_right(self.settings, __version__)
            return
        if self._updating or edition.was_declined(self.settings, found):
            return
        versions = [(edition.copy_version(self.settings, s.target), s.target) for s in found]
        other, target = max(versions, key=lambda v: updater.parse_version(v[0]))
        if updater.is_newer(other):
            self.status(f"This is an older copy ({__version__}). Your {edition.APP_NAME} icon opens {other} in "
                        f"{os.path.dirname(target)}.", 0)
            return
        gone = not os.path.exists(target)
        what = "a copy that no longer exists" if gone else f"a different copy{f', version {other}' if other else ''}"
        r = QtWidgets.QMessageBox.question(
            self, edition.APP_NAME,
            f"Your {edition.APP_NAME} desktop icon or Start menu entry opens {what}:\n{target}\n\n"
            f"You are running version {__version__} from:\n{sys.executable}\n\n"
            "Make it open this copy from now on?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.Yes)
        if r != QtWidgets.QMessageBox.Yes:
            edition.decline(self.settings, found)
            return
        self._run_shortcuts(work=lambda: edition.repoint_shortcuts([s.path for s in found]))

    def _offer_shortcuts(self):
        """First start on Windows (portable .exe or run_windows.bat): a Start menu entry is
        always added; the desktop icon only if wanted. Asked once, never again."""
        if self.settings.value(edition.ASKED_KEY, False, type=bool):
            return
        other = ("\n\nIt's a separate app from the standard HackRF Studio, so you can keep both and compare "
                 "them. Your frequency list and recordings are shared; settings are kept separately."
                 if edition.IS_GPU else "")
        r = QtWidgets.QMessageBox.question(
            self, edition.APP_NAME,
            f"Create a desktop icon for {edition.APP_NAME}?\n\n"
            f"\"{edition.APP_NAME}\" is added to the Start menu either way. You can add the desktop icon "
            f"later with Tools > Create desktop icon.{other}",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.Yes)
        desktop = r == QtWidgets.QMessageBox.Yes
        edition.remember_answer(self.settings, desktop)
        self._run_shortcuts(desktop)

    _shortcutsDone = QtCore.Signal(str)

    def _run_shortcuts(self, desktop: bool = False, done=None, work=None):
        """Makes the shortcuts in a thread (PowerShell takes a second or two to start)."""
        if not getattr(self, "_shortcuts_hooked", False):
            self._shortcuts_hooked = True
            self._shortcutsDone.connect(self._on_shortcuts_done)
        self._shortcuts_cb = done
        work = work or (lambda: edition.create_shortcuts(desktop=desktop, start_menu=True))
        threading.Thread(target=lambda: self._shortcutsDone.emit(work()), name="shortcuts", daemon=True).start()

    def _on_shortcuts_done(self, msg: str):
        self.status(msg, 10000)
        cb, self._shortcuts_cb = getattr(self, "_shortcuts_cb", None), None
        if cb is not None:
            cb(msg)

    def on_antenna_calculator(self):
        from .antenna import AntennaDialog
        dlg = AntennaDialog(self.engine.listen_freq or 100e6, self)
        dlg.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        dlg.show()

    def on_create_desktop_icon(self):
        if os.name != "nt":
            QtWidgets.QMessageBox.information(
                self, "Create desktop icon", "Desktop icons are made on Windows only. On this system, start "
                "HackRF Studio with  python -m hackrf_studio  or add a launcher with your desktop's tools.")
            return
        edition.remember_answer(self.settings, True)
        self.status("Adding the desktop icon and Start menu entry…", 5000)
        self._run_shortcuts(True, done=lambda m: QtWidgets.QMessageBox.information(
            self, "Create desktop icon", m))

    def on_gpu_dialog(self):
        self._build_gpu_dialog().exec()

    def _build_gpu_dialog(self) -> QtWidgets.QDialog:
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("GPU acceleration")
        dlg.resize(780, 720)
        v = QtWidgets.QVBoxLayout(dlg)
        i = accel.info()
        if i.ok:
            head = (f"<b>{i.name}</b> — {i.cores:,} CUDA cores (about), {i.memory_gb:.1f} GB, "
                    f"compute {i.sm}, CUDA {i.cuda}, driver {i.driver}")
        elif edition.IS_GPU:
            head = ("<b>The graphics card isn't being used.</b> Everything runs on the processor for now, "
                    "so the GPU settings are hidden until the card works. "
                    "<b>Copy details</b> puts the full check on the clipboard to send.")
        else:
            head = ("This is the standard edition, which runs everything on the processor. "
                    "<b>HackRF Studio GPU</b> (a separate download on the releases page) uses an NVIDIA card.")
        lbl = QtWidgets.QLabel(head)
        lbl.setWordWrap(True)
        v.addWidget(lbl)
        if edition.IS_GPU and not i.ok:
            why = QtWidgets.QLabel(f"Reason: {i.reason}")
            why.setWordWrap(True)
            why.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            why.setStyleSheet("color: #9e9e9e; font-size: 9pt")
            v.addWidget(why)
        live = QtWidgets.QLabel("")
        live.setStyleSheet("color: #9e9e9e")
        v.addWidget(live)
        on = QtWidgets.QCheckBox("Use the GPU")
        on.setChecked(accel.enabled() or (not i.ok and self.settings.value("gpu_enabled", True, type=bool)))
        on.setEnabled(i.ok)
        on.setToolTip("Master switch. Off: everything runs on the processor, whatever is set below.")
        v.addWidget(on)
        note = QtWidgets.QLabel(
            "When the app starts, it times each heavy job on the graphics card and on the processor, checks "
            "that both give the same answer, and uses whichever is faster. With the GPU, the waterfall also "
            "averages every sample instead of a sample of them, so the noise floor is smoother.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #9e9e9e")
        v.addWidget(note)

        # ---- manual controls on top of the automatic choice
        mg = QtWidgets.QGroupBox("Processor / GPU split")
        mf = QtWidgets.QGridLayout(mg)
        combos = {}
        names = {"auto": "Automatic (measured)", "cpu": "Processor", "gpu": "GPU"}
        for r_, (op, label) in enumerate(accel.TASKS.items()):
            mf.addWidget(QtWidgets.QLabel(label), r_, 0)
            cb = QtWidgets.QComboBox()
            for c in accel.CHOICES:
                cb.addItem(names[c], c)
            cb.setToolTip("Automatic: wherever it measured faster (with the balance below).\n"
                          "Processor / GPU: always there. A job that failed the GPU check stays on the processor.")
            mf.addWidget(cb, r_, 1, 1, 2)
            combos[op] = cb
        r_ = len(accel.TASKS)
        mf.addWidget(QtWidgets.QLabel("Balance (Automatic jobs)"), r_, 0)
        bal = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        bal.setRange(0, len(accel.BALANCE) - 1)
        bal.setPageStep(1)
        bal.setTickPosition(QtWidgets.QSlider.TicksBelow)
        bal.setToolTip("Left: keep work on the processor unless the GPU is much faster.\n"
                       "Right: send more work to the GPU to free the processor, even if the GPU is a bit slower.")
        mf.addWidget(bal, r_, 1)
        bal_lbl = QtWidgets.QLabel("")
        bal_lbl.setMinimumWidth(260)
        bal_lbl.setWordWrap(True)
        mf.addWidget(bal_lbl, r_, 2)
        r_ += 1
        mf.addWidget(QtWidgets.QLabel("GPU memory cap"), r_, 0)
        mem = QtWidgets.QSpinBox()
        mem.setRange(0, 100)
        mem.setSingleStep(5)
        mem.setSuffix(" % of the card")
        mem.setSpecialValueText("No cap")
        mem.setToolTip("The most graphics memory this app keeps for its work. A job that needs more runs on\n"
                       "the processor instead. Leave room for games or other GPU programs running alongside.")
        mf.addWidget(mem, r_, 1)
        mem_lbl = QtWidgets.QLabel("")
        mem_lbl.setStyleSheet("color: #9e9e9e")
        mf.addWidget(mem_lbl, r_, 2)
        r_ += 1
        reset = QtWidgets.QPushButton("Reset to automatic")
        reset.setToolTip("Every job back to Automatic, balance in the middle, no memory cap.")
        mf.addWidget(reset, r_, 0)
        cores = QtWidgets.QLabel(
            "The graphics driver shares the card's CUDA cores between all programs: an app can't reserve a "
            "number of them. These settings regulate the load instead, by choosing which work goes to the card "
            "and how much of its memory this app may hold.")
        cores.setWordWrap(True)
        cores.setStyleSheet("color: #9e9e9e")
        mf.addWidget(cores, r_ + 1, 0, 1, 3)
        mf.setColumnStretch(2, 1)
        v.addWidget(mg)

        def show_manual():
            m = accel.manual()
            for op, cb in combos.items():
                cb.blockSignals(True)
                cb.setCurrentIndex(max(0, cb.findData(m.overrides.get(op, "auto"))))
                cb.blockSignals(False)
            bal.blockSignals(True)
            bal.setValue(m.balance)
            bal.blockSignals(False)
            bal_lbl.setText(accel.BALANCE[m.balance][0])
            mem.blockSignals(True)
            mem.setValue(m.mem_limit_pct)
            mem.blockSignals(False)
        show_manual()

        def changed():
            for op, cb in combos.items():
                accel.set_override(op, cb.currentData())
            accel.set_balance(bal.value())
            if mem.value() != accel.memory_limit_pct():
                accel.set_memory_limit(mem.value())
            bal_lbl.setText(accel.BALANCE[bal.value()][0])
            self._save_gpu_manual()
            fill()
        for cb in combos.values():
            cb.currentIndexChanged.connect(lambda _i: changed())
        bal.valueChanged.connect(lambda _v: changed())
        mem.valueChanged.connect(lambda _v: changed())

        def do_reset():
            accel.reset_manual()
            self._save_gpu_manual()
            show_manual()
            fill()
        reset.clicked.connect(do_reset)

        table = QtWidgets.QTableWidget(0, 5)
        table.setHorizontalHeaderLabels(["Job", "Runs on", "Why", "Processor (ms)", "GPU (ms)"])
        table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        v.addWidget(table, 1)
        status = QtWidgets.QLabel("")
        v.addWidget(status)
        if not i.ok:                     # nothing to split or time without a card: keep the window short
            for w_ in (on, note, mg, table, status):
                w_.hide()
            dlg.resize(640, dlg.sizeHint().height())

        def fill():
            d = accel.decisions()
            table.setRowCount(0)
            for k, r in d.items():
                row = table.rowCount()
                table.insertRow(row)
                gpu, why = accel.where(k.split("|")[0], k)
                for c, val in enumerate((r.get("label", k), "GPU" if gpu else "processor", why,
                                         r.get("cpu_ms", ""), r.get("gpu_ms", ""))):
                    it = QtWidgets.QTableWidgetItem(f"{val:.2f}" if isinstance(val, float) else str(val))
                    if c == 1 and gpu:
                        it.setForeground(QtGui.QColor("#81c784"))
                    table.setItem(row, c, it)
            if i.ok and not accel.tuning_done():
                status.setText("Measuring… (the table fills in as each job is timed)")
            elif d:
                n, total = accel.gpu_job_count()
                status.setText(f"{n} of {total} jobs run on the GPU.")
            else:
                status.setText("")
            live.setText(self._gpu_live_text())
            used, held = accel.memory_in_use()
            mem_lbl.setText(f"this app: {sysmon.fmt_mb(used / 2 ** 20)} in use, "
                            f"{sysmon.fmt_mb(held / 2 ** 20)} held" if held else "")
        fill()
        timer = QtCore.QTimer(dlg)
        timer.timeout.connect(fill)
        timer.start(1000)

        def toggled(c):
            self.settings.setValue("gpu_enabled", bool(c))
            accel.set_enabled(bool(c))
            fill()
        on.toggled.connect(toggled)
        row = QtWidgets.QHBoxLayout()
        again = QtWidgets.QPushButton("Measure again")
        again.setEnabled(i.ok)
        again.setToolTip("Times every job again (after a driver update, or with fewer programs open).")

        def remeasure():
            if not accel.tuning_done():
                return
            accel.forget_tuning()
            self._gpu_tuner = accel.Tuner(use_cache=False)
            self._gpu_tuner.start()
            fill()
        again.clicked.connect(remeasure)
        row.addWidget(again)
        details = QtWidgets.QPushButton("Copy details")
        details.setToolTip("Copies the step-by-step GPU check (driver, CUDA, which step failed) to the clipboard.")

        def copy_details():
            try:
                with open(accel.probe_log_path(), encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                text = f"{i.name or 'no card'}: {i.reason or 'ok'}"
            QtWidgets.QApplication.clipboard().setText(f"HackRF Studio {__version__} GPU check\n{text}")
            self.status("GPU check copied: paste it into a message.", 6000)
        details.clicked.connect(copy_details)
        row.addWidget(details)
        if edition.IS_GPU:
            parts = QtWidgets.QPushButton("Test every GPU part")
            parts.setToolTip("Tries the driver, each NVIDIA library, each module and the card one by one,\n"
                             "and lists which ones work. Copy details then has the whole list.")

            def test_parts():
                QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
                try:
                    res = accel.parts_check()
                finally:
                    QtWidgets.QApplication.restoreOverrideCursor()
                bad = [r for r in res if not r[1]]
                box = QtWidgets.QDialog(dlg)
                box.setWindowTitle("GPU parts")
                box.resize(760, 520)
                bv = QtWidgets.QVBoxLayout(box)
                bv.addWidget(QtWidgets.QLabel(
                    f"<b>{len(res) - len(bad)} of {len(res)} parts work.</b>"
                    + (f" {len(bad)} failed (listed first)." if bad else " Everything loaded.")))
                txt = QtWidgets.QPlainTextEdit()
                txt.setReadOnly(True)
                txt.setPlainText("\n".join(f"{'FAIL' if not ok else 'OK  '}  {n}: {d}"
                                           for n, ok, d in bad + [r for r in res if r[1]]))
                bv.addWidget(txt, 1)
                bb = QtWidgets.QHBoxLayout()
                cp_ = QtWidgets.QPushButton("Copy list")
                cp_.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(
                    f"HackRF Studio {__version__} GPU parts\n" + txt.toPlainText()))
                bb.addWidget(cp_)
                bb.addStretch(1)
                ok_ = QtWidgets.QPushButton("Close")
                ok_.clicked.connect(box.accept)
                bb.addWidget(ok_)
                bv.addLayout(bb)
                box.exec()
            parts.clicked.connect(test_parts)
            row.addWidget(parts)
        if os.name == "nt":
            sc = QtWidgets.QPushButton("Create desktop icon")
            sc.clicked.connect(self.on_create_desktop_icon)
            row.addWidget(sc)
        row.addStretch(1)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(dlg.accept)
        row.addWidget(close)
        v.addLayout(row)
        return dlg

    def _gpu_live_text(self) -> str:
        mon = getattr(self, "_gpu_mon", None)
        r = mon.latest if mon is not None else None
        if r is None:
            return ""
        util = f"{r.util_pct:.0f}% busy" if r.util_pct is not None else "load unknown"
        return (f"Card now: {util}, memory {sysmon.fmt_mb(r.mem_used_mb)} of {sysmon.fmt_mb(r.mem_total_mb)} "
                f"(all programs; from {r.source})")

    # ---- CPU / GPU monitors on the status bar ---------------------------------------
    def _start_monitors(self, sb):
        self._cpu_mon = sysmon.CpuMonitor()
        self.cpu_meter = LoadMeter("CPU", "#4fc3f7")
        self.cpu_meter.setToolTip("Processor used by HackRF Studio (blue), and by the whole PC (grey line).\n"
                                  "Click for details.")
        self.cpu_meter.clicked.connect(self._on_monitor_clicked)
        sb.addPermanentWidget(self.cpu_meter)
        self._gpu_mon = None
        self.gpu_meter = None
        if edition.IS_GPU:
            self._gpu_mon = sysmon.GpuMonitor(interval=2.0)
            self._gpu_mon.start()
            self.gpu_meter = LoadMeter("GPU", "#81c784")
            self.gpu_meter.setToolTip("Graphics card load (all programs). Click for GPU settings.")
            self.gpu_meter.clicked.connect(self.on_gpu_dialog)
            sb.addPermanentWidget(self.gpu_meter)
        self._mon_timer = QtCore.QTimer(self)
        self._mon_timer.timeout.connect(self._update_monitors)
        self._mon_timer.start(2000)

    def _update_monitors(self):
        app_pct, sys_pct = self._cpu_mon.sample()
        if app_pct is not None:
            txt = f"CPU {app_pct:.0f}%" + (f" · PC {sys_pct:.0f}%" if sys_pct is not None else "")
            self.cpu_meter.push(app_pct, txt, sys_pct)
        if self.gpu_meter is not None:
            r = self._gpu_mon.latest
            if r is not None:
                util = f"{r.util_pct:.0f}%" if r.util_pct is not None else "?"
                self.gpu_meter.push(r.util_pct, f"GPU {util} · {sysmon.fmt_mb(r.mem_used_mb)}/"
                                    f"{sysmon.fmt_mb(r.mem_total_mb)}")
                self.gpu_meter.setToolTip(f"{r.name or 'Graphics card'}: {util} busy, memory "
                                          f"{sysmon.fmt_mb(r.mem_used_mb)} of {sysmon.fmt_mb(r.mem_total_mb)} "
                                          f"(all programs, {r.source}).\nClick for GPU settings.")
            elif not self._gpu_mon.available:
                self.gpu_meter.push(None, "GPU –")
                self.gpu_meter.setToolTip(f"Can't read the graphics card's load: {self._gpu_mon.error or '?'}.\n"
                                          "Click for GPU settings.")

    def _on_monitor_clicked(self):
        if edition.IS_GPU:
            self.on_gpu_dialog()
            return
        m = self._cpu_mon
        app_pct = "?" if m.app_pct is None else f"{m.app_pct:.0f}%"
        sys_pct = "?" if m.sys_pct is None else f"{m.sys_pct:.0f}%"
        QtWidgets.QMessageBox.information(
            self, "Processor load",
            f"HackRF Studio: {app_pct} of the whole processor ({m.ncpu} logical cores = 100%).\n"
            f"Whole PC: {sys_pct}.\n\n"
            "To use less: lower the sample rate or the FFT size, close tabs that decode in the background "
            "(trunking, ACARS, Remote ID), or try HackRF Studio GPU on a PC with an NVIDIA card.\n\n"
            f"(measured with {m.source})")

    def on_about(self):
        QtWidgets.QMessageBox.about(
            self, f"About {edition.APP_NAME}",
            f"<b>{edition.APP_NAME} {__version__}</b><br>{accel.summary()}<br><br>Receive-only spectrum, listening, recording, "
            f"decoding (RDS, APRS, AIS, ADS-B, SAME, tones, Morse), scanning and band-survey app "
            f"for the HackRF One, with a drone tracker (Remote ID over Bluetooth and Wi-Fi, signal finder) "
            f"and an analog FPV video viewer.<br><br>"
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

    def _report_last_update(self) -> bool:
        """Says so if the last update didn't work. True if it is being installed again right now."""
        if not (updater.is_frozen() and os.name == "nt"):
            return False
        r = updater.check_last_update()
        if r is None:
            return False
        if r.status == "ok":
            updater.clear_pending_update()
            self.status(f"Updated to {__version__}.", 10000)
            return False
        choice = self._ask_update_problem(updater.describe_problem(r))
        if choice == "page":
            updater.clear_pending_update()       # the user takes it from here
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(updater.RELEASES_PAGE))
            return False
        if choice != "retry":
            # a half-copied or still running update must come up again on the next start; after
            # the others this copy is simply the old version, and the daily check offers the update
            if r.status not in ("incomplete", "unfinished"):
                updater.clear_pending_update()
            return False
        if r.can_retry_from_disk():
            self._install_and_quit(r.new_dir, r.expected)
            return True
        self._reinstall = True
        self.check_updates(quiet=False)
        return True

    def _ask_update_problem(self, text: str) -> str:
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Update didn't finish", text, parent=self)
        retry = box.addButton("Try again", QtWidgets.QMessageBox.AcceptRole)
        page = box.addButton("Open the releases page", QtWidgets.QMessageBox.ActionRole)
        later = box.addButton("Not now", QtWidgets.QMessageBox.RejectRole)
        box.setDefaultButton(retry)
        box.setEscapeButton(later)
        box.exec()
        return {retry: "retry", page: "page"}.get(box.clickedButton(), "later")

    def _on_update_failed(self, msg: str, quiet: bool):
        self._checking = False
        reinstall, self._reinstall = self._reinstall, False
        if not quiet or reinstall:
            QtWidgets.QMessageBox.warning(self, "Check for updates", f"Couldn't reach GitHub.\n\n{msg}")

    def _on_update_found(self, rel, quiet: bool):
        self._checking = False
        self.settings.setValue("last_update_check", time.time())
        # "Try again" after a failed update: also when this version is only partly installed
        reinstall, self._reinstall = self._reinstall, False
        if reinstall and rel.asset_url and not updater.is_newer(__version__, rel.version):
            self._start_download(rel)
            return
        if not updater.is_newer(rel.version) and not reinstall:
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
        self._dl_version = rel.version
        dlg = QtWidgets.QProgressDialog("Downloading update…", "Cancel", 0, 100, self)
        dlg.setWindowTitle("HackRF Studio update")
        dlg.setWindowModality(QtCore.Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.canceled.connect(lambda: setattr(self, "_dl_cancel", True))
        self._dl_dialog = dlg
        dest = os.path.join(updater.tempfile.gettempdir(), updater.ASSET_NAME)
        # Tony: "the radio should never start during the download". Stop it, and keep it stopped
        # (no start-up FM, no auto-recovery, Start greyed out) until the update is done or cancelled.
        self._set_updating(True)
        self._dl_t0, self._dl_last = time.monotonic(), (time.monotonic(), 0)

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

    def _set_updating(self, on: bool, why: str = "while the update downloads") -> None:
        self._updating = on
        if on and self.start_btn.isChecked():
            self.start_btn.setChecked(False)
        if on:
            self._stop_transmit()
            self.transmit.arm_chk.setChecked(False)
        self.transmit.arm_chk.setEnabled(not on)
        self.start_btn.setEnabled(not on)
        self.start_btn.setToolTip(f"The radio stays off {why}." if on else "")
        self.status(f"Radio stopped {why}." if on else "Ready.", 0 if on else 4000)

    def _release_for_firmware(self):
        self._stop_transmit()
        if self.start_btn.isChecked():
            self.start_btn.setChecked(False)
            self.status("Stopped the radio so its firmware can be read or updated.", 8000)

    def _on_download_progress(self, done: int, total: int):
        if total:
            self._dl_dialog.setValue(int(done * 100 / total))
            el = max(1e-3, time.monotonic() - getattr(self, "_dl_t0", time.monotonic()))
            rate = done / el
            left = (total - done) / rate if rate > 0 else 0
            eta = f"about {left / 60:.0f} min left" if left >= 90 else f"about {left:.0f} s left"
            self._dl_dialog.setLabelText(
                f"Downloading update… {done / 1e6:.0f} of {total / 1e6:.0f} MB\n"
                f"{rate / 1e6:.1f} MB/s, {eta}. The radio stays off until it's done.")

    def _on_download_done(self, new_dir: str, err: str):
        self._dl_dialog.close()
        if err:
            self._set_updating(False)
            if not self._dl_cancel:
                QtWidgets.QMessageBox.warning(self, "Update failed", err)
            return
        self._install_and_quit(new_dir, self._dl_version)

    def _install_and_quit(self, new_dir: str, version: str):
        try:
            updater.launch_installer_and_quit(new_dir, version)
        except Exception as e:
            self._set_updating(False)
            QtWidgets.QMessageBox.warning(self, "Update failed", f"{type(e).__name__}: {e}")
            return
        self.close()

    def _build_status(self):
        sb = self.statusBar()
        self.drop_lbl = QtWidgets.QLabel("")
        self.drop_lbl.setStyleSheet("color: #ffb74d; font-weight: bold")
        self.drop_lbl.setToolTip("The PC isn't reading the HackRF fast enough, so some samples are lost.\n"
                                 "Lower the sample rate, close other programs, or plug the HackRF\n"
                                 "straight into a USB port on the PC instead of a hub.")
        sb.addPermanentWidget(self.drop_lbl)
        self._drops = (None, 0, 0.0)       # (source, overflow count, time) of the last check
        self._drop_hint_at = 0.0
        self.ovl_lbl = QtWidgets.QLabel("")
        self.ovl_lbl.setStyleSheet("color: #ff5252; font-weight: bold")
        sb.addPermanentWidget(self.ovl_lbl)
        self.gpu_lbl = QtWidgets.QLabel("")
        self.gpu_lbl.setStyleSheet("color: #81c784")
        self.gpu_lbl.mouseReleaseEvent = lambda _e: self.on_gpu_dialog()
        sb.addPermanentWidget(self.gpu_lbl)
        self._start_monitors(sb)

    def status(self, msg: str, ms: int = 6000):
        self.statusBar().showMessage(msg, ms)

    # ================================================================ settings
    def _setting_num(self, key: str, default, kind=int):
        """A number from the settings; the default if it's missing or unreadable (the Windows
        registry hands values back as text, and an old or hand-edited one may not parse)."""
        try:
            return kind(float(self.settings.value(key, default)))
        except (TypeError, ValueError):
            return default

    def _load_settings(self):
        s = self.settings
        if s.value("geometry"):
            self.restoreGeometry(s.value("geometry"))
        if s.value("window_state"):
            self.restoreState(s.value("window_state"))
        self.dir_edit.setText(str(s.value("rec_dir", "") or "")
                              or os.path.join(os.path.expanduser("~"), "HackRF Recordings"))
        radio = s.value("radio", "hackrf")
        if radio not in ("hackrf", "sim"):
            i = self.src_combo.findData(radio)
            if i >= 0:
                self.src_combo.setCurrentIndex(i)
                self.on_radio_changed()
        last = self.rate_combo.count() - 1
        self.rate_combo.blockSignals(True)
        self.rate_combo.setCurrentIndex(max(0, min(last, self._setting_num("rate_idx", 3))))
        self.rate_combo.blockSignals(False)
        last = self.step_combo.count() - 1
        self.step_combo.setCurrentIndex(max(0, min(last, self._setting_num("step_idx", 7))))
        self.freq_box.setSingleStep(self.step_combo.currentData() / 1e6)
        self.mode_combo.setCurrentText(str(s.value("mode", "WFM")))
        self.on_mode(self.mode_combo.currentText())
        self.lna[1].setValue(self._setting_num("lna", 16) // 8)
        self.vga[1].setValue(self._setting_num("vga", 20) // 2)
        if s.value("auto_gain_v2") is None:      # on for everyone once (Tony: "checked at start"), then theirs
            self.auto_gain.setChecked(True)
            s.setValue("auto_gain_v2", True)
        else:
            self.auto_gain.setChecked(str(s.value("auto_gain", "true")).lower() == "true")
        self.vol[1].setValue(self._setting_num("vol", 50))
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(self._setting_num("freq", 100.1e6, float) / 1e6)
        self.freq_box.blockSignals(False)
        self.engine.listen_freq = self.freq_box.value() * 1e6
        self._sync_view()

    def _save_settings(self):
        if getattr(self, "_restoring_defaults", False):
            return
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("window_state", self.saveState())
        s.setValue("rec_dir", self.dir_edit.text())
        s.setValue("rate_idx", self.rate_combo.currentIndex())
        s.setValue("radio", self.src_combo.currentData())
        s.setValue("step_idx", self.step_combo.currentIndex())
        s.setValue("mode", self.mode_combo.currentText())
        lna, vga, _amp = self._user_gains or self._gains()
        s.setValue("lna", lna)
        s.setValue("vga", vga)
        s.setValue("auto_gain", self.auto_gain.isChecked())
        self.display.save()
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
            self._stop_drone_modes(leave=False)
            self.engine.stop()
            self.engine.listening = self.speed_combo.currentData() == 1.0
            self.start_btn.setText("▶ Start")
            self.status("Stopped")
            return
        self._stop_sweeps()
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
            elif self._radio_profile() is not None:
                prof = self._radio_profile()
                rate = self._fit_rate(rate)
                src = SoapySource(rate, center, driver=prof.driver)
                src.set_gain("LNA", self.lna[1].value() * 8)
                src.set_gain("VGA", self.vga[1].value() * 2)
                src.set_gain("AMP", 14 if self.amp.isChecked() else 0)
            else:
                src = SimulatedSource(min(rate, self._sim_cap), center)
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
        self._stop_drone_modes()
        src = self.engine.source
        self.engine.set_listen_freq(hz)
        if src is not None and src.can_tune:
            half = src.sample_rate / 2
            off = hz - src.center_freq
            if recenter or abs(off) > 0.9 * half or abs(off) < self._bandwidth() / 2:
                new_center = hz - self._tune_offset()
                self.engine.set_center_freq(new_center)
                src.center_freq = new_center  # for immediate display; radio thread applies it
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
        self._fpv_auto_stop()
        self._stop_extra()
        if p.mode == "ADSB":
            self.aircraft.set_running(True)
            self.start_adsb()
            return
        if p.mode == "AIS":
            self.start_ais()
            return
        if p.mode == "FPV":
            self.tabs.setCurrentWidget(self.fpv_view)
            self.start_video(p.freq)
            return
        if p.mode == "RID":
            plan = AUTO if "auto" in p.name.lower() else plan_for_freq(p.freq)
            self.drones_view.select_plan(plan)
            self.tabs.setCurrentWidget(self.drones_view)
            self.drones_view.tabs.setCurrentIndex(0)
            self.start_drones(plan)
            return
        if p.mode in TAB_MODES:
            self.open_receiver_for(p)
            return
        self._stop_drone_modes()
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
        self._stop_extra()
        self.tabs.setCurrentWidget(self.aircraft)
        self._stop_drone_modes()
        src = self.engine.source
        if isinstance(src, FileSource):
            if not AdsbReceiver.supported(src.sample_rate, src.center_freq):
                QtWidgets.QMessageBox.warning(
                    self, "ADS-B", "This recording isn't centred on 1090 MHz at 2, 4 or 8 Msps, "
                    "so it can't be decoded. Close it to use the HackRF.")
                self.aircraft.set_running(False)
                return
        else:
            if not self._radio_check(ADSB_FREQ, ADSB_RATE, "ADS-B"):
                self.aircraft.set_running(False)
                return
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
            if isinstance(src, SoapySource):
                # ADS-B is weak and bursty: more gain than for broadcast FM
                self._mode_gains(32, 40, True)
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
        self._restore_user_gains()
        self.engine.listening = self.speed_combo.currentData() == 1.0
        self.aircraft.set_running(False)

    # ---- AIS (ships) -----------------------------------------------------------
    def start_ais(self):
        self._stop_extra()
        self.tabs.setCurrentWidget(self.aircraft)
        if self.engine.adsb is not None:
            self.stop_adsb()
        if self.engine.scanner is not None:
            self.stop_scan()
        self._stop_drone_modes()
        src = self.engine.source
        if isinstance(src, FileSource):
            if not AisReceiver.supported(src.sample_rate, src.center_freq):
                QtWidgets.QMessageBox.warning(
                    self, "AIS", "This recording doesn't include both AIS channels (161.975 and 162.025 MHz). "
                    "Close it to use the HackRF.")
                self.aircraft.set_ais_running(False)
                return
        else:
            if not self._radio_check(AIS_CENTER, AIS_RATE, "AIS"):
                self.aircraft.set_ais_running(False)
                return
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
            if isinstance(src, SoapySource):
                self._mode_gains(32, 30, False)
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
        self._restore_user_gains()
        self.engine.listening = self.speed_combo.currentData() == 1.0
        self.aircraft.set_ais_running(False)

    # ---- 0.5: weather satellites, LoRa/Meshtastic, alerts, recordings ---------------------------
    def _build_v05_tabs(self):
        from .decoders.meshtastic import MeshTracker
        from .lora_view import LoraView
        from .weather_view import WeatherView
        self.mesh_tracker = MeshTracker()
        self.aircraft.mesh = self.mesh_tracker
        self.aircraft.freq_getter = lambda: self.engine.listen_freq
        self._extra_kind = None            # "weather" | "lora" while engine.extra runs
        self._weather_sat = None
        self._doppler_t = 0.0
        self.weather = WeatherView(self.settings, self.aircraft.home, lambda: self.dir_edit.text(), _app_data_dir())
        self.weather.startRequested.connect(self.start_weather)
        self.weather.stopRequested.connect(self.stop_weather)
        self.weather.homeChanged.connect(self._on_weather_home)
        self.tabs.addTab(self.weather, "🛰 Weather satellites")
        self.lora = LoraView(self.mesh_tracker, self.settings)
        self.lora.startRequested.connect(self.start_lora)
        self.lora.stopRequested.connect(self.stop_lora)
        self.lora.showOnMap.connect(self._show_on_map)
        self.tabs.addTab(self.lora, "📡 LoRa / Meshtastic")
        self.alerts = AlertsView(self.settings)
        self.alerts.showOnMap.connect(self._show_on_map)
        self.alerts.notify.connect(self._on_alert)
        self.alerts.unreadChanged.connect(self._alerts_tab_title)
        self.tabs.addTab(self.alerts, "🔔 Alerts")
        self._build_v06_tabs()
        self.recordings = RecordingsView(self.settings, lambda: self.dir_edit.text())
        self.recordings.openIqRequested.connect(self.open_recording)
        self.tabs.addTab(self.recordings, "🎞 Recordings")
        self.tray = None
        if QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QtWidgets.QSystemTrayIcon(QtGui.QIcon(ICON) if os.path.isfile(ICON) else QtGui.QIcon(), self)
            self.tray.setToolTip("HackRF Studio")
            self.tray.messageClicked.connect(lambda: (self.showNormal(), self.activateWindow(),
                                                      self.tabs.setCurrentWidget(self.alerts)))

    def _build_v06_tabs(self):
        from .acars_view import AcarsView
        from .decoders.acars import AcarsTracker
        from .decoders.ism import SensorTracker
        from .decoders.sonde import SondeTracker
        from .remote_view import RemoteView
        from .sensors_view import SensorsView
        from .sonde_view import SondeView
        self.sensor_tracker = SensorTracker()
        self.sensors = SensorsView(self.sensor_tracker, self.settings)
        self.sensors.startRequested.connect(self.start_sensors)
        self.sensors.stopRequested.connect(lambda: self._stop_kind("ism", self.sensors))
        self.sensors.showUnknownChanged.connect(
            lambda on: self._extra_kind == "ism" and setattr(self.engine.extra, "show_unknown", on))
        self.sensors_host = self._host("🌡 Sensors && meters", [(self.sensors, "🌡 Sensors (315 / 433 / 915 MHz)")])
        from .remotefinder import RemoteFinderView
        self.remote_finder = RemoteFinderView(self.settings)
        self.remote_finder.deviceNeeded.connect(self.on_remote_finder_needs_device)
        self.remote_finder.nameRequested.connect(self.name_remote)
        self.sensors_host.addTab(self.remote_finder, "🔎 Remote frequency finder")
        self.sonde_tracker = SondeTracker()
        self.aircraft.sondes = self.sonde_tracker
        self.sonde = SondeView(self.sonde_tracker, self.settings)
        self.sonde.startRequested.connect(self.start_sonde)
        self.sonde.stopRequested.connect(lambda: self._stop_kind("sonde", self.sonde))
        self.sonde.showOnMap.connect(self._show_on_map)
        self.tabs.addTab(self.sonde, "🎈 Weather balloons")
        self.acars_tracker = AcarsTracker()
        self.aircraft.acars = self.acars_tracker
        self.acars = AcarsView(self.acars_tracker, self.settings)
        self.acars.startRequested.connect(self.start_acars)
        self.acars.stopRequested.connect(lambda: self._stop_kind("acars", self.acars))
        self.acars.showOnMap.connect(self._show_on_map)
        self.tabs.addTab(self.acars, "✉ ACARS")
        self.remote = None
        self.remote_view = RemoteView(self.settings)
        self.remote_view.startRequested.connect(self.start_remote)
        self.remote_view.stopRequested.connect(self.stop_remote)
        self.remote_view.pinChanged.connect(lambda p: self.remote is not None and self.remote.set_pin(p))
        self.remote_view.allowControlChanged.connect(
            lambda on: self.remote is not None and self.remote.set_allow_control(on))
        self.tabs.addTab(self.remote_view, "📱 Phone remote")
        self._build_v07_tabs()
        self._build_meters_tab()
        if self.remote_view.autostart_enabled():
            QtCore.QTimer.singleShot(1500, lambda: self.remote_view.toggle.setChecked(True))

    def on_reset_layout(self):
        """Put the panels, tabs and window size back the way they start (settings are kept)."""
        state, size = self._default_layout
        self.showNormal()
        self.restoreState(state)
        for d in self.findChildren(QtWidgets.QDockWidget):
            d.setFloating(False)
            d.show()
        self.resize(size)
        self.apply_style_layout()
        scr = (self.screen() or QtGui.QGuiApplication.primaryScreen()).availableGeometry()
        self.move(scr.center() - self.rect().center())
        self.tabs.setCurrentIndex(0)
        self.settings.remove("geometry")
        self.settings.remove("window_state")
        self.status("Layout reset: panels and window are back where they start.", 6000)

    def _build_v07_tabs(self):
        from . import railroad as RR
        from .camfinder_view import CameraFinderView
        from .decoders import activity as ACT, eot as E
        from .decoders.p25 import MultiTrunkTracker
        from .rail_view import RailView
        from .scrubback import ScrubBackView, ScrubBuffer
        from .trunk_view import TrunkView
        self.trunk_tracker = MultiTrunkTracker()
        self.trunk = TrunkView(self.trunk_tracker, self.settings)
        self.trunk.startRequested.connect(self.start_p25)
        self.trunk.stopRequested.connect(lambda: self._stop_kind("p25", self.trunk))
        from .trunkscan_view import TrunkScannerView
        self.tscan = TrunkScannerView(self.settings)
        self.tscan.audio_sink = self.audio.write
        self.tscan.location_provider = self._scan_location
        self.tscan.startRequested.connect(self.start_trunkscan)
        self.tscan.stopRequested.connect(lambda: self._stop_kind("trunkscan", self.tscan))
        self.tscan.findRequested.connect(self.start_ccfind)
        self.tscan.findStopRequested.connect(lambda: self._stop_kind("ccfind", self.tscan))
        self.tscan.alertRaised.connect(self._on_scan_alert)
        self.tscan.tuneRequested.connect(self._tune_station)
        self.tscan.preload_lists()
        self.trunk_host = self._host("📟 Trunk scanner", [(self.tscan, "📟 Scanner"),
                                                       (self.trunk, "📻 P25 control channel monitor")])
        self.eot_tracker, self.clip_tracker, self.act_tracker = E.EotTracker(), RR.ClipTracker(), ACT.ActivityTracker()
        self.rail = RailView(self.eot_tracker, self.clip_tracker, self.act_tracker, self.settings)
        self.rail.eot.startRequested.connect(self.start_eot)
        self.rail.eot.stopRequested.connect(lambda: self._stop_kind("eot", self.rail.eot))
        self.rail.channels.startRequested.connect(self.start_rail)
        self.rail.channels.stopRequested.connect(lambda: self._stop_kind("rail", self.rail.channels))
        self.rail.channels.squelchChanged.connect(
            lambda d: self._extra_kind == "rail" and setattr(self.engine.extra, "squelch_db", d))
        self.rail.channels.listenRequested.connect(lambda hz: self.freq_box.setValue(hz / 1e6))
        self.rail.activity.startRequested.connect(self.start_activity)
        self.rail.activity.stopRequested.connect(lambda: self._stop_kind("activity", self.rail.activity))
        self.tabs.addTab(self.rail, "🚂 Railroad && vehicles")
        self.camfinder = CameraFinderView(self.settings)
        self.camfinder.startRequested.connect(self.start_camfinder)
        self.camfinder.stopRequested.connect(self.stop_camfinder)
        self.camfinder.watchVideoRequested.connect(self._camfinder_watch)
        from .hotspots_view import HotspotsView
        self.hotspots = HotspotsView(self.settings)
        self.hotspots.startRequested.connect(self.start_hotspots)
        self.hotspots.stopRequested.connect(self.stop_hotspots)
        dv = self.drones_view.tabs                       # the drone signal finder joins the other finders
        dv.removeTab(dv.indexOf(self.finder))
        dv.setTabBarAutoHide(True)
        self.finder_host = self._host("📡 Signal finder", [(self.finder, "📡 Any signal (drones, transmitters)"),
                                                          (self.camfinder, "📷 Hidden cameras"),
                                                          (self.hotspots, "📶 Wi-Fi hotspots")])
        try:
            from .tv_view import TvView
            self.tv = TvView(self.settings, companion=self._companion)
            self.tv.releaseRadio.connect(self._release_for_gnuradio)
            self.tabs.addTab(self.tv, "📺 Digital TV")
        except ImportError:                     # Qt Multimedia missing: no TV tab
            self.tv = None
        self.scrub = ScrubBuffer()
        self.engine.scrub = self.scrub
        self.history = ScrubBackView(self.scrub, self.settings, folder=self.dir_edit.text())
        self.history.identified.connect(self._show_identified)
        self.history.saved.connect(lambda p: self.status(f"Saved {os.path.basename(p)}", 8000))
        self.tabs.addTab(self.history, "⏪ History")
        from .firmware_view import FirmwareView
        self.firmware = FirmwareView()
        self.firmware.releaseRadio.connect(self._release_for_firmware)
        self.firmware.busyChanged.connect(lambda on: self._set_updating(on, "while the radio's firmware is read "
                                                                            "or written"))
        self.tabs.addTab(self.firmware, "🔧 Firmware")
        from .transmit_view import TransmitView
        self.transmit = TransmitView(self.settings)
        self.transmit.deviceNeeded.connect(self.on_transmit_needs_device)
        self.transmit.stateChanged.connect(self._on_transmit_state)
        self.tabs.addTab(self.transmit, "📤 Transmit")
        self.tx_sign = QtWidgets.QPushButton()
        self.tx_sign.setToolTip("Press to stop sending")
        self.tx_sign.setStyleSheet("background:#c62828; color:white; font-weight:bold")
        self.tx_sign.clicked.connect(self.transmit.stop)
        self.tx_sign.hide()
        self.statusBar().addPermanentWidget(self.tx_sign)
        self.transmit.timer.timeout.connect(lambda: self.tx_sign.setText(self.transmit.on_air_text()))
        self.src_combo.currentIndexChanged.connect(self._set_transmit_practice)
        self._set_transmit_practice()
        self._replay_dialogs = []

    def _host(self, label: str, pages) -> QtWidgets.QTabWidget:
        """One tab that holds several related pages (features that did the same job, combined)."""
        h = QtWidgets.QTabWidget()
        h.setObjectName("subtabs")
        h.setDocumentMode(True)
        for w, name in pages:
            h.addTab(w, name)
        self.tabs.addTab(h, label)
        return h

    def _show(self, w: QtWidgets.QWidget):
        """Bring a page to the front, opening the combined tab (and any page tabs) it sits in."""
        for i in range(self.tabs.count()):
            top = self.tabs.widget(i)
            if top is w or top.isAncestorOf(w):
                self.tabs.setCurrentWidget(top)
                break
        par = w.parentWidget()
        while par is not None and par is not self:
            if isinstance(par, QtWidgets.QTabWidget) and not isinstance(par, type(self.tabs)):
                for k in range(par.count()):
                    pg = par.widget(k)
                    if pg is w or pg.isAncestorOf(w):
                        par.setCurrentIndex(k)
                        break
            par = par.parentWidget()

    def _build_meters_tab(self):
        from .decoders.meters import MeterTracker
        from .meters_view import MetersView
        self.meter_tracker = MeterTracker(os.path.join(self.dir_edit.text(), "Meters"))
        self.meters = MetersView(self.meter_tracker, self.settings)
        self.meters.startRequested.connect(self.start_meters)
        self.meters.stopRequested.connect(lambda: self._stop_kind("meters", self.meters))
        self.meters.bcdChanged.connect(
            lambda on: self._extra_kind == "meters" and setattr(self.engine.extra, "r900_bcd", on))
        self.sensors_host.addTab(self.meters, "🔌 Utility meters (900 MHz)")   # one place for sensors and meters

    def start_meters(self):
        from .decoders import meters
        self.meter_tracker.log_dir = os.path.join(self.dir_edit.text(), "Meters")
        center, fs, chans = meters.plan_tuning(self._rates())
        bcd = self.meters.r900_bcd()
        self._start_planned("meters", self.meters, center, fs, chans,
                            lambda fs_, ch: meters.MeterReceiver(fs_, ch, r900_bcd=bcd), gains=(32, 30, False))
        if self._extra_kind == "meters":
            c = chans[0]
            src = self.engine.source
            if isinstance(src, FileSource):
                fs, c = src.sample_rate, dict(c, lo=src.center_freq - 0.45 * src.sample_rate,
                                              hi=src.center_freq + 0.45 * src.sample_rate)
            self.meters.set_coverage(c["lo"], c["hi"], fs)
            self.status(f"Listening for utility meters on {c['lo'] / 1e6:.1f}-{c['hi'] / 1e6:.1f} MHz. "
                        "Most send every 10-60 s.", 10000)

    def _scan_location(self):
        f = self.aircraft.gps_fix()
        return (f.lat, f.lon) if f is not None else self.aircraft.home()

    def _on_scan_alert(self, ev: dict):
        self.status("🔔 " + str(ev.get("text", "")), 10000)
        try:
            QtWidgets.QApplication.beep()
            if getattr(self, "tray", None) is not None:
                if not self.tray.isVisible():          # Windows shows no balloon for a hidden tray icon
                    self.tray.show()
                self.tray.showMessage(edition.APP_NAME, str(ev.get("text", "")))
        except Exception:  # noqa: BLE001
            pass

    def _tune_station(self, hz: float, mode: str, name: str):
        """Tune from the trunk scanner's US list: listen there, whatever the radio was doing."""
        self.on_preset(Preset(hz, mode, name))
        if self.engine.source is None:
            self.start_btn.setChecked(True)

    def start_trunkscan(self):
        from . import trunkscan as TS
        src0 = self.engine.source
        fixed = isinstance(src0, FileSource)
        try:
            eng = self.tscan.build_engine(
                max_rate=max(self._rates()), rates=self._rates(),
                retune=None if fixed else (lambda hz: self.engine.set_center_freq(hz)),
                center_getter=lambda: self.engine.source.center_freq if self.engine.source else None,
                record_dir=os.path.join(self.dir_edit.text(), "Scanner"),
                log_dir=os.path.join(self.dir_edit.text(), "Trunking"),
                fixed_center=src0.center_freq if fixed else None, fixed_fs=src0.sample_rate if fixed else None)
        except ValueError as e:
            QtWidgets.QMessageBox.information(self, "Trunk scanner", str(e))
            self.tscan.set_running(None)
            return
        if self._start_extra("trunkscan", eng.center, eng.fs, gains=TS.GAINS) is None:
            eng.close()
            self.tscan.set_running(None)
            return
        self.engine.extra = eng
        self.tscan.set_running(eng)

    def start_ccfind(self):
        from . import trunkscan as TS
        fs = max(self._rates())
        f = self.tscan.build_finder(fs, retune=lambda hz: self.engine.set_center_freq(hz),
                                    center_getter=lambda: self.engine.source.center_freq if self.engine.source else None)
        src = self._start_extra("ccfind", f.first_center, fs, gains=TS.GAINS)
        if src is None or isinstance(src, FileSource):
            if isinstance(src, FileSource):
                QtWidgets.QMessageBox.information(self, "Find control channels",
                                                  "Finding control channels needs the live radio, not a recording.")
            self.tscan.set_finder(None)
            return
        self.engine.extra = f
        self.tscan.set_finder(f)

    def start_p25(self, chans):
        from .decoders import p25
        self.trunk_tracker.log_dir = os.path.join(self.dir_edit.text(), "Trunking")
        try:
            center, fs, planned = p25.plan_tuning(list(chans), self._rates())
        except ValueError as e:
            QtWidgets.QMessageBox.information(
                self, "Trunking", "Those control channels are too far apart to hear at the same time "
                f"(the radio covers {max(self._rates()) * 0.8 / 1e6:g} MHz at once). Remove the ones furthest "
                f"from the others, or run them as separate groups.\n\n({e})")
            self.trunk.set_running(False)
            return
        self._start_planned("p25", self.trunk, center, fs, planned, lambda fs_, ch: p25.P25Receiver(fs_, ch),
                            gains=(32, 30, False))

    def start_eot(self, kinds):
        from .decoders import eot as E
        try:
            center, fs, ch = E.plan_tuning(list(kinds), self._rates())
        except ValueError as e:
            QtWidgets.QMessageBox.information(self, "End-of-Train", str(e))
            self.rail.eot.set_running(False)
            return
        self._start_planned("eot", self.rail.eot, center, fs, ch, lambda fs_, c: E.EotReceiver(fs_, c),
                            gains=(32, 30, False))

    def start_rail(self, req):
        from . import railroad as RR
        try:
            center, fs, ch = RR.plan_tuning(req["channels"], self._rates())
        except ValueError as e:
            QtWidgets.QMessageBox.information(self, "Railroad", str(e))
            self.rail.channels.set_running(False)
            return
        self._start_planned("rail", self.rail.channels, center, fs, ch, lambda fs_, c: RR.DefectDetectorRecorder(
            fs_, c, req["folder"], req["squelch_db"], monitor=req.get("monitor", False)), gains=(32, 30, False))

    def start_activity(self, req):
        from .decoders import activity as ACT
        center, fs, _ = ACT.plan_tuning(req["kind"], req.get("wide", False))
        src_center = [center]

        def make(fs_, _c):
            s = self.engine.source
            return ACT.ActivityMonitor(fs_, req["kind"], s.center_freq if isinstance(s, FileSource) else src_center[0])
        self._start_planned("activity", self.rail.activity, center, fs, [], make, gains=(24, 20, False))

    def open_receiver_for(self, p: Preset):
        """Frequency list entry whose mode is a receiver tab: show that tab and start it tuned there."""
        f, m = p.freq, p.mode
        self._stop_drone_modes()
        for stop, on in ((self.stop_adsb, self.engine.adsb), (self.stop_ais, self.engine.ais),
                         (self.stop_scan, self.engine.scanner)):
            if on is not None:
                stop()
        if m == "GPS":
            self.tabs.setCurrentWidget(self.view)
            i = min(range(self.rate_combo.count()), key=lambda k: abs(self.rate_combo.itemData(k) - 4e6))
            self.rate_combo.setCurrentIndex(i)
            self.freq_box.setValue(f / 1e6)
            self.status("GPS is weaker than the noise floor, so it only shows as a slight rise; "
                        "a GPS receiver finds it by correlation.", 10000)
            return
        if m == "SENSOR":
            self.tabs.setCurrentWidget(self.sensors)
            i = self.sensors.band.findData(f)
            if i < 0:
                i = min(range(self.sensors.band.count()),
                        key=lambda k: abs((self.sensors.band.itemData(k) or 0) - f))
                if abs((self.sensors.band.itemData(i) or 0) - f) > 1e3:
                    i = self.sensors.band.findData(None)
                    self.sensors.custom_mhz.setValue(f / 1e6)
            if i >= 0:
                self.sensors.band.setCurrentIndex(i)
            self.start_sensors(float(self.sensors.selected_frequency()))
        elif m == "METER":
            self._show(self.meters)
            self.start_meters()
        elif m == "SONDE":
            self.tabs.setCurrentWidget(self.sonde)
            band = "1680" if f > 1000e6 else "400"
            (self.sonde.mode_1680 if band == "1680" else self.sonde.mode_400).setChecked(True)
            self.start_sonde([{"type": "search", "band": band}])
        elif m == "ACARS":
            self.tabs.setCurrentWidget(self.acars)
            self.start_acars([{"freq": f, "label": p.name}])
        elif m == "LORA":
            from .decoders import meshtastic as mesh
            self.tabs.setCurrentWidget(self.lora)
            chans = [c for c in self.lora.selected_channels() if abs(c["freq"] - f) < 1e3]
            if not chans:
                chans = [c for c in mesh.preset_channels(list(mesh.PRESETS)) if abs(c["freq"] - f) < 1e3][:1]
            if not chans:
                chans = mesh.preset_channels([mesh.DEFAULT_PRESET])
            self.start_lora(chans)
        elif m == "WXSAT":
            self.tabs.setCurrentWidget(self.weather)
            self.status("Pictures come only during a satellite pass: pick one in the list, or tick "
                        "Auto to record the next pass.", 10000)
        elif m == "EOT":
            self.tabs.setCurrentWidget(self.rail)
            self.rail.tabs.setCurrentWidget(self.rail.eot)
            self.start_eot(["EOT", "HOT"])
        elif m == "RAIL":
            self.tabs.setCurrentWidget(self.rail)
            self.rail.tabs.setCurrentWidget(self.rail.channels)
            req = self.rail.channels.request()
            req["channels"] = [f]
            self.start_rail(req)
        elif m in ("PTC", "TOLL", "FOB"):
            self.tabs.setCurrentWidget(self.rail)
            self.rail.tabs.setCurrentWidget(self.rail.activity)
            kind = {"PTC": "ptc", "TOLL": "toll"}.get(m) or ("fob315" if f < 400e6 else "fob433")
            self.start_activity({"kind": kind, "wide": False})
        elif m == "TRUNK":
            self._show(self.trunk)
            self.trunk.add_many(f"{f / 1e6:.5f}")
            self.start_p25([{"freq": f, "label": p.name}])
        elif m == "CAM":
            self._show(self.camfinder)
            self.camfinder._start()

    # camera finder (runs on engine.tool at 20 Msps, like the drone modes)
    def start_camfinder(self, o: dict):
        from .camfinder import CameraFinder
        self._stop_other_modes("cam")
        src = self.engine.source
        if isinstance(src, FileSource):
            f = CameraFinder(bands=o.get("bands", ()), wifi_channels=o.get("wifi_channels", []), tunable=False)
        else:
            src = self._ensure_wide(2437e6)
            if src is None:
                self.camfinder.attach(None)
                return
            if isinstance(src, SoapySource):
                self._mode_gains(32, 30, False)
            f = CameraFinder(bands=o.get("bands", ()), wifi_channels=o.get("wifi_channels", []))
        self.engine.tool = f
        self.camfinder.attach(f)
        self.status("Camera finder: sweeping for video transmitters and camera Wi-Fi.", 8000)

    def stop_camfinder(self, leave: bool = True):
        from .camfinder import CameraFinder
        if isinstance(self.engine.tool, CameraFinder):
            self.engine.tool = None
        self.camfinder.attach(None)
        self._restore_user_gains()
        if leave:
            self._leave_wide()

    # Wi-Fi hotspot locator (beacons only, 20 Msps, engine.tool like the camera finder)
    def start_hotspots(self, o: dict):
        from .hotspots import HotspotFinder
        self._stop_other_modes("hotspots")
        src = self.engine.source
        if isinstance(src, FileSource):
            f = HotspotFinder(o.get("channels") or [], tunable=False)
        else:
            src = self._ensure_wide(2412e6)
            if src is None:
                self.hotspots.attach(None)
                return
            if isinstance(src, SoapySource):
                self._mode_gains(32, 30, False)
            f = HotspotFinder(o.get("channels") or [])
        self.engine.tool = f
        self.hotspots.attach(f)
        self.status("Wi-Fi hotspot locator: hopping channels and listing networks from their beacons.", 8000)

    def stop_hotspots(self, leave: bool = True):
        from .hotspots import HotspotFinder
        if isinstance(self.engine.tool, HotspotFinder):
            self.engine.tool = None
        self.hotspots.attach(None)
        self._restore_user_gains()
        if leave:
            self._leave_wide()

    def _camfinder_watch(self, hz: float):
        self.stop_camfinder(leave=False)
        self.tabs.setCurrentWidget(self.fpv_view)
        self.start_video(hz)

    # decode a recording / identify
    def open_replay(self, path: str | None = None):
        from .replay import ReplayDialog
        d = ReplayDialog(self, self.dir_edit.text(), self.settings)
        self._replay_dialogs = [x for x in self._replay_dialogs if x.isVisible()] + [d]
        if path:
            d.open_file(path)
        d.show()

    def identify_here(self):
        from . import sigid
        e = self.engine
        if e.source is None:
            QtWidgets.QMessageBox.information(self, "Identify", "Start the radio first, then tune to the signal.")
            return
        f = e.listen_freq
        bw = max(25e3, float(self._bandwidth() or 25e3))
        t1 = time.time()
        # 2.5 s back, so short bursts (meters, remotes, sensors) are caught; shorter if that's all there is
        got = None
        rate = float(getattr(e.source, "sample_rate", 2e6) or 2e6)
        longest = max(0.6, min(2.6, 12e6 / rate + 0.1))     # keep the copy under ~100 MB at high rates
        for back in sorted({longest, 1.1 if longest > 1.1 else longest, 0.6}, reverse=True):
            got = self.scrub.extract_iq(t1 - back, t1 - 0.1, f - 2 * bw, f + 2 * bw)
            if got is not None and got[0].size >= 4096:
                break
        if got is None:
            self.status("No recent IQ to identify yet: let the radio run a second and try again.", 8000)
            return
        iq, center, fs, _t = got
        hw = getattr(e.source, "center_freq", None)
        self._show_identified(sigid.identify(iq, fs, center, f, notch_hz=hw,
                                             overloaded=bool(getattr(e, "overload", False))))

    def _show_identified(self, res: dict):
        from . import sigid
        self._last_sigid = (float(res.get("freq") or self.engine.listen_freq or 0.0), res)   # lockout tags
        lines = [sigid.summary_line(res), ""]
        for c in (res.get("candidates") or [])[:5]:
            lines.append(f"{c['confidence'] * 100:.0f}%  {c['name']}: {c['reason']}")
        for n in res.get("notes") or []:
            lines.append(f"Note: {n}")
        QtWidgets.QMessageBox.information(self, "Signal identifier", "\n".join(lines))

    # generic start/stop for the receivers on engine.extra
    def _stop_kind(self, kind: str, view):
        if self._extra_kind == kind:
            self._stop_extra()
        else:
            view.set_running(False)

    def _start_planned(self, kind: str, view, center: float, fs: float, chans: list, make, gains=(32, 30, False)):
        src = self._start_extra(kind, center, fs, gains=gains)
        if src is None:
            view.set_running(False)
            return
        if isinstance(src, FileSource):
            fs = src.sample_rate
            for ch in chans:
                if isinstance(ch, dict) and "freq" in ch:
                    ch["freq_offset"] = ch["freq"] - src.center_freq
                if isinstance(ch, dict) and ch.get("type") == "search":
                    ch["center"] = src.center_freq
        try:
            rx = make(fs, chans)
        except Exception as e:  # noqa: BLE001
            self._extra_kind = None
            QtWidgets.QMessageBox.warning(self, "Receiver", f"Couldn't start it:\n{e}")
            view.set_running(False)
            return
        self.engine.extra = rx
        view.set_running(True)

    def start_sensors(self, freq: float):
        from .decoders import ism
        center, fs, off = ism.plan_tuning(freq)
        show = self.sensors.show_unknown()
        holder = [{"freq": freq, "freq_offset": off}]
        self._start_planned("ism", self.sensors, center, fs, holder,
                            lambda fs_, ch: ism.IsmReceiver(fs_, ch[0]["freq_offset"], show_unknown=show),
                            gains=(24, 20, False))
        if self._extra_kind == "ism":
            self.status(f"Listening for sensors on {freq / 1e6:.2f} MHz. Most send every 15-60 s.", 10000)

    def start_sonde(self, req):
        from .decoders import sonde
        try:
            center, fs, chans = sonde.plan_tuning(list(req))
            p = self._radio_profile()
            if (p is not None and not isinstance(self.engine.source, FileSource) and p.can(center, fs)
                    and any(r.get("type") == "search" for r in req)):
                # a narrower radio searches the busiest part of the band (402-404 MHz) instead
                fs = self._fit_rate(2.4e6)
                half = 0.4 * fs
                center = 403e6
                chans = [{"type": "search", "kind": "400", "center": center, "lo": center - half, "hi": center + half}]
                self.status(f"The {p.name} is narrower than a HackRF, so it searches "
                            f"{(center - half) / 1e6:.1f}-{(center + half) / 1e6:.1f} MHz.", 10000)
        except ValueError as e:
            QtWidgets.QMessageBox.information(self, "Weather balloons", str(e))
            self.sonde.set_running(False)
            return
        self._start_planned("sonde", self.sonde, center, fs, chans, lambda fs_, ch: sonde.SondeReceiver(fs_, ch))
        if self._extra_kind == "sonde":
            self.status("Listening for weather balloons. NWS launches are around 5-6 AM and 5-6 PM Central.", 10000)

    def start_acars(self, chans):
        from .decoders import acars
        try:
            center, fs, planned = acars.plan_tuning(list(chans), self._rates())
        except ValueError as e:
            QtWidgets.QMessageBox.information(self, "ACARS", f"Those channels don't fit in one tuning: {e}")
            self.acars.set_running(False)
            return
        self._start_planned("acars", self.acars, center, fs, planned, lambda fs_, ch: acars.AcarsReceiver(fs_, ch),
                            gains=(32, 30, False))

    def _tick_v06(self):
        rx, kind = self.engine.extra, self._extra_kind
        if rx is None:
            return
        try:
            if kind == "ism":
                for ev in rx.take_events():
                    self.sensor_tracker.handle(ev)
                    self.aircraft.sensor_feed(ev)
                self.sensors.refresh(rx.stats())
            elif kind == "sonde":
                for f in rx.take_frames():
                    self.sonde_tracker.handle(f)
                self.sonde.refresh(rx.stats())
            elif kind == "acars":
                for m in rx.take_messages():
                    self.acars_tracker.handle(m)
                self.acars.refresh(rx.stats())
            elif kind == "p25":
                for m in rx.take_messages():
                    self.trunk_tracker.handle(m)
                self.trunk_tracker.flush_log()
                self.trunk.refresh(rx.stats())
            elif kind == "meters":
                for ev in rx.take_events():
                    self.meter_tracker.handle(ev)
                self.meters.refresh(rx.stats())
            elif kind in ("eot", "rail", "activity"):
                tr = {"eot": self.eot_tracker, "rail": self.clip_tracker, "activity": self.act_tracker}[kind]
                for ev in rx.take_events():
                    tr.handle(ev)
                if kind == "rail":
                    a = rx.take_audio()
                    if a is not None:
                        self.audio.write(a)
                self.rail.panel(kind).refresh(rx.stats())
        except Exception as e:  # noqa: BLE001
            self.status(f"Receiver update failed: {type(e).__name__}: {e}", 8000)

    # phone remote
    REMOTE_RECEIVERS = {"adsb": "ADS-B (aircraft)", "ais": "AIS (ships)", "rid": "Remote ID (drones)",
                        "lora": "LoRa / Meshtastic", "sensors": "433 MHz sensors", "sonde": "Weather balloons",
                        "acars": "ACARS"}

    def start_remote(self, d: dict):
        from .webremote import RemoteServer
        try:
            self.remote = RemoteServer(None, **d)
            self.remote.start()
        except (OSError, TypeError, ValueError) as e:
            self.remote = None
            host = d.get("host") or "0.0.0.0"
            hint = ("another program (or another copy of HackRF Studio) may be using it: pick a different port"
                    if host in ("0.0.0.0", "127.0.0.1") else
                    f"this PC may not have the address {host} any more: set Listen on to All networks")
            self.remote_view.set_error(f"Couldn't turn on remote access on port {d.get('port')}: {hint}.\n({e})")
            return
        self._remote_presets()
        self.audio.tap = lambda a, r: self.remote is not None and self.remote.push_audio(a, r)
        self.remote_view.pair_code = self.remote.new_pair_code
        self.remote_view.set_running(True, self.remote.urls())

    def stop_remote(self):
        if self.remote is not None:
            self.audio.tap = None
            try:
                self.remote.stop()
            finally:
                self.remote = None
        self.remote_view.pair_code = None
        self.remote_view.set_running(False, [])

    def _remote_presets(self):
        try:
            self.remote.push_presets([{"name": p.name, "freq": p.freq, "mode": p.mode, "group": g}
                                      for g, items in self.presets.groups() for p in items])
        except Exception:  # noqa: BLE001
            pass

    def _remote_running(self) -> dict:
        e = self.engine
        return {"adsb": e.adsb is not None, "ais": e.ais is not None, "rid": e.drones is not None,
                "lora": self._extra_kind == "lora", "sensors": self._extra_kind == "ism",
                "sonde": self._extra_kind == "sonde", "acars": self._extra_kind == "acars"}

    def _tick_remote(self):
        r = self.remote
        for c in r.take_commands():
            try:
                self._apply_remote(c)
            except Exception as ex:  # noqa: BLE001
                self.status(f"Phone command failed: {ex}", 5000)
        if self._ticks % 6 == 0:
            lna, vga, amp = self._gains()
            r.push_state({"freq": self.engine.listen_freq, "mode": self.mode_combo.currentText(),
                          "bw": self._bandwidth(), "lna": lna, "vga": vga, "amp": amp,
                          "running": self.engine.source is not None, "receivers": self._remote_running(),
                          "receiver_labels": self.REMOTE_RECEIVERS, "modes": list(MODES),
                          "status": self.statusBar().currentMessage()})
        if self._ticks % 30 == 0:
            self.remote_view.set_clients(r.clients())
            if r.clients():
                tr = {"aircraft": self.tracker.snapshot(), "drones": self.drone_tracker.snapshot(),
                      "mesh": self.mesh_tracker.positions()}
                try:
                    tr["ships"] = self.engine.decoders.ais.snapshot()
                    tr["aprs"] = self.engine.decoders.aprs.snapshot()
                except Exception:  # noqa: BLE001
                    pass
                if self.tracker.home:
                    tr["home"] = {"lat": self.tracker.home[0], "lon": self.tracker.home[1]}
                r.push_trackers(tr)

    def _apply_remote(self, c: dict):
        cmd = c.get("cmd")
        if cmd in ("tune", "preset"):
            if cmd == "preset" and c.get("mode") in MODES:
                self.mode_combo.setCurrentText(c["mode"])
            self.freq_box.setValue(float(c["freq"]) / 1e6)
        elif cmd == "mode" and c.get("mode") in MODES:
            self.mode_combo.setCurrentText(c["mode"])
        elif cmd == "gain":
            lna, vga, amp = self._gains()
            self._set_gains(c.get("lna", lna), c.get("vga", vga), c.get("amp", amp))
        elif cmd == "radio":
            self.start_btn.setChecked(bool(c.get("on")))
        elif cmd == "receiver":
            name, on = c.get("name"), bool(c.get("on"))
            running = self._remote_running().get(name)
            if running is None or running == on:
                return
            if name == "adsb":
                self.aircraft.set_running(on)
                self.start_adsb() if on else self.stop_adsb()
            elif name == "ais":
                self.start_ais() if on else self.stop_ais()
            elif name == "rid":
                self.start_drones(self.drones_view.plan_key()) if on else self.stop_drones()
            elif name == "lora":
                self.start_lora(self.lora.selected_channels()) if on else self.stop_lora()
            elif name == "sensors":
                self.start_sensors(self.sensors.selected_frequency()) if on else self._stop_kind("ism", self.sensors)
            elif name == "sonde":
                self.start_sonde(self.sonde.requests()) if on else self._stop_kind("sonde", self.sonde)
            elif name == "acars":
                self.start_acars(self.acars.selected_channels()) if on else self._stop_kind("acars", self.acars)

    def _show_on_map(self, lat: float, lon: float):
        self.tabs.setCurrentWidget(self.aircraft)
        self.aircraft.focus_point(lat, lon)

    def _on_weather_home(self, home):
        if home and self.aircraft.gps.kind == "manual":
            self.aircraft.lat_edit.setText(f"{home[0]:.5f}")
            self.aircraft.lon_edit.setText(f"{home[1]:.5f}")
            self.aircraft.apply_home(quiet=True)

    # alerts
    def _alerts_tab_title(self, n: int):
        i = self.tabs.indexOf(self.alerts)
        self.tabs.setTabText(i, f"🔔 Alerts ({n})" if n else "🔔 Alerts")
        self.tabs.tabBar().setTabTextColor(i, QtGui.QColor("#ffb74d") if n else QtGui.QColor())

    def _on_alert(self, alert):
        if self.alerts.sound_enabled():
            self.alerts.play_sound()
        if self.alerts.popup_enabled() and self.tray is not None:
            if not self.tray.isVisible():
                self.tray.show()
            self.tray.showMessage(alert.title, alert.detail or alert.what, self.alerts.tray_icon(alert), 8000)
        self.status(f"🔔 {alert.title}", 10000)

    def _tick_alerts(self):
        fpv = self._fpv_auto.hits if self._fpv_auto is not None else None
        self.alerts.check(adsb_tracker=self.tracker, drone_tracker=self.drone_tracker,
                          ais_tracker=self.engine.decoders.ais, fpv_hits=fpv, home=self.tracker.home)
        if self.tabs.currentWidget() is self.alerts and self.alerts.unread:
            self.alerts.mark_read()

    # narrowband receivers on engine.extra (weather satellites, LoRa)
    def _start_extra(self, kind: str, center: float, fs: float, gains=(32, 30, False)):
        """Stop whatever else runs and tune the HackRF to `center` at `fs`. Returns the source or None."""
        if not self._radio_check(center, fs, {"weather": "Weather satellites", "lora": "LoRa",
                                              "ism": "Sensors", "sonde": "Weather balloons",
                                              "acars": "ACARS", "p25": "P25 trunking",
                                              "trunkscan": "Trunk scanner", "ccfind": "Find control channels", "eot": "End-of-Train",
                                              "rail": "Railroad recorder",
                                              "activity": "Activity monitor",
                                              "meters": "Utility meters"}.get(kind, "This mode")):
            return None
        self._stop_other_modes("")
        self._stop_extra()
        src = self.engine.source
        if isinstance(src, FileSource):
            return src
        self.rate_combo.blockSignals(True)
        i = self.rate_combo.findData(fs)
        if i >= 0:
            self.rate_combo.setCurrentIndex(i)
        self.rate_combo.blockSignals(False)
        if src is None:
            self.engine.listen_freq = center
            self._sim_cap = max(4e6, fs)
            try:
                self.start_btn.setChecked(True)
            finally:
                self._sim_cap = 4e6
            src = self.engine.source
            if src is None:
                return None
        if src.sample_rate != fs and src.can_set_rate:
            self.engine.set_sample_rate(fs)
            src.sample_rate = fs
        if src.can_tune:
            self.engine.set_center_freq(center)
            src.center_freq = center
        self.engine.set_baseband_filter(None)
        if isinstance(src, SoapySource) and gains:
            self._mode_gains(*gains)
        self.engine.listening = False
        self.audio.clear()
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(center / 1e6)
        self.freq_box.blockSignals(False)
        self.engine.listen_freq = center
        self._extra_kind = kind
        self._sync_view()
        return src

    def _stop_extra(self):
        kind, rx = self._extra_kind, self.engine.extra
        if kind is None and rx is None:
            return
        self.engine.extra = None
        self._extra_kind = None
        if kind == "weather":
            try:
                self.weather.finish(rx)
            except Exception as e:  # noqa: BLE001
                self.status(f"Couldn't save the weather pictures: {e}", 10000)
            self._weather_sat = None
            self.weather.set_running(None)
        elif kind == "lora":
            if rx is not None:
                for f in rx.take_frames():
                    self.mesh_tracker.handle(f)
            self.lora.set_running(False)
        elif kind == "trunkscan":
            self.tscan.set_running(None)          # the engine is closed below (writes the last log rows)
        elif kind == "ccfind":
            self.tscan.set_finder(None)
        elif kind in ("ism", "sonde", "acars", "p25", "eot", "rail", "activity", "meters"):
            self._tick_v06()
            if kind == "p25":
                self.trunk_tracker.flush_log(force=True)
            {"ism": self.sensors, "sonde": self.sonde, "acars": self.acars, "p25": self.trunk,
             "eot": self.rail.eot, "rail": self.rail.channels, "activity": self.rail.activity,
             "meters": self.meters}[kind].set_running(False)
        if rx is not None:
            try:
                rx.close()
            except Exception:  # noqa: BLE001
                pass
        self._restore_user_gains()
        self.engine.listening = self.speed_combo.currentData() == 1.0

    # weather satellites (Meteor LRPT)
    WX_RATE = 2e6
    WX_OFFSET = 250e3        # the satellite sits this far above the HackRF's centre (away from the DC spike)

    def start_weather(self, sat):
        from .decoders.lrpt import LrptReceiver
        f = float(sat.get("freq_hz", 137.1e6))
        src = self._start_extra("weather", f - self.WX_OFFSET, self.WX_RATE, gains=(32, 30, False))
        if src is None:
            self.weather.set_running(None)
            return
        offset = f - src.center_freq
        dop = self.weather.doppler_for(sat)
        try:
            rx = LrptReceiver(src.sample_rate, offset + dop, mode=str(sat.get("lrpt_mode", "auto")))
        except Exception as e:  # noqa: BLE001
            self._extra_kind = None
            QtWidgets.QMessageBox.warning(self, "Weather satellites", f"Couldn't start the picture decoder:\n{e}")
            self.weather.set_running(None)
            return
        self._weather_sat = dict(sat, _offset=offset)
        self.engine.extra = rx
        self.weather.set_running(sat)
        self.status(f"Receiving {sat.get('name', 'the satellite')} on {f / 1e6:.3f} MHz. The picture builds up "
                    "while it's above the horizon.", 10000)

    def stop_weather(self):
        if self._extra_kind == "weather":
            self._stop_extra()
        else:
            self.weather.set_running(None)

    def _tick_weather(self):
        rx = self.engine.extra
        if rx is None or self._extra_kind != "weather":
            return
        now = time.monotonic()
        if now - self._doppler_t >= 1.0 and self._weather_sat is not None:
            self._doppler_t = now
            try:
                rx.set_offset(self._weather_sat["_offset"] + self.weather.doppler_for(self._weather_sat))
            except Exception:  # noqa: BLE001
                pass
        self.weather.update_from(rx)

    # LoRa / Meshtastic
    def start_lora(self, chans):
        from .decoders import lora as L
        try:
            center, fs, planned = L.plan_tuning(list(chans), self._rates())
        except ValueError as e:
            QtWidgets.QMessageBox.information(self, "LoRa", f"Those channels don't fit in one tuning: {e}")
            self.lora.set_running(False)
            return
        src = self._start_extra("lora", center, fs, gains=(32, 30, False))
        if src is None:
            self.lora.set_running(False)
            return
        if isinstance(src, FileSource):
            for ch in planned:
                ch["freq_offset"] = ch.get("freq", center + ch["freq_offset"]) - src.center_freq
            fs = src.sample_rate
        try:
            rx = L.LoraReceiver(fs, planned)
        except Exception as e:  # noqa: BLE001
            self._extra_kind = None
            QtWidgets.QMessageBox.warning(self, "LoRa", f"Couldn't start the LoRa receiver:\n{e}")
            self.lora.set_running(False)
            return
        self.engine.extra = rx
        self.lora.set_running(True)
        names = ", ".join(c.get("label", "") for c in planned)
        self.status(f"LoRa receiver running: {names}. Meshtastic nodes beacon every few minutes to hours, "
                    "so give it time.", 10000)

    def stop_lora(self):
        if self._extra_kind == "lora":
            self._stop_extra()
        else:
            self.lora.set_running(False)

    def _tick_lora(self):
        rx = self.engine.extra
        if rx is None or self._extra_kind != "lora":
            return
        for f in rx.take_frames():
            try:
                self.mesh_tracker.handle(f)
            except Exception as e:  # noqa: BLE001
                self.status(f"LoRa packet not understood: {e}", 5000)
        self.lora.refresh(rx.stats())

    # recordings tab -> playback
    def open_recording(self, path: str):
        self.on_open_file(path)

    # ---- 20 Msps drone modes: Remote ID, FPV video, channel scan, strength tracker ------------
    def _ensure_wide(self, center: float):
        """Make sure the radio runs at 20 Msps with a 20 MHz filter, tuned to `center` (live sources)."""
        if not self._radio_check(center, WIDE_RATE, "Drones and FPV video"):
            return None
        src = self.engine.source
        if isinstance(src, FileSource):
            return src
        self.rate_combo.blockSignals(True)
        self.rate_combo.setCurrentIndex(self.rate_combo.findData(WIDE_RATE))
        self.rate_combo.blockSignals(False)
        if src is None:
            self.engine.listen_freq = center + self._tune_offset()
            self._sim_cap = WIDE_RATE
            try:
                self.start_btn.setChecked(True)
            finally:
                self._sim_cap = 4e6
            src = self.engine.source
            if src is None:
                return None
        if src.sample_rate != WIDE_RATE and src.can_set_rate:
            self.engine.set_sample_rate(WIDE_RATE)
            src.sample_rate = WIDE_RATE
        if src.can_tune and src.center_freq != center:
            self.engine.set_center_freq(center)
            src.center_freq = center
        self.engine.set_baseband_filter(WIDE_RATE)
        self.engine.listening = False
        self.audio.clear()
        self.freq_box.blockSignals(True)
        self.freq_box.setValue(center / 1e6)
        self.freq_box.blockSignals(False)
        self.engine.listen_freq = center
        self._sync_view()
        return src

    def _leave_wide(self):
        """Back to normal listening once no 20 Msps drone mode is running."""
        e = self.engine
        if e.drones is not None or e.video is not None or e.tool is not None:
            return
        e.listening = self.speed_combo.currentData() == 1.0
        if e.source is None:
            return
        e.set_baseband_filter(None)
        if isinstance(e.source, SimulatedSource) and e.source.sample_rate > 4e6:
            e.set_sample_rate(4e6)          # the simulator is too slow for 20 Msps FM stations
            e.source.sample_rate = 4e6
            self.rate_combo.blockSignals(True)
            self.rate_combo.setCurrentIndex(self.rate_combo.findData(4e6))
            self.rate_combo.blockSignals(False)
        self._sync_view()

    def _stop_drone_modes(self, leave: bool = True, keep: str = ""):
        if keep not in ("video", "tool"):
            self._fpv_auto_stop()          # auto-scan itself uses the video decoder and the channel scan
        if keep != "rid" and self.engine.drones is not None:
            self.stop_drones(leave=False)
        if keep != "video" and self.engine.video is not None:
            self.stop_video(leave=False)
        if keep != "tool" and keep != "cam" and self.engine.tool is not None:
            self.stop_tool(leave=False)
        if leave:
            self._leave_wide()

    def _stop_other_modes(self, keep: str):
        if self.engine.adsb is not None:
            self.stop_adsb()
        if self.engine.ais is not None:
            self.stop_ais()
        if self.engine.scanner is not None:
            self.stop_scan()
        self._stop_sweeps()
        if keep != "extra":
            self._stop_extra()
        self._stop_drone_modes(leave=False, keep=keep)

    # Remote ID
    def start_drones(self, plan: str = AUTO):
        self._stop_other_modes("rid")
        src = self.engine.source
        if isinstance(src, FileSource):
            rx = RemoteIdReceiver(self.drone_tracker, plan, tunable=False)
        else:
            first = plan if plan in PLANS else AUTO_CYCLE[0][0]
            first = first if first in PLANS else "ble37"
            src = self._ensure_wide(plan_center(first))
            if src is None:
                self.drones_view.set_running(False)
                self.aircraft.set_rid_running(False)
                return
            if isinstance(src, SoapySource):
                self._mode_gains(32, 30, False)
            rx = RemoteIdReceiver(self.drone_tracker, plan)
        if len(rx.missing) == 2:
            QtWidgets.QMessageBox.warning(self, "Remote ID", "The Bluetooth and Wi-Fi receivers aren't installed "
                                          "in this copy of the app.")
            self.drones_view.set_running(False)
            self.aircraft.set_rid_running(False)
            self._leave_wide()
            return
        self.engine.drones = rx
        self.drones_view.set_running(True)
        self.aircraft.set_rid_running(True)
        what = PLANS[plan][0] if plan in PLANS else "Bluetooth and Wi-Fi in turn"
        self.status(f"Remote ID receiver running ({what}). Drones near you show up on the map within seconds "
                    "of being heard.", 10000)

    def stop_drones(self, leave: bool = True):
        self.engine.drones = None
        self._restore_user_gains()
        self.drones_view.set_running(False)
        self.aircraft.set_rid_running(False)
        if leave:
            self._leave_wide()

    def on_drone_plan(self, plan: str):
        rx = self.engine.drones
        if rx is not None and rx.tunable:
            rx.set_plan(plan)

    def on_show_drone(self, drone_id: str):
        self.tabs.setCurrentWidget(self.aircraft)
        self.aircraft.refresh()
        if drone_id:
            self.aircraft.focus_drone(drone_id)

    # FPV video
    def _new_video_decoder(self, src, hz: float):
        from . import fpv
        o = self.fpv_view.current_options()
        dec = fpv.VideoDecoder(src.sample_rate, standard=o["standard"], invert=o["invert"], max_fps=25.0,
                               color=o["color"])
        dec.offset_hz = hz - src.center_freq
        if o["audio"] and hasattr(dec, "audio_subcarrier_hz"):
            dec.audio_subcarrier_hz = o["audio"]
        return dec

    def _swap_video(self, dec):
        e = self.engine

        def swap():
            old, e.video = e.video, dec
            if old is not None:
                try:
                    old.close()
                except Exception:
                    pass
        e.call(swap)

    def start_video(self, hz: float):
        try:
            importlib.import_module(".fpv", __package__)
        except ImportError as ex:
            QtWidgets.QMessageBox.warning(self, "FPV video", f"The video decoder isn't installed ({ex}).")
            return
        self.tabs.setCurrentWidget(self.fpv_view)
        self._stop_other_modes("video")
        src = self.engine.source
        if isinstance(src, FileSource):
            if abs(hz - src.center_freq) > src.sample_rate / 2 - 4e6 or src.sample_rate < 10e6:
                QtWidgets.QMessageBox.warning(self, "FPV video", "This recording doesn't contain that channel "
                                              "(video needs a 10-20 Msps recording centred on it).")
                self.fpv_view.set_running(None)
                return
        else:
            src = self._ensure_wide(hz)
            if src is None:
                self.fpv_view.set_running(None)
                return
        try:
            dec = self._new_video_decoder(src, hz)
        except Exception as ex:
            QtWidgets.QMessageBox.warning(self, "FPV video", f"Couldn't start the video decoder:\n{ex}")
            self.fpv_view.set_running(None)
            self._leave_wide()
            return
        self._swap_video(dec)
        self._video_hz = hz
        from .dronefinder import fpv_channel
        self.fpv_view.set_running(hz, fpv_channel(hz) or "")
        self.status(f"FPV video on {hz / 1e6:.0f} MHz. Turn the gain up in the Controls panel if the picture "
                    "is noisy, down if it tears.", 10000)

    def stop_video(self, leave: bool = True):
        self._swap_video(None)              # the radio thread closes the decoder
        self._video_hz = None
        self.fpv_view.set_running(None)
        if leave:
            self._leave_wide()

    def on_video_options(self):
        if self._video_hz is not None and self.engine.video is not None and self.engine.source is not None:
            try:
                self._swap_video(self._new_video_decoder(self.engine.source, self._video_hz))
            except Exception as ex:
                self.status(f"Video decoder: {ex}")

    def start_fpv_scan(self, channels, then_watch: bool = False):
        if not channels:
            return
        self._stop_other_modes("tool")
        if self.engine.tool is not None:
            self.stop_tool(leave=False)
        src = self.engine.source
        if isinstance(src, FileSource):
            QtWidgets.QMessageBox.information(self, "FPV video", "Close the recording to scan with the HackRF.")
            return
        src = self._ensure_wide(channels[0][1])
        if src is None:
            return
        self._scan_then_watch = then_watch
        self.engine.tool = ChannelPowerScan(channels, bw=8e6)
        self.fpv_view.set_scanning(True)
        self.status(f"Measuring {len(channels)} video channels…")

    def stop_fpv_scan(self):
        if self._fpv_auto is not None:
            self._fpv_auto_stop()
            self._stop_drone_modes()
            return
        if isinstance(self.engine.tool, ChannelPowerScan):
            self.stop_tool()

    # FPV auto-scan: sweep, stop on live video, resume when it ends
    def on_fpv_auto(self, on: bool):
        if not on:
            if self._fpv_auto is not None:
                self._fpv_auto_stop()
                self._stop_drone_modes()
            return
        from .fpvscan import FpvAutoScan
        chans = self.fpv_view.channels()
        if not chans or isinstance(self.engine.source, FileSource):
            if isinstance(self.engine.source, FileSource):
                QtWidgets.QMessageBox.information(self, "FPV video", "Close the recording to scan with the HackRF.")
            self.fpv_view.set_auto_running(False)
            return
        self._fpv_auto = FpvAutoScan(chans, self.fpv_view.cycle_seconds())
        self.fpv_view.reset_hits_counter()
        self._fpv_auto_scan()
        if self._fpv_auto is not None:
            self.status(f"Auto-scan: sweeping {len(chans)} video channels; it stops on any live analog video.",
                        10000)

    def _fpv_auto_scan(self):
        """(Re)start the channel sweep for auto-scan."""
        a = self._fpv_auto
        if a is None:
            return
        if self.engine.video is not None:
            self.stop_video(leave=False)
        chans = a.sweep_channels()
        self.start_fpv_scan(chans, False)
        if not isinstance(self.engine.tool, ChannelPowerScan):     # couldn't start (no radio)
            self._fpv_auto_stop()
            return
        self.fpv_view.set_scanning(False)          # the Scan button stays a plain Scan button
        self.fpv_view.video.set_message("Auto-scan: sweeping for video…")

    def _fpv_auto_stop(self):
        if self._fpv_auto is None:
            return
        self._fpv_auto = None
        self.fpv_view.set_auto_running(False)
        if isinstance(self.engine.tool, ChannelPowerScan):
            self.stop_tool(leave=False)

    def on_fpv_next(self):
        a = self._fpv_auto
        if a is not None and a.state != "scan":
            a.next()
            self._fpv_auto_scan()

    def _tick_fpv_auto(self):
        a = self._fpv_auto
        if a is None:
            return
        e = self.engine
        if e.source is None:                        # radio stopped
            self._fpv_auto_stop()
            return
        if a.state == "scan":
            tool = e.tool
            if not isinstance(tool, ChannelPowerScan):
                self._fpv_auto_scan()
                return
            with tool.lock:
                measured = len(tool.levels)
            cand = a.pick(tool.results(), measured, tool.done)
            if cand is not None:
                self.stop_tool(leave=False)
                a.start_try(cand)
                self.start_video(cand[1])
                self.fpv_view.set_auto_running(True)   # start_video must not look like a manual stop
                if self._video_hz is None:          # the decoder couldn't start
                    self._fpv_auto_stop()
                    return
            elif tool.done:
                self._fpv_auto_scan()               # nothing this sweep: go round again
        else:
            if self._video_hz is None:              # video was stopped
                self._fpv_auto_scan()
                return
            try:                                    # (the radio thread installs the decoder a moment later)
                stats = e.video.stats() if e.video is not None else None
            except Exception:
                stats = None
            if a.on_stats(stats) == "scan":
                self._fpv_auto_scan()
        if self._ticks % 10 == 0 and self._fpv_auto is not None:
            self.fpv_view.show_auto(self._fpv_auto.describe(), self._fpv_auto.hits)

    # signal finder: strength tracker
    def start_track(self, hz: float, bw: float, tone: bool):
        self._fpv_auto_stop()
        self._stop_other_modes("tool")
        if self.engine.tool is not None:
            self.stop_tool(leave=False)
        src = self.engine.source
        if isinstance(src, FileSource):
            QtWidgets.QMessageBox.information(self, "Signal finder", "Close the recording to track with the HackRF.")
            self.finder.set_tracking(False)
            return
        t = PowerTrack(hz, bw, tone)
        src = self._ensure_wide(t.center_for(WIDE_RATE))
        if src is None:
            self.finder.set_tracking(False)
            return
        self.engine.tool = t
        self.finder.set_tracking(True)
        self.status(f"Tracking {hz / 1e6:.3f} MHz: point a directional antenna around and watch the meter.", 10000)

    def stop_track(self):
        if isinstance(self.engine.tool, PowerTrack):
            self.stop_tool()

    def stop_tool(self, leave: bool = True):
        tool, self.engine.tool = self.engine.tool, None
        if isinstance(tool, ChannelPowerScan):
            self.fpv_view.set_scanning(False)
            self.fpv_view.show_scan(tool.results(), tool.progress(), True)
        if isinstance(tool, PowerTrack):
            self.finder.set_tracking(False)
            self.audio.clear()
        if hasattr(self, "camfinder") and tool is not None and type(tool).__name__ == "CameraFinder":
            self.camfinder.attach(None)
        if hasattr(self, "hotspots") and tool is not None and type(tool).__name__ == "HotspotFinder":
            self.hotspots.attach(None)
        if leave:
            self._leave_wide()

    def _tick_drone_modes(self):
        e = self.engine
        if e.hook_error:
            msg, e.hook_error = e.hook_error, None
            self.status(msg, 15000)
            if e.drones is None and self.drones_view.running:
                self.stop_drones()
            if e.video is None and self._video_hz is not None:
                self.stop_video()
        if e.video is not None:
            if self.tabs.currentWidget() is self.fpv_view or self.fpv_view._rec is not None:
                try:
                    frame, stats = e.video.take_frame(), e.video.stats()
                except Exception:
                    frame, stats = None, None
                self.fpv_view.update_video(frame, stats)
        if self._fpv_auto is not None:
            self._tick_fpv_auto()
            tool = e.tool
            if isinstance(tool, ChannelPowerScan) and self._ticks % 5 == 0:
                self.fpv_view.show_scan(tool.results(), tool.progress(), False)
                self.fpv_view.show_auto(self._fpv_auto.describe(), self._fpv_auto.hits)
        tool = e.tool
        if self._fpv_auto is not None:
            pass                                    # auto-scan drives the channel scan itself (above)
        elif isinstance(tool, ChannelPowerScan):
            if self._ticks % 5 == 0 or tool.done:
                self.fpv_view.show_scan(tool.results(), tool.progress(), tool.done)
            if tool.done:
                results = tool.results()
                self.stop_tool(leave=False)
                if self._scan_then_watch and results and results[0][3] >= 8:
                    self.start_video(results[0][1])
                else:
                    self._leave_wide()
        elif isinstance(tool, PowerTrack):
            self.finder.show_track(tool.snapshot())
        if e.drones is not None and self._ticks % 10 == 0:
            self.drones_view.refresh(e.drones.status(), e.drones.take_events())

    # ---- scanner ---------------------------------------------------------------
    def start_scan(self, sc: Scanner):
        self._stop_extra()
        src = self.engine.source
        if isinstance(src, FileSource):
            QtWidgets.QMessageBox.information(self, "Scanner", "Close the recording to scan with the HackRF.")
            self.scanner_view.set_running(None)
            return
        if self.engine.adsb is not None:
            self.stop_adsb()
        if self.engine.ais is not None:
            self.stop_ais()
        self._stop_drone_modes()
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

    def _save_radio_picture(self, t: float, kind: str, kw: dict):
        """Keep a finished slow-scan TV or weather fax picture in the recordings folder."""
        from .decoders import sstv, wefax
        name = wefax.file_name(t) if kind == "FAX" else sstv.file_name(kw["name"], t)
        path = os.path.join(self.dir_edit.text(), name)
        px = np.ascontiguousarray(kw["picture"])
        fmt = QtGui.QImage.Format_Grayscale8 if px.ndim == 2 else QtGui.QImage.Format_RGB888
        try:
            os.makedirs(self.dir_edit.text(), exist_ok=True)
            ok = QtGui.QImage(px.data, px.shape[1], px.shape[0], px.strides[0], fmt).save(path)
        except OSError:
            ok = False
        if ok:
            self.decoders.picture.saved = path
            self.decoders.picture.open_btn.setEnabled(True)
        self.status(f"Picture saved: {path}" if ok else f"Couldn't save the picture to {path}", 10000)

    def _set_transmit_practice(self):
        """Only a HackRF One sends; with any other source the Transmit tab just practices."""
        self.transmit.stop()
        self.transmit.practice = self.src_combo.currentData() != "hackrf"

    def on_transmit_needs_device(self):
        if self.transmit.practice:
            return
        self._stop_sweeps(keep=self.transmit)
        self.stop_flowgraph()
        if getattr(self, "tv", None) is not None:
            self.tv.stop()
        self._receive_after_tx = self.start_btn.isChecked()
        self.start_btn.setChecked(False)

    def _on_transmit_state(self, sending: bool):
        self.tx_sign.setText(self.transmit.on_air_text())
        self.tx_sign.setVisible(sending)
        if not sending and getattr(self, "_receive_after_tx", False):
            self._receive_after_tx = False
            if not self._updating:
                QtCore.QTimer.singleShot(300, lambda: self.start_btn.setChecked(True))

    def _stop_transmit(self):
        """Something else needs the HackRF, or the app is closing."""
        self._receive_after_tx = False
        if getattr(self, "transmit", None) is not None:
            self.transmit.stop()

    def _stop_sweeps(self, keep=None):
        """Free the HackRF for `keep`: only one program can use it, so sweeps and sending stop."""
        if keep is None or keep is not getattr(self, "transmit", None):
            self._stop_transmit()
        for page in (self.survey, self.finder, getattr(self, "remote_finder", None)):
            if page is not None and page is not keep and page.is_running():
                page.stop()

    def _hand_radio_to(self, page):
        page.simulate = self.src_combo.currentIndex() == 1
        self._stop_sweeps(keep=page)
        if self.engine.source is not None and not isinstance(self.engine.source, FileSource):
            self.start_btn.setChecked(False)

    def on_survey_needs_device(self):
        self._hand_radio_to(self.survey)

    def on_finder_needs_device(self):
        self._hand_radio_to(self.finder)

    def on_remote_finder_needs_device(self):
        self._hand_radio_to(self.remote_finder)

    def name_remote(self, hz: float):
        """Remote finder: listen there with the sensor receiver, which names the type of remote."""
        band = self.sensors.band
        i = min(range(band.count()), key=lambda k: abs((band.itemData(k) or 0) - hz))
        if abs((band.itemData(i) or 0) - hz) > 200e3:
            i = band.findData(None)
            self.sensors.custom_mhz.setValue(hz / 1e6)
        band.setCurrentIndex(i)
        self._show(self.sensors.rem_table)
        self.start_sensors(float(self.sensors.selected_frequency()))
        self.status("Press the remote again: its type shows up in the Remotes list.", 10000)

    def on_survey_tune(self, hz: float):
        near = find_nearest(self.presets.all_presets(), hz, 150e3)
        if near is None:
            f, mode = guess_listen(hz)
            p = Preset(f, mode, f"{f / 1e6:.4f} MHz")
        else:
            p = near
        self.tabs.setCurrentWidget(self.view)
        self.on_preset(p)
        if self.engine.source is None:
            self.start_btn.setChecked(True)

    # ---- other radios ------------------------------------------------------------------
    def _radio_profile(self):
        """The profile of the selected live radio, or None for the simulator."""
        d = self.src_combo.currentData()
        return None if d == "sim" else radios.BY_DRIVER.get(d)

    def _rates(self) -> list[float]:
        p = self._radio_profile()
        return p.sample_rates(SAMPLE_RATES) if p is not None else list(SAMPLE_RATES)

    def _fit_rate(self, fs: float) -> float:
        """The closest rate the selected radio offers (not above `fs` where possible)."""
        rates = self._rates()
        below = [r for r in rates if r <= fs * 1.001]
        return max(below) if below else min(rates)

    def _radio_check(self, center: float, fs: float, what: str) -> bool:
        """Tell the user (and return False) when the selected radio can't do `what`."""
        if isinstance(self.engine.source, FileSource):
            return True
        p = self._radio_profile()
        why = p.can(center, fs) if p is not None else None
        if why:
            QtWidgets.QMessageBox.information(self, what, f"{what} {why}.\n\nA HackRF One can do it.")
            return False
        return True

    def on_radio_changed(self, _i=None):
        p = self._radio_profile()
        cur = self.rate_combo.currentData()
        self.rate_combo.blockSignals(True)
        self.rate_combo.clear()
        for r in self._rates():
            self.rate_combo.addItem(f"{r / 1e6:g} Msps", r)
        i = self.rate_combo.findData(cur)
        self.rate_combo.setCurrentIndex(i if i >= 0 else self.rate_combo.count() - 1)
        self.rate_combo.blockSignals(False)
        tabs = {"fpv": self.fpv_view, "drones": self.drones_view, "weather": self.weather, "lora": self.lora,
                "sensors": self.sensors, "sonde": self.sonde, "acars": self.acars, "camfinder": self.camfinder,
                "meters": self.meters, "hotspots": self.hotspots}
        for key, w in tabs.items():
            i = self.tabs.indexOf(w)
            if i < 0:                                  # a page inside a combined tab
                why = radios.tab_reason(p, key)
                w.setEnabled(why is None)
                w.setToolTip(why or "")
                continue
            why = radios.tab_reason(p, key)
            self.tabs.setTabEnabled(i, why is None)
            self.tabs.setTabToolTip(i, why or "")
        why = radios.tab_reason(p, "adsb")
        self.aircraft.setToolTip(why or "")
        if p is not None and p.driver != "hackrf":
            self.status(f"{p.name} selected. Greyed-out tabs need more than this radio can do.", 8000)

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
            try:
                base = self._rec_base("iq")
                self.engine.start_iq_recording(base, self.fmt_combo.currentData())
            except OSError as e:
                self._rec_failed(self.rec_iq_btn, e)
                return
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
            try:
                path = self._rec_base("audio") + ".wav"
                self.engine.start_wav_recording(path)
            except OSError as e:
                self._rec_failed(self.rec_wav_btn, e)
                return
            self.rec_wav_btn.setText("■ Stop audio")
            self.status(f"Recording audio to {path}")
        else:
            self.engine.stop_wav_recording()
            self.rec_wav_btn.setText("● Record audio")

    def _rec_failed(self, btn, err: OSError):
        btn.blockSignals(True)
        btn.setChecked(False)
        btn.blockSignals(False)
        QtWidgets.QMessageBox.warning(
            self, "Can't record", f"Couldn't create the recording in\n{self.dir_edit.text()}\n\n{err}\n\n"
            "Pick another folder with the … button under Record.")

    def _stop_recordings(self):
        for b in (self.rec_iq_btn, self.rec_wav_btn):
            if b.isChecked():
                b.setChecked(False)

    # ---- playback ----------------------------------------------------------
    def on_open_file(self, path: str | None = None):
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Open IQ recording", self.dir_edit.text(),
                "IQ recordings (*.sigmf-meta *.sigmf-data *.cs8 *.cf32 *.cfile *.iq *.bin *.raw);;All files (*)")
        if not path:
            return
        self._stop_extra()
        try:
            info = inspect_file(path)
            if info is None:
                info = self._ask_raw_params(path)
                if info is None:
                    return
            size = os.path.getsize(info.data_path)
        except (OSError, ValueError, SourceError) as e:
            QtWidgets.QMessageBox.warning(self, "Open recording", f"Couldn't open that recording:\n{path}\n\n{e}")
            return
        if self.start_btn.isChecked():
            self.start_btn.setChecked(False)
        self.file_info = info
        self.play_group.setVisible(True)
        self.gain_group.setEnabled(False)
        self.src_combo.setEnabled(False)
        self.rate_combo.setEnabled(False)
        bps = {"ci8": 2, "ci16": 4, "cf32": 8}.get(info.dtype, 8)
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
    # ---- gain helpers ---------------------------------------------------------------
    def _gains(self) -> tuple[int, int, bool]:
        return self.lna[1].value() * 8, self.vga[1].value() * 2, self.amp.isChecked()

    def _set_gains(self, lna: int, vga: int, amp: bool):
        self.lna[1].setValue(int(lna) // 8)
        self.vga[1].setValue(int(vga) // 2)
        self.amp.setChecked(bool(amp))

    def _mode_gains(self, lna: int, vga: int, amp: bool):
        """A mode (ADS-B, AIS, Remote ID) sets its own gains; the user's come back when it stops."""
        if self._user_gains is None:
            self._user_gains = self._gains()
        self._set_gains(lna, vga, amp)

    def _restore_user_gains(self):
        if self._user_gains is not None:
            g, self._user_gains = self._user_gains, None
            if isinstance(self.engine.source, SoapySource):
                self._set_gains(*g)

    def _check_drops(self):
        """Show when the HackRF driver drops samples (it used to print a wall of "O"s)."""
        src = self.engine.source
        if not isinstance(src, SoapySource):
            self.drop_lbl.setText("")
            self._drops = (None, 0, 0.0)
            return
        now = time.monotonic()
        last_src, last_n, last_t = self._drops
        if last_src is not src:
            self._drops = (src, src.overflows, now)
            return
        if now - last_t < 1.0:
            return
        n = src.overflows
        per_s = (n - last_n) / (now - last_t)
        self._drops = (src, n, now)
        if per_s >= 1.0:
            self.drop_lbl.setText(f"DROPPING SAMPLES ({per_s:.0f}/s)")
            if now - self._drop_hint_at > 60:
                self._drop_hint_at = now
                self.status(f"The PC isn't keeping up with {src.sample_rate / 1e6:g} Msps, so samples are being "
                            "dropped. Try a lower sample rate (if this mode allows it), close other programs, or "
                            "plug the HackRF straight into a USB port on the PC.", 15000)
        else:
            self.drop_lbl.setText("")

    def _auto_gain_active(self) -> bool:
        """Automatic gain backoff is for continuous signals (listening, FPV video). The burst
        receivers (ADS-B, AIS, Remote ID) keep their gain: a strong nearby plane or ship clips
        for a moment, which doesn't hurt decoding, and lowering the gain would lose the weak ones.
        Scans and the strength tracker keep theirs too, so readings stay comparable."""
        e = self.engine
        if e.adsb is not None or e.ais is not None or e.drones is not None or e.tool is not None:
            return False
        return self.auto_gain.isChecked() and isinstance(e.source, SoapySource)

    def _auto_gain(self):
        """Step the gain down while the input clips (never up)."""
        e = self.engine
        if not e.overload or not self._auto_gain_active():
            self._ovl_since = None
            return
        now = time.monotonic()
        if self._ovl_since is None:
            self._ovl_since = now
            return
        if now - self._ovl_since < 0.4 or now < self._gain_hold_until:
            return
        lna, vga, amp = self._gains()
        if amp:
            self.amp.setChecked(False)
            what = "switched the RF amp off"
        elif lna > 0:
            self.lna[1].setValue(self.lna[1].value() - 1)
            what = f"lowered LNA to {self.lna[1].value() * 8} dB"
        elif vga > 0:
            self.vga[1].setValue(max(0, self.vga[1].value() - 3))
            what = f"lowered VGA to {self.vga[1].value() * 2} dB"
        else:
            self._gain_hold_until = now + 15.0
            self.status("Still overloaded at the lowest gain: a transmitter is very close. Move the antenna "
                        "away from it or use an attenuator.", 15000)
            return
        self._ovl_since = None
        self._gain_hold_until = now + 0.8
        self.status(f"Too much signal: {what}. (Untick \"Lower the gain automatically\" under RF gain to "
                    "stop this.)", 8000)

    def _sync_view(self):
        src = self.engine.source
        if src is not None:
            i = self.rate_combo.findData(src.sample_rate)
            if i >= 0 and i != self.rate_combo.currentIndex():   # e.g. Remote ID switched the rate
                self.rate_combo.blockSignals(True)
                self.rate_combo.setCurrentIndex(i)
                self.rate_combo.blockSignals(False)
            self.view.set_band(src.center_freq, src.sample_rate)
            self.center_lbl.setText(fmt_hz(src.center_freq))
        self.view.set_channel(self.engine.listen_freq, self._bandwidth(), self.mode_combo.currentText())

    # ---- auto tune -------------------------------------------------------------------------
    def _spec_now(self):
        s = getattr(self, "_last_spec", None)
        if s is None:
            self.status("Auto tune needs the spectrum: press Start first.", 5000)
        return s

    def on_snap(self):
        from . import autotune
        s = self._spec_now()
        if s is None:
            return
        bw = float(self.bw_combo.currentData() or 25e3)
        tuned = self.freq_box.value() * 1e6
        f = autotune.snap(s[0], s[1], s[2], tuned, max(25e3, bw), lockouts=self._lockout_ranges())
        if f is None:
            self.status("Auto tune: no signal close to the tuned frequency"
                        + (" (lockouts skipped)." if self._lockout_ranges() else "."), 5000)
            return
        self.freq_box.setValue(f / 1e6)
        self.status(f"Snapped to {f / 1e6:.6f} MHz.", 5000)

    def on_strongest(self):
        from . import autotune
        s = self._spec_now()
        if s is None:
            return
        bw = max(25e3, float(self.bw_combo.currentData() or 25e3))
        tuned = self.freq_box.value() * 1e6
        now = time.time()
        if now - self._strong_t > 8.0:              # a fresh run of presses
            self._strong_seen = []
        self._strong_t = now
        locks = self._lockout_ranges()
        # pressed again: also skip the ones already visited, so it walks down the list
        f = autotune.strongest(s[0], s[1], s[2], avoid=tuned, avoid_hz=bw,
                               lockouts=locks + self._strong_seen)
        if f is None and self._strong_seen:          # visited them all: start over (lockouts still apply)
            self._strong_seen = []
            f = autotune.strongest(s[0], s[1], s[2], avoid=tuned, avoid_hz=bw, lockouts=locks)
        if f is None:
            self.status("Auto tune: nothing stands out above the noise"
                        + (" (lockouts skipped)." if locks else "."), 5000)
            return
        self._strong_seen += [(tuned - bw, tuned + bw), (f - bw, f + bw)]
        self.freq_box.setValue(f / 1e6)
        self.status(f"Jumped to the strongest signal: {f / 1e6:.6f} MHz.", 5000)

    # auto-tune lockouts
    def _lockout_ranges(self) -> list[tuple[float, float]]:
        from . import lockout as _lockout
        return _lockout.ranges(self.lockouts)

    def _lockouts_changed(self):
        n = len(self.lockouts)
        off = sum(1 for x in self.lockouts if not x.enabled)
        self.lockouts_btn.setText(f"Lockouts ({n})…" if not off else f"Lockouts ({n - off}/{n})…")

    def _lockout_here(self):
        """(Hz, width, tag) for a lockout at the tuned frequency."""
        from . import lockout as _lockout
        hz = self.freq_box.value() * 1e6
        width = max(_lockout.MIN_WIDTH_HZ, float(self._bandwidth() or _lockout.DEFAULT_WIDTH_HZ))
        tag = _lockout.suggest_tag(hz, self.presets.all_presets(), getattr(self, "_last_sigid", None),
                                   tolerance=max(15e3, width / 2))
        return hz, width, tag

    def on_lockout(self):
        from . import lockout as _lockout
        hz, width, tag = self._lockout_here()
        tag, ok = QtWidgets.QInputDialog.getText(
            self, "Lock out", f"Skip {hz / 1e6:.4f} MHz (± {width / 2e3:g} kHz) when auto tuning.\nTag:",
            text=tag)
        if not ok:
            return
        _lockout.add(self.lockouts, hz, width, tag.strip())
        try:
            _lockout.save(self._lockout_path, self.lockouts)
        except OSError as e:
            self.status(f"Couldn't save the lockout list: {e}", 8000)
        self._lockouts_changed()
        self.status(f"Locked out {hz / 1e6:.4f} MHz ({tag.strip() or 'no tag'}).", 5000)

    def on_lockouts(self):
        from .lockout_view import LockoutDialog
        d = LockoutDialog(self, self.lockouts, self._lockout_path, current=self._lockout_here,
                          tune=lambda hz: self.freq_box.setValue(hz / 1e6))
        d.changed.connect(self._lockouts_changed)
        d.exec()
        self._lockouts_changed()

    def on_tick(self):
        e = self.engine
        if e.error:
            msg, e.error = e.error, None
            if self._auto_recover(msg):
                return
            self._stop_recordings()
            self.start_btn.setChecked(False)
            if "stopped sending samples" in msg:
                msg += ("\n\nThe HackRF stalled several times in a row. Try: plug it straight into a USB port "
                        "on the computer (not a hub or front-panel port), use a shorter cable, close any other "
                        "program using it (GNU Radio, SDR#, the Digital TV tab), then press Start.")
            QtWidgets.QMessageBox.warning(self, "Radio stopped", msg)
            return
        self._ticks += 1
        self._tick_drone_modes()
        if self._extra_kind is not None and self._ticks % 10 == 0:
            if self._extra_kind == "weather":
                self._tick_weather()
            elif self._extra_kind == "lora":
                self._tick_lora()
            else:
                self._tick_v06()
        if self.remote is not None:
            self._tick_remote()
        if self._ticks % 30 == 0:
            self._tick_alerts()
        if self._ticks % 15 == 0 and (e.adsb is not None or e.ais is not None or e.drones is not None
                                      or self._extra_kind == "lora" or self.tabs.currentWidget() is self.aircraft):
            stats = ""
            if e.adsb is not None and e.adsb.demod is not None:
                d = e.adsb.demod
                stats = f"| {d.messages} ADS-B msgs"
                if not e.adsb.rate_ok:
                    stats = "| not tuned to 1090 MHz"
            if e.ais is not None:
                stats += f" | {e.decoders.ais.total_msgs} AIS msgs"
            if e.drones is not None:
                stats += f" | {self.drone_tracker.total_msgs} Remote ID msgs"
            if self._extra_kind == "lora":
                stats += f" | {len(self.mesh_tracker.nodes)} Meshtastic nodes"
            self.aircraft.refresh(stats)
        events = e.decoders.take_events()
        if events:
            for t, kind, _text, kw in events:
                if kw.get("picture") is not None and kw["done"]:
                    self._save_radio_picture(t, kind, kw)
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
            last4 = [p for p in spectra[-4:] if p.size == spectra[-1].size]   # an FFT size change mid-tick
            self._last_spec = (np.mean(np.asarray(last4), axis=0), e.source.center_freq, e.source.sample_rate)
            try:
                self.scrub.push(np.array(spectra), e.source.center_freq, e.source.sample_rate)
            except Exception:  # noqa: BLE001 - rows of different FFT sizes in one tick
                pass
            if self.remote is not None:
                self.remote.push_spectrum(spectra[-1], e.source.center_freq, e.source.sample_rate)
            if self.aircraft.heat_on and self._ticks % 15 == 0:
                self.aircraft.heat_feed(spectra[-1], e.source.center_freq, e.source.sample_rate)
        self.meter.setValue(int(max(-120, min(0, e.signal_level_db))))
        fp = getattr(self, "front_panel", None)
        if fp is not None and self.front_dock.isVisible():
            fp.show_signal(e.signal_level_db)
            fp.show_audio(self.audio.last_rms if not self.mute.isChecked() else 0.0)
            if e.source is not None:
                fp.dial.set_freq(self.freq_box.value() * 1e6, e.source.sample_rate)
            if self._ticks % 10 == 0:
                self._sync_front_keys()
        self._auto_gain()
        self._check_drops()
        if e.overload:
            if self._auto_gain_active():
                self.ovl_lbl.setText("OVERLOAD: lowering gain…")
            elif e.adsb is not None or e.ais is not None or e.drones is not None:
                self.ovl_lbl.setText("Strong bursts clip (fine for decoding)")
            else:
                self.ovl_lbl.setText("OVERLOAD: lower gain")
        else:
            self.ovl_lbl.setText("")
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
        fwv = getattr(self, "firmware", None)
        if fwv is not None and not fwv.shutdown():
            QtWidgets.QMessageBox.warning(self, "Firmware update running",
                                          "A firmware update is being written. Wait until it says it's done, "
                                          "then close the app.")
            ev.ignore()
            return
        self._stop_transmit()
        self.stop_flowgraph()
        if getattr(self, "tv", None) is not None:
            self.tv.stop()
        self._stop_extra()
        self.stop_remote()
        self.aircraft.gps.stop()
        if self.tray is not None:
            self.tray.hide()
        self._stop_sweeps()
        self.fpv_view.close_recording()
        if self.engine.video is not None:
            try:
                self.engine.video.close()
            except Exception:
                pass
        self._save_settings()
        self._stop_recordings()
        self.engine.shutdown()
        self.audio.close()
        super().closeEvent(ev)


def main():
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        try:                       # run from source: our own taskbar icon and grouping, not Python's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"HackRFStudio.{edition.SETTINGS_APP}")
        except Exception:  # noqa: BLE001
            pass
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
        QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(edition.APP_NAME)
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
