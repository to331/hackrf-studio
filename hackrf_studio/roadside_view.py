"""Traffic & roadside tab: every roadside signal in one list with a Tune button each, smart traffic
lights (5.9 GHz C-V2X) with live colors and countdowns, and Zigbee-type road sensors.  Receive only.

The app owns the radio.  tuneRequested(Preset) goes through the same path as the frequency list;
v2xStart(dict) / zigbeeStart() start the receivers.  The app hands their events to the trackers and
calls refresh_v2x() / refresh_zigbee() a few times a second.
"""
from __future__ import annotations

import datetime as _dt
import html
import time

from PySide6 import QtCore, QtGui, QtWidgets

from . import roadside as R
from .catalog import Preset
from .decoders.zigbee import ZigbeeTracker

# (label, centre Hz, channel width in resource blocks)
V2X_CHANNELS = [("5905-5925 MHz (20 MHz wide, the usual one)", 5915e6, 100), ("5915-5925 MHz (10 MHz wide)", 5920e6, 50),
                ("5905-5915 MHz (10 MHz wide)", 5910e6, 50), ("5895-5905 MHz (10 MHz wide)", 5900e6, 50)]
COLORS = {"red": "#e53935", "yellow": "#fdd835", "green": "#43a047", "off": "#424242", "unknown": "#757575"}
DIM = "color: #9e9e9e"


def _label(text: str, dim: bool = False) -> QtWidgets.QLabel:
    w = QtWidgets.QLabel(text)
    w.setWordWrap(True)
    if dim:
        w.setStyleSheet(DIM)
    return w


def _table(cols) -> QtWidgets.QTableWidget:
    t = QtWidgets.QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    t.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    t.setWordWrap(False)
    return t


def _fill(t: QtWidgets.QTableWidget, rows: list[list]) -> None:
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            it = t.item(r, c)
            if it is None:
                t.setItem(r, c, QtWidgets.QTableWidgetItem(str(val)))
            elif it.text() != str(val):
                it.setText(str(val))


def _ago(t: float, now: float) -> str:
    s = max(0, int(now - t))
    return f"{s} s ago" if s < 60 else f"{s // 60} min ago"


def signal_preset(s) -> Preset:
    """The frequency-list entry behind a Tune button."""
    name, mhz, mode, note, _new = s
    p = Preset(mhz * 1e6, mode, name, note)
    if "(scan)" in name:
        p.to, p.step = 1.70e6, 10e3
    return p


