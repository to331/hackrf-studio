"""Hands Wi-Fi sightings and alerts to Bluebox, the companion blue-team app, with no save button.

Bluebox makes an `inbox` folder in its own per-user data folder and watches it. When that folder
exists, HackRF Studio keeps two JSON files there; without Bluebox nothing is written anywhere:

  hackrf-wifi.json    the latest sighting of each (network name, BSSID)
  hackrf-alerts.json  the newest alerts, each with an id so that Bluebox takes it once

Both look like {"format": 1, "items": [...]}, with times in seconds since 1970 (UTC). A file is
written beside the old one and swapped in, so a reader never sees half a file. New items are
merged into what the file already holds, so nothing is lost while Bluebox is closed or when
HackRF Studio restarts. No network port, no Qt.
"""
from __future__ import annotations

import json
import os
import sys
import uuid

FORMAT = 1
WIFI_FILE = "hackrf-wifi.json"
ALERTS_FILE = "hackrf-alerts.json"
MAX_WIFI = 1000
MAX_ALERTS = 500
FAILURES_TO_REPORT = 5          # a swap can fail once or twice while Bluebox is reading the file


def default_inbox() -> str:
    """The same folder as `default_inbox` in Bluebox's paths.py: keep the two in step."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "Bluebox", "inbox")


def _read(path: str) -> list[dict]:
    """What the file holds; a missing or damaged one counts as empty. Raises OSError if it is
    there but can't be read right now, so the caller doesn't replace it with less."""
    try:
        with open(path, encoding="utf-8") as f:
            items = json.load(f)["items"]
        return [x for x in items if isinstance(x, dict)]
    except FileNotFoundError:
        return []
    except (ValueError, KeyError, TypeError):
        return []


def _write(path: str, items: list[dict]) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"        # the standard and GPU editions may both be running
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"format": FORMAT, "items": items}, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _wifi_key(item: dict) -> tuple:
    return str(item.get("ssid")), str(item.get("bssid"))


def _time(item: dict, name: str) -> float:
    v = item.get(name)
    return v if isinstance(v, (int, float)) else 0


class BlueboxFeed:
    """Call add_wifi() / add_alerts() with new items, and flush() now and then to retry."""

    def __init__(self, inbox: str | None = None):
        self.inbox = inbox or default_inbox()
        self._wifi: dict[tuple, dict] = {}       # waiting to be written
        self._alerts: list[dict] = []
        self._failures = 0
        self._error = ""

    @property
    def problem(self) -> str:
        """Why sharing keeps failing, or "" when it works."""
        return f"Can't share with Bluebox: {self._error}" if self._failures >= FAILURES_TO_REPORT else ""

    def add_wifi(self, rows: list[dict]) -> None:
        """Rows as in HotspotTracker.snapshot()."""
        for r in rows:
            # Whole seconds, like the saved CSV: Bluebox tells listening sessions apart by the
            # first-heard time, so loading that CSV as well must not look like a new session.
            item = {"ssid": r.get("ssid") or "", "bssid": r["bssid"], "security": r.get("security", ""),
                    "channel": r.get("channel"), "rssi": r.get("rssi"),
                    "first": int(r["first"]), "last": int(r["last"])}
            self._wifi[_wifi_key(item)] = item
        self.flush()

    def add_alerts(self, alerts) -> None:
        """alerts.Alert objects, oldest first."""
        self._alerts += [dict(a.to_dict(), id=uuid.uuid4().hex) for a in alerts]
        self.flush()

    def flush(self) -> None:
        """Write what is waiting. Never raises: what can't be written now is kept for next time."""
        if not (self._wifi or self._alerts):
            return
        if not os.path.isdir(self.inbox):        # no Bluebox here
            self._wifi.clear()
            self._alerts.clear()
            return
        try:
            if self._wifi:
                self._flush_wifi()
            if self._alerts:
                path = os.path.join(self.inbox, ALERTS_FILE)
                _write(path, (_read(path) + self._alerts)[-MAX_ALERTS:])
                self._alerts = []
            self._failures, self._error = 0, ""
        except OSError as e:
            self._failures += 1
            self._error = e.strerror or str(e)
            self._alerts = self._alerts[-MAX_ALERTS:]

    def _flush_wifi(self) -> None:
        path = os.path.join(self.inbox, WIFI_FILE)
        old = _read(path)
        merged = {_wifi_key(x): x for x in old}
        for key, item in self._wifi.items():
            if key not in merged or item["last"] >= _time(merged[key], "last"):
                merged[key] = item
        items = sorted(merged.values(), key=lambda x: _time(x, "last"), reverse=True)[:MAX_WIFI]
        if items != old:
            _write(path, items)
        self._wifi = {}
