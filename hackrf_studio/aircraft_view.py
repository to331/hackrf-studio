"""Map tab: live Leaflet map (Qt WebEngine) of aircraft (ADS-B), ships (AIS), APRS
stations and drones (Remote ID), with a sortable table for each."""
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
SHIP_COLUMNS = ["Name", "MMSI", "Type", "Flag", "Speed (kn)", "Course (°)", "Status", "Destination",
                "Length (m)", "Latitude", "Longitude", "Msgs", "Seen (s ago)"]
SHIP_KEYS = ["name", "mmsi", "type", "flag", "speed", "course", "status", "destination", "length",
             "lat", "lon", "msgs", "age"]
APRS_COLUMNS = ["Callsign", "Type", "Comment", "Speed (mph)", "Course (°)", "Via", "Latitude", "Longitude",
                "Packets", "Seen (s ago)"]
APRS_KEYS = ["call", "kind", "text", "speed", "course", "via", "lat", "lon", "packets", "age"]
DRONE_COLUMNS = ["Drone ID", "Type", "Status", "Height (m)", "Speed (m/s)", "Heading (°)", "Pilot distance (m)",
                 "Operator ID", "Heard via", "Signal (dBFS)", "Latitude", "Longitude", "Msgs", "Seen (s ago)"]
DRONE_KEYS = ["id", "ua_type", "status", "height", "speed", "track", "pilot_dist", "operator_id", "via", "rssi",
              "lat", "lon", "msgs", "age"]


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
    aisStartRequested = QtCore.Signal()
    aisStopRequested = QtCore.Signal()

    droneStartRequested = QtCore.Signal()
    droneStopRequested = QtCore.Signal()

    def __init__(self, tracker: AdsbTracker, settings: QtCore.QSettings, ships=None, aprs=None, drones=None,
                 parent=None):
        super().__init__(parent)
        self.tracker = tracker
        self.ships = ships          # AisTracker
        self.aprs = aprs            # AprsTracker
        self.drones = drones        # remoteid.DroneTracker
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
        self.ais_btn = QtWidgets.QPushButton("⚓ Start AIS receiver")
        self.ais_btn.setCheckable(True)
        self.ais_btn.setToolTip("Tunes the HackRF to the marine AIS channels (161.975 and 162.025 MHz)\n"
                                "and puts ships, base stations and buoys on the map.")
        self.ais_btn.toggled.connect(lambda on: (self.aisStartRequested if on else self.aisStopRequested).emit())
        bar.addWidget(self.ais_btn)
        self.rid_btn = QtWidgets.QPushButton("🛸 Start Remote ID receiver")
        self.rid_btn.setCheckable(True)
        self.rid_btn.setToolTip("Listens for drone Remote ID broadcasts (Bluetooth and Wi-Fi) and puts\n"
                                "drones and their pilots on the map. More options on the Drones tab.")
        self.rid_btn.toggled.connect(lambda on: (self.droneStartRequested if on else self.droneStopRequested).emit())
        bar.addWidget(self.rid_btn)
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
        clear = QtWidgets.QPushButton("Clear lists")
        clear.clicked.connect(self._clear_all)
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

        self.table = self._make_table(COLUMNS)
        self.table.cellClicked.connect(self._row_clicked)
        self.table.sortByColumn(6, QtCore.Qt.AscendingOrder)
        self.ship_table = self._make_table(SHIP_COLUMNS)
        self.ship_table.cellClicked.connect(
            lambda r, _c: self._focus(self.ship_table, r, 1, "focusShip"))
        self.aprs_table = self._make_table(APRS_COLUMNS)
        self.aprs_table.cellClicked.connect(
            lambda r, _c: self._focus(self.aprs_table, r, 0, "focusAprs"))
        self.drone_table = self._make_table(DRONE_COLUMNS)
        self.drone_table.cellClicked.connect(
            lambda r, _c: self._focus(self.drone_table, r, 0, "focusDrone"))
        self.lists = QtWidgets.QTabWidget()
        self.lists.addTab(self.table, "Aircraft")
        self.lists.addTab(self.ship_table, "Ships (AIS)")
        self.lists.addTab(self.aprs_table, "APRS stations")
        self.lists.addTab(self.drone_table, "Drones (Remote ID)")
        split.addWidget(self.lists)
        split.setSizes([600, 250])
        v.addWidget(split)

        self.apply_home(quiet=True)

    # ------------------------------------------------------------------
    @staticmethod
    def _make_table(columns):
        t = QtWidgets.QTableWidget(0, len(columns))
        t.setHorizontalHeaderLabels(columns)
        t.setSortingEnabled(True)
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        t.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    def _clear_all(self):
        self.tracker.clear()
        if self.ships:
            self.ships.clear()
        if self.aprs:
            self.aprs.clear()
        if self.drones:
            self.drones.clear()

    def focus_drone(self, drone_id: str):
        self.lists.setCurrentWidget(self.drone_table)
        self._js(f"focusDrone({json.dumps(drone_id)})")

    def _focus(self, table, row, col, fn):
        item = table.item(row, col)
        if item:
            self._js(f"{fn}({json.dumps(item.text())})")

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

    def set_ais_running(self, on: bool):
        self.ais_btn.blockSignals(True)
        self.ais_btn.setChecked(on)
        self.ais_btn.setText("■ Stop AIS receiver" if on else "⚓ Start AIS receiver")
        self.ais_btn.blockSignals(False)

    def set_rid_running(self, on: bool):
        self.rid_btn.blockSignals(True)
        self.rid_btn.setChecked(on)
        self.rid_btn.setText("■ Stop Remote ID receiver" if on else "🛸 Start Remote ID receiver")
        self.rid_btn.blockSignals(False)

    def refresh(self, receiver_stats: str = ""):
        snap = self.tracker.snapshot()
        self._js(f"updateAircraft({json.dumps(snap)})")
        parts = []
        if snap:
            with_pos = sum(1 for a in snap if a["lat"] is not None)
            parts.append(f"{len(snap)} aircraft, {with_pos} on map")
        self._fill(self.table, KEYS, snap, numeric_from=2)
        if self.ships is not None:
            ships = self.ships.snapshot()
            self._js(f"updateShips({json.dumps(ships)})")
            self._fill(self.ship_table, SHIP_KEYS, ships, numeric_from=4, text_cols={6, 7})
            if ships:
                parts.append(f"{len(ships)} ships/stations")
        if self.aprs is not None:
            st = self.aprs.snapshot()
            self._js(f"updateAprs({json.dumps(st)})")
            self._fill(self.aprs_table, APRS_KEYS, st, numeric_from=3, text_cols={5})
            if st:
                parts.append(f"{len(st)} APRS stations")
        if self.drones is not None:
            dr = self.drones.snapshot()
            self._js(f"updateDrones({json.dumps(dr)})")
            self._fill(self.drone_table, DRONE_KEYS, dr, numeric_from=3, text_cols={7, 8})
            if dr:
                parts.append(f"{len(dr)} drone{'' if len(dr) == 1 else 's'}")
        self.stats.setText(", ".join(parts) + (f"  {receiver_stats}" if receiver_stats else ""))

    @staticmethod
    def _fill(table, keys, rows, numeric_from: int, text_cols=frozenset()):
        table.setSortingEnabled(False)
        table.setRowCount(len(rows))
        for r, a in enumerate(rows):
            for c, k in enumerate(keys):
                val = a.get(k)
                if val is None or val == "":
                    text = ""
                elif k in ("lat", "lon"):
                    text = f"{val:.4f}"
                elif isinstance(val, float):
                    text = f"{val:.1f}"
                else:
                    text = str(val)
                it = table.item(r, c)
                if it is None:
                    it = _NumItem() if c >= numeric_from and c not in text_cols else QtWidgets.QTableWidgetItem()
                    table.setItem(r, c, it)
                it.setText(text)
                it.setData(QtCore.Qt.UserRole, val if val != "" else None)
        table.setSortingEnabled(True)
