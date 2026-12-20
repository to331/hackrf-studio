"""Aircraft tab: live Leaflet map (Qt WebEngine) plus a sortable aircraft table."""
from __future__ import annotations

import json
import os

from PySide6 import QtCore, QtWidgets

from .adsb import AdsbTracker

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")

try:
    from PySide6.QtWebEngineCore import (QWebEngineSettings,
                                         QWebEngineUrlRequestInterceptor)
    from PySide6.QtWebEngineWidgets import QWebEngineView
    HAVE_WEBENGINE = True
except Exception:  # pragma: no cover - depends on install
    HAVE_WEBENGINE = False


if HAVE_WEBENGINE:
    class _TileHeaders(QWebEngineUrlRequestInterceptor):
        """Identify the app to tile servers, as their usage policies ask."""

        def interceptRequest(self, info):
            info.setHttpHeader(b"User-Agent", b"HackRFStudio/0.1 (desktop SDR app; Qt WebEngine)")


COLUMNS = ["Callsign", "ICAO", "Altitude (ft)", "Speed (kt)", "Track (°)", "V/S (ft/min)",
           "Distance (NM)", "Latitude", "Longitude", "Msgs", "Seen (s ago)"]
KEYS = ["callsign", "icao", "altitude", "speed", "track", "vrate", "dist", "lat", "lon", "msgs", "age"]


class _NumItem(QtWidgets.QTableWidgetItem):
    def __lt__(self, other):
        a, b = self.data(QtCore.Qt.UserRole), other.data(QtCore.Qt.UserRole)
        if a is None:
            return False
        if b is None:
            return True
        return a < b


class AircraftView(QtWidgets.QWidget):
    startRequested = QtCore.Signal()
    stopRequested = QtCore.Signal()

    def __init__(self, tracker: AdsbTracker, settings: QtCore.QSettings, parent=None):
        super().__init__(parent)
        self.tracker = tracker
        self.settings = settings
        self._map_ready = False

        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)

        # ---- top bar -------------------------------------------------------
        bar = QtWidgets.QHBoxLayout()
        self.run_btn = QtWidgets.QPushButton("✈ Start ADS-B receiver")
        self.run_btn.setCheckable(True)
        self.run_btn.setToolTip("Tunes the HackRF to 1090 MHz at 4 Msps and decodes aircraft broadcasts.")
        self.run_btn.toggled.connect(lambda on: (self.startRequested if on else self.stopRequested).emit())
        bar.addWidget(self.run_btn)
        bar.addSpacing(16)
        bar.addWidget(QtWidgets.QLabel("Receiver location  lat"))
        self.lat_edit = QtWidgets.QLineEdit(str(settings.value("home_lat", "")))
        self.lat_edit.setPlaceholderText("e.g. 41.88")
        self.lat_edit.setMaximumWidth(90)
        bar.addWidget(self.lat_edit)
        bar.addWidget(QtWidgets.QLabel("lon"))
        self.lon_edit = QtWidgets.QLineEdit(str(settings.value("home_lon", "")))
        self.lon_edit.setPlaceholderText("e.g. -87.63")
        self.lon_edit.setMaximumWidth(90)
        bar.addWidget(self.lon_edit)
        set_btn = QtWidgets.QPushButton("Set")
        set_btn.setToolTip("Optional. Lets the map show range rings and distances, and\n"
                           "places aircraft faster (single-message position decoding).")
        set_btn.clicked.connect(self.apply_home)
        bar.addWidget(set_btn)
        clear = QtWidgets.QPushButton("Clear list")
        clear.clicked.connect(self.tracker.clear)
        bar.addWidget(clear)
        bar.addStretch(1)
        self.stats = QtWidgets.QLabel("")
        bar.addWidget(self.stats)
        v.addLayout(bar)

        # ---- map + table ---------------------------------------------------
        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        if HAVE_WEBENGINE:
            self.web = QWebEngineView()
            profile = self.web.page().profile()
            self._interceptor = _TileHeaders(self)
            profile.setUrlRequestInterceptor(self._interceptor)
            s = self.web.settings()
            s.setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, True)
            s.setAttribute(QWebEngineSettings.LocalContentCanAccessFileUrls, True)
            self.web.loadFinished.connect(self._on_loaded)
            self.web.load(QtCore.QUrl.fromLocalFile(os.path.join(WEB_DIR, "map.html")))
            split.addWidget(self.web)
        else:
            lbl = QtWidgets.QLabel("The map needs Qt WebEngine (included with the PySide6 pip package).\n"
                                   "The aircraft table below still works.")
            lbl.setAlignment(QtCore.Qt.AlignCenter)
            split.addWidget(lbl)
            self.web = None

        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellClicked.connect(self._row_clicked)
        self.table.sortByColumn(6, QtCore.Qt.AscendingOrder)
        split.addWidget(self.table)
        split.setSizes([600, 250])
        v.addWidget(split)

        self.apply_home(quiet=True)

    # ------------------------------------------------------------------
    def home(self):
        try:
            lat, lon = float(self.lat_edit.text()), float(self.lon_edit.text())
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
        except ValueError:
            pass
        return None

    def apply_home(self, quiet: bool = False):
        h = self.home()
        self.tracker.home = h
        self.settings.setValue("home_lat", self.lat_edit.text())
        self.settings.setValue("home_lon", self.lon_edit.text())
        if self._map_ready:
            self._js(f"setHome({h[0]}, {h[1]})" if h else "setHome(null, null)")
        elif not quiet and not h:
            QtWidgets.QMessageBox.information(self, "Location", "Enter latitude and longitude in decimal degrees.")

    def _on_loaded(self, ok: bool):
        self._map_ready = ok
        if ok and self.tracker.home:
            self._js(f"setHome({self.tracker.home[0]}, {self.tracker.home[1]})")

    def _js(self, code: str):
        if self.web is not None and self._map_ready:
            self.web.page().runJavaScript(code)

    def _row_clicked(self, row, _col):
        item = self.table.item(row, 1)
        if item:
            self._js(f"focusAircraft({json.dumps(item.text())})")

    def set_running(self, on: bool):
        self.run_btn.blockSignals(True)
        self.run_btn.setChecked(on)
        self.run_btn.setText("■ Stop ADS-B receiver" if on else "✈ Start ADS-B receiver")
        self.run_btn.blockSignals(False)

    def refresh(self, receiver_stats: str = ""):
        snap = self.tracker.snapshot()
        self._js(f"updateAircraft({json.dumps(snap)})")
        with_pos = sum(1 for a in snap if a["lat"] is not None)
        self.stats.setText(f"{len(snap)} aircraft, {with_pos} on map  {receiver_stats}")

        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(snap))
        for r, a in enumerate(snap):
            for c, k in enumerate(KEYS):
                val = a[k]
                if val is None:
                    text = ""
                elif k in ("lat", "lon"):
                    text = f"{val:.4f}"
                else:
                    text = str(val)
                it = self.table.item(r, c)
                if it is None:
                    it = _NumItem() if c >= 2 else QtWidgets.QTableWidgetItem()
                    self.table.setItem(r, c, it)
                it.setText(text)
                it.setData(QtCore.Qt.UserRole, val)
        self.table.setSortingEnabled(True)