class RoadsideView(QtWidgets.QWidget):
    tuneRequested = QtCore.Signal(object)          # Preset
    v2xStart = QtCore.Signal(dict)                 # {"center", "nrb"}
    v2xStop = QtCore.Signal()
    zigbeeStart = QtCore.Signal()
    zigbeeStop = QtCore.Signal()
    showOnMap = QtCore.Signal(float, float)

    def __init__(self, traffic: R.TrafficTracker, zigbee: ZigbeeTracker, settings: QtCore.QSettings, parent=None):
        super().__init__(parent)
        self.traffic, self.zigbee, self.settings = traffic, zigbee, settings
        self._key = None                           # intersection shown
        self._snap: dict = {"crossings": [], "counts": {}, "log": []}
        self._log_n = -1
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)
        self.tabs = QtWidgets.QTabWidget()
        v.addWidget(self.tabs)
        self.tabs.addTab(self._build_list(), "📋 Signals")
        self.lights_tab = self._build_lights()
        self.tabs.addTab(self.lights_tab, "🚦 Traffic lights")
        self.zigbee_tab = self._build_zigbee()
        self.tabs.addTab(self.zigbee_tab, "📡 Road sensors && Zigbee")
        self.set_running("v2x", False)
        self.set_running("zigbee", False)

    # ---- the list -----------------------------------------------------------------------
    def _build_list(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.addWidget(_label("<b>Roadside signals this app can receive.</b> Press Tune and the radio goes there and the "
                           "right decoder starts. Receive only: nothing here can change a traffic light."))
        self.list = _table(["", "Signal", "Frequency", "What you get"])
        self.list.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.list.setRowCount(len(R.SIGNALS))
        self.tune_buttons = []
        for r, s in enumerate(R.SIGNALS):
            b = QtWidgets.QPushButton("▶ Tune")
            b.clicked.connect(lambda _on=False, s=s: self.tuneRequested.emit(signal_preset(s)))
            self.list.setCellWidget(r, 0, b)
            self.tune_buttons.append(b)
            for c, val in enumerate((s[0], f"{s[1]:g} MHz", s[3]), 1):
                self.list.setItem(r, c, QtWidgets.QTableWidgetItem(val))
        self.list.resizeRowsToContents()
        v.addWidget(self.list, 1)
        v.addWidget(_label("<b>What can't be read:</b><ul style='margin:0'>" +
                           "".join(f"<li>{a}: {b}.</li>" for a, b in R.CANT) + "</ul>", dim=True))
        return w

    # ---- traffic lights --------------------------------------------------------------------
    def _build_lights(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.addWidget(_label("<b>Smart traffic lights</b> with a 5.9 GHz roadside unit broadcast their colors and timing to "
                           "cars. Only some cities have them, and the range is a few hundred yards, so be within sight of "
                           "the light. Antenna: about <b>1.3 cm</b> (half an inch) for a quarter wave."))
        row = QtWidgets.QHBoxLayout()
        self.v2x_btn = QtWidgets.QPushButton()
        self.v2x_btn.setCheckable(True)
        self.v2x_btn.toggled.connect(lambda on: self.v2xStart.emit(self.v2x_request()) if on else self.v2xStop.emit())
        self.chan = QtWidgets.QComboBox()
        for label, f, n in V2X_CHANNELS:
            self.chan.addItem(label, (f, n))
        i = int(self.settings.value("roadside_v2x_channel", 0) or 0)
        self.chan.setCurrentIndex(i if 0 <= i < len(V2X_CHANNELS) else 0)
        self.chan.currentIndexChanged.connect(self._chan_changed)
        row.addWidget(self.v2x_btn)
        row.addWidget(self.chan)
        self.v2x_stat = QtWidgets.QLabel("")
        row.addWidget(self.v2x_stat, 1)
        v.addLayout(row)
        split = QtWidgets.QSplitter()
        self.cross_list = QtWidgets.QListWidget()
        self.cross_list.currentRowChanged.connect(self._pick)
        split.addWidget(self.cross_list)
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        self.cross_lbl = _label("No traffic light heard yet.")
        top.addWidget(self.cross_lbl, 1)
        self.map_btn = QtWidgets.QPushButton("Show on map")
        self.map_btn.clicked.connect(self._to_map)
        self.map_btn.setEnabled(False)
        top.addWidget(self.map_btn)
        rv.addLayout(top)
        self.light_table = _table(["Light", "Direction", "Time left"])
        f = self.light_table.font()
        f.setPointSize(f.pointSize() + 3)
        self.light_table.setFont(f)
        rv.addWidget(self.light_table, 3)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        rv.addWidget(self.log, 1)
        split.addWidget(right)
        split.setStretchFactor(1, 3)
        v.addWidget(split, 1)
        v.addWidget(_label("Each message is digitally signed by the light; this app shows it without checking the "
                           "signature. Don't drive by this display.", dim=True))
        return w

    def v2x_request(self) -> dict:
        f, n = self.chan.currentData()
        return {"center": f, "nrb": n}

    def _chan_changed(self, i: int):
        self.settings.setValue("roadside_v2x_channel", i)
        if self.v2x_btn.isChecked():
            self.v2xStart.emit(self.v2x_request())

    def _pick(self, r: int):
        c = self._snap["crossings"]
        if 0 <= r < len(c):
            self._key = c[r]["key"]
            self._show_crossing()

    def _to_map(self):
        c = next((c for c in self._snap["crossings"] if c["key"] == self._key), None)
        if c is not None and c["lat"] is not None:
            self.showOnMap.emit(c["lat"], c["lon"])

    def refresh_v2x(self, stats: dict | None = None, now: float | None = None):
        snap = self._snap = self.traffic.snapshot(now)
        cs = snap["crossings"]
        if self._key not in [c["key"] for c in cs]:
            self._key = cs[0]["key"] if cs else None
        self.cross_list.blockSignals(True)
        names = [("● " if c["live"] else "○ ") + c["name"] for c in cs]
        if [self.cross_list.item(i).text() for i in range(self.cross_list.count())] != names:
            self.cross_list.clear()
            self.cross_list.addItems(names)
        if self._key is not None:
            self.cross_list.setCurrentRow([c["key"] for c in cs].index(self._key))
        self.cross_list.blockSignals(False)
        self._show_crossing()
        if self.traffic.version != self._log_n:
            self._log_n = self.traffic.version
            text = "\n".join(f"{_dt.datetime.fromtimestamp(t):%H:%M:%S}  {s}" for t, s in reversed(snap["log"][-200:]))
            if text != self.log.toPlainText():
                self.log.setPlainText(text)
        n = snap["counts"]
        parts = []
        if stats:
            parts.append(f"{stats.get('bursts', 0)} transmissions, {stats.get('blocks', 0)} read")
        parts.append(f"light messages {n.get('SPAT', 0)}, maps {n.get('MAP', 0)}, requests {n.get('SRM', 0)}, "
                     f"car messages {n.get('BSM', 0)}")
        if stats and stats.get("dropped_blocks"):
            parts.append(f"{stats['dropped_blocks']} blocks dropped (slow PC)")
        self.v2x_stat.setText("  ·  ".join(parts))

    def _show_crossing(self):
        c = next((c for c in self._snap["crossings"] if c["key"] == self._key), None)
        self.map_btn.setEnabled(c is not None and c["lat"] is not None)
        if c is None:
            self.cross_lbl.setText("No traffic light heard yet.")
            self.light_table.setRowCount(0)
            return
        bits = [f"<b>{html.escape(c['name'])}</b>"]
        if not c["live"]:
            bits.append("not heard right now")
        bits += [f"<span style='color:#ffb74d'>{s}</span>" for s in c["status"]]
        bits += [f"{r['who']}: {r['answer']}" for r in c["requests"]]
        self.cross_lbl.setText("  ·  ".join(bits))
        lights = c["lights"] if c["live"] else []
        _fill(self.light_table, [[x["words"], x["name"], R.time_left(x)] for x in lights])
        for r, x in enumerate(lights):
            it = self.light_table.item(r, 0)
            it.setBackground(QtGui.QColor(COLORS[x["color"]]))
            it.setForeground(QtGui.QColor("#000000" if x["color"] == "yellow" else "#ffffff"))

    # ---- zigbee ------------------------------------------------------------------------------
    def _build_zigbee(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.addWidget(_label("<b>Road sensors and Zigbee</b>: some intersections have wireless car detectors in the pavement, "
                           "and street-light controllers and smart-home gadgets use the same 2.4 GHz radio (IEEE 802.15.4). "
                           "This lists the devices heard on channels 11-26. Their contents are not decoded; most are "
                           "encrypted. Antenna: about <b>3 cm</b>."))
        row = QtWidgets.QHBoxLayout()
        self.zb_btn = QtWidgets.QPushButton()
        self.zb_btn.setCheckable(True)
        self.zb_btn.toggled.connect(lambda on: (self.zigbeeStart if on else self.zigbeeStop).emit())
        row.addWidget(self.zb_btn)
        clear = QtWidgets.QPushButton("Clear")
        clear.clicked.connect(lambda: (self.zigbee.clear(), self.refresh_zigbee()))
        row.addWidget(clear)
        self.zb_stat = QtWidgets.QLabel("")
        row.addWidget(self.zb_stat, 1)
        v.addLayout(row)
        self.zb_table = _table(["Channel", "Network", "Device", "Messages", "Encrypted", "Signal (dBFS)", "Last heard",
                                "Message types"])
        v.addWidget(self.zb_table, 1)
        return w

    def refresh_zigbee(self, stats: dict | None = None):
        now = time.time()
        rows = [[f"{d['channel']} ({d['freq'] / 1e6:g} MHz)", "" if d["pan"] is None else f"0x{d['pan']:04x}", d["src"],
                 d["count"], "yes" if d["encrypted"] else "no", f"{d['rssi_db']:.0f}", _ago(d["last"], now),
                 ", ".join(d["kinds"])] for d in self.zigbee.snapshot(now)]
        _fill(self.zb_table, rows)
        s = f"{len(rows)} device{'s' if len(rows) != 1 else ''}, {self.zigbee.total} messages"
        if stats:
            ch = stats["channels"]
            s = f"Listening on channels {ch[0]}-{ch[-1]}  ·  " + s
        self.zb_stat.setText(s)

    def show_lights(self, freq: float):
        """Open the traffic light page on the channel at `freq`."""
        self.tabs.setCurrentWidget(self.lights_tab)
        i = next((i for i, (_l, f, _n) in enumerate(V2X_CHANNELS) if abs(f - freq) < 1e5), None)
        if i is not None and self.chan.currentData()[0] != freq:
            self.chan.blockSignals(True)
            self.chan.setCurrentIndex(i)
            self.chan.blockSignals(False)

    def set_limits(self, v2x_reason: str | None, zigbee_reason: str | None):
        """Switch off what the picked radio can't do."""
        for b, why in ((self.v2x_btn, v2x_reason), (self.zb_btn, zigbee_reason)):
            b.setEnabled(why is None)
            b.setToolTip(why or "")

    # ---- both ----------------------------------------------------------------------------------
    def set_running(self, which: str, on: bool):
        b, name = (self.v2x_btn, "traffic light receiver") if which == "v2x" else (self.zb_btn, "road sensor receiver")
        b.blockSignals(True)
        b.setChecked(on)
        b.setText(("■ Stop " if on else "▶ Start ") + name)
        b.blockSignals(False)
