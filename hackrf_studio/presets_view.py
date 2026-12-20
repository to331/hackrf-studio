"""Frequency presets: a searchable tree of built-in channels plus the user's own list."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

from PySide6 import QtCore, QtWidgets

BUILTIN = os.path.join(os.path.dirname(__file__), "presets.json")
MY_GROUP = "My frequencies"


@dataclass
class Preset:
    freq: float          # Hz
    mode: str            # WFM NFM AM USB LSB, ADSB (aircraft map) or VIEW (spectrum only)
    name: str
    note: str = ""
    bw: float | None = None
    rate: float | None = None
    user: bool = False


def user_file() -> str:
    d = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.AppDataLocation)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "my_frequencies.json")


def load_builtin() -> list[tuple[str, str, list[Preset]]]:
    with open(BUILTIN, "r", encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for c in data["categories"]:
        items = []
        for it in c["items"]:
            extra = it[4] if len(it) > 4 else {}
            items.append(Preset(it[0] * 1e6, it[1], it[2], it[3], extra.get("bw"), extra.get("rate")))
        out.append((c["name"], c.get("note", ""), items))
    return out


def load_user() -> list[Preset]:
    try:
        with open(user_file(), "r", encoding="utf-8") as f:
            return [Preset(**{**d, "user": True}) for d in json.load(f)]
    except (OSError, ValueError, TypeError):
        return []


def save_user(items: list[Preset]) -> None:
    with open(user_file(), "w", encoding="utf-8") as f:
        json.dump([{k: v for k, v in p.__dict__.items() if k != "user"} for p in items], f, indent=1)


class PresetsView(QtWidgets.QWidget):
    presetActivated = QtCore.Signal(object)   # Preset
    addRequested = QtCore.Signal()            # MainWindow fills in current freq/mode

    def __init__(self, parent=None):
        super().__init__(parent)
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("Search (name, MHz, mode)…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        v.addWidget(self.search)

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(["Name", "MHz", "Mode"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.itemActivated.connect(self._activated)
        self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(False)
        v.addWidget(self.tree)

        hint = QtWidgets.QLabel("Double-click to tune.")
        hint.setStyleSheet("color: gray")
        v.addWidget(hint)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton("＋ Save current")
        add.setToolTip("Save the frequency you're listening to under 'My frequencies'")
        add.clicked.connect(self.addRequested.emit)
        rm = QtWidgets.QPushButton("Remove")
        rm.setToolTip("Remove the selected entry from 'My frequencies'")
        rm.clicked.connect(self._remove)
        row.addWidget(add)
        row.addWidget(rm)
        v.addLayout(row)

        self.user = load_user()
        self._populate()

    # ------------------------------------------------------------------
    def _populate(self):
        self.tree.clear()
        groups = [(MY_GROUP, "Your saved channels", self.user)] + load_builtin()
        bold = self.tree.font()
        bold.setBold(True)
        for name, note, items in groups:
            top = QtWidgets.QTreeWidgetItem([f"{name} ({len(items)})", "", ""])
            top.setFont(0, bold)
            top.setToolTip(0, note)
            top.setFlags(top.flags() & ~QtCore.Qt.ItemIsSelectable)
            for p in items:
                mode = {"ADSB": "Map", "VIEW": "View"}.get(p.mode, p.mode)
                it = QtWidgets.QTreeWidgetItem([p.name, f"{p.freq / 1e6:.4f}".rstrip("0").rstrip("."), mode])
                it.setData(0, QtCore.Qt.UserRole, p)
                tip = p.note or ""
                if p.mode == "VIEW":
                    tip = (tip + "\n" if tip else "") + "Spectrum/waterfall only (no audio)."
                it.setToolTip(0, tip)
                it.setTextAlignment(1, QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                top.addChild(it)
            self.tree.addTopLevelItem(top)
            if name == MY_GROUP and items:
                top.setExpanded(True)
        self._filter(self.search.text())

    def _filter(self, text: str):
        t = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            any_vis = False
            for j in range(top.childCount()):
                c = top.child(j)
                hay = " ".join([c.text(0), c.text(1), c.text(2), top.text(0)]).lower()
                vis = not t or t in hay
                c.setHidden(not vis)
                any_vis |= vis
            top.setHidden(not any_vis and bool(t))
            if t:
                top.setExpanded(any_vis)

    def _activated(self, item, _col):
        p = item.data(0, QtCore.Qt.UserRole)
        if isinstance(p, Preset):
            self.presetActivated.emit(p)

    def add_user(self, p: Preset):
        p.user = True
        self.user.append(p)
        save_user(self.user)
        self._populate()

    def _remove(self):
        item = self.tree.currentItem()
        p = item.data(0, QtCore.Qt.UserRole) if item else None
        if not isinstance(p, Preset) or not p.user:
            QtWidgets.QMessageBox.information(self, "Remove", "Select one of your own saved frequencies.")
            return
        self.user = [u for u in self.user if u is not p]
        save_user(self.user)
        self._populate()
