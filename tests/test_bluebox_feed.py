"""The hand-over to Bluebox: what is written, when, and what is kept back.

    python -m pytest tests      or      python tests/test_bluebox_feed.py
"""
import json
import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hackrf_studio import alerts as A  # noqa: E402
from hackrf_studio import bluebox_feed as F  # noqa: E402

T0 = 1_800_000_000.0


def _ap(bssid="02:00:00:00:00:01", ssid="Home", first=T0 + 0.7, last=T0 + 9.9, **kw):
    return dict({"ssid": ssid, "bssid": bssid, "security": "WPA2", "channel": 6, "rssi": -50.1,
                 "first": first, "last": last, "vendor": "x"}, **kw)


def _items(folder, name):
    data = json.loads((pathlib.Path(folder) / name).read_text(encoding="utf-8"))
    assert data["format"] == 1
    return data["items"]


def test_nothing_is_written_without_bluebox(tmp_path):
    f = F.BlueboxFeed(str(tmp_path / "Bluebox" / "inbox"))
    f.add_wifi([_ap()])
    f.add_alerts([A.Alert(T0, "test", "x")])
    assert not list(tmp_path.iterdir()) and not f.problem


def test_wifi_keeps_the_latest_of_each_and_survives_a_restart(tmp_path):
    F.BlueboxFeed(str(tmp_path)).add_wifi([_ap(), _ap("02:00:00:00:00:02", "<b>\u2603</b>")])
    F.BlueboxFeed(str(tmp_path)).add_wifi([_ap(first=T0 + 100, last=T0 + 101, security="Open"),
                                           _ap("02:00:00:00:00:02", "<b>\u2603</b>", last=T0 + 1)])
    items = {i["bssid"][-1]: i for i in _items(tmp_path, F.WIFI_FILE)}
    assert len(items) == 2
    assert items["1"] == {"ssid": "Home", "bssid": "02:00:00:00:00:01", "security": "Open", "channel": 6,
                          "rssi": -50.1, "first": int(T0) + 100, "last": int(T0) + 101}
    assert items["2"]["ssid"] == "<b>\u2603</b>" and items["2"]["last"] == int(T0) + 9
    assert [p.name for p in tmp_path.iterdir()] == [F.WIFI_FILE]          # no temporary files left


def test_files_stay_small(tmp_path):
    f = F.BlueboxFeed(str(tmp_path))
    f.add_wifi([_ap(f"02:00:00:00:{i // 256:02x}:{i % 256:02x}", last=T0 + i) for i in range(F.MAX_WIFI + 5)])
    f.add_alerts([A.Alert(T0 + i, "test", str(i)) for i in range(F.MAX_ALERTS + 5)])
    wifi, alerts = _items(tmp_path, F.WIFI_FILE), _items(tmp_path, F.ALERTS_FILE)
    assert len(wifi) == F.MAX_WIFI and wifi[-1]["last"] == int(T0) + 5         # the oldest went
    assert len(alerts) == F.MAX_ALERTS and alerts[0]["title"] == "5"


def test_a_failed_write_is_retried_and_reported(tmp_path):
    f = F.BlueboxFeed(str(tmp_path))
    real, F.os.replace = F.os.replace, _refuse
    try:
        f.add_alerts([A.Alert(T0, "fpv", "a")])
        assert not f.problem and not list(tmp_path.iterdir())
        for _ in range(F.FAILURES_TO_REPORT):
            f.flush()
        assert "Bluebox" in f.problem
    finally:
        F.os.replace = real
    f.add_alerts([A.Alert(T0, "fpv", "b")])
    items = _items(tmp_path, F.ALERTS_FILE)
    assert [i["title"] for i in items] == ["a", "b"] and items[0]["id"] != items[1]["id"]
    assert not f.problem


def _refuse(*_):
    raise PermissionError(13, "in use")


def test_a_damaged_file_is_replaced(tmp_path):
    for junk in ("", "[1]", '{"items": [3]}'):
        (tmp_path / F.WIFI_FILE).write_text(junk)
        F.BlueboxFeed(str(tmp_path)).add_wifi([_ap()])
        assert len(_items(tmp_path, F.WIFI_FILE)) == 1


class _Finder:
    clock = T0

    def __init__(self, rows):
        self.rows = rows

    def snapshot(self):
        return {"hotspots": self.rows}


def _app():
    from PySide6 import QtCore, QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([]), QtCore


def test_only_live_scans_are_shared(tmp_path):
    _app()
    from hackrf_studio.hotspots_view import HotspotsView
    v = HotspotsView(feed=F.BlueboxFeed(str(tmp_path)))
    v.attach(_Finder([_ap(ssid="SIM")]))                # simulator or recording
    v.poll()
    v.attach(_Finder([_ap()]), live=True)               # before its first poll the old rows are still listed
    v.attach(None)
    assert not list(tmp_path.iterdir())

    f = _Finder([_ap()])
    v.attach(f, live=True)
    v.poll()
    assert [i["ssid"] for i in _items(tmp_path, F.WIFI_FILE)] == ["Home"]
    f.rows = [_ap(), _ap("02:00:00:00:00:02", "Late")]
    v.poll()                                            # too soon to write again...
    assert len(_items(tmp_path, F.WIFI_FILE)) == 1
    v.attach(None)                                      # ...but stopping hands over the rest
    assert len(_items(tmp_path, F.WIFI_FILE)) == 2
    v.deleteLater()


def test_only_live_alerts_and_test_alerts_are_shared(tmp_path):
    _app_, QtCore = _app()
    from hackrf_studio.alerts_view import AlertsView
    s = QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    v = AlertsView(s, feed=F.BlueboxFeed(str(inbox)))

    def hit(hz):
        return v.check(fpv_hits=[{"time": T0, "hz": hz, "label": "R1"}], now=T0)
    assert len(hit(5.658e9)) == 1 and not list(inbox.iterdir())       # simulator
    v.live = True
    assert len(hit(5.7e9)) == 1
    v.test_alert()
    items = _items(inbox, F.ALERTS_FILE)
    assert [(i["kind"], i["severity"]) for i in items] == [("fpv", "warning"), ("test", "info")]
    v.deleteLater()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory() as d:
                fn(pathlib.Path(d))
            print("ok ", name)
