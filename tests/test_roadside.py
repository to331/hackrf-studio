"""Self-tests for the Traffic & roadside tab: J2735 messages, the 5.9 GHz C-V2X receiver, the
tracker, the simulator's light and the tab itself (no hardware needed).

    python -m pytest -q tests/test_roadside.py      or      python tests/test_roadside.py
"""
import os
import sys
import tempfile
import time

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hackrf_studio import roadside as R  # noqa: E402
from hackrf_studio.decoders import cv2x as C  # noqa: E402
from hackrf_studio.decoders import j2735 as J  # noqa: E402

RNG = np.random.default_rng(59)
HOME = (41.9, -87.9)


# ---- messages -------------------------------------------------------------------------------
# Made with our encoder and then read, re-encoded byte for byte and compared field by field with an
# independent ASN.1 library (pycrate, its ISO/TS 19091 module), so a mistake in the schema can't hide.
SPAT_HEX = ("00133e4003e803c266e1d3b902640c79f480038269031000003e87724101090160674202066f8000afda300c2ff32c65083c658c0640"
            "405810064801010c0c0f80")
MAP_HEX = ("00128093380230207039b874ee026903539ff4d00db5858005f400b701464006d8020cc622800000600002a1908913804a8145788a87"
           "b2052c000363c02c530000805b008198c85000000200005432112270095028af1150f640a593888000058a10002013601833198a00041"
           "0020000150c84489c02540a2bc4543d90296002a00281629000100600124080002c01369e4e1c0323fe00")
SRM_HEX = "001d327001f409c4040394001c13482493008007d200020004fe30b131b23468f1986b49d202d693a4040015007818ac40a420dd40"
SSM_HEX = "001e1900005000409a405ce0000009a1210d00d40600004000600088"


def test_messages_checked_against_another_library():
    v = J.decode_frame(bytes.fromhex(SPAT_HEX))["value"]["intersections"][0]
    assert v["name"] == "Main & 1st" and v["id"] == {"region": 7, "id": 1234} and v["status"] == {"preemptIsActive"}
    e = v["states"][0]["state-time-speed"][0]
    assert e["eventState"] == "protected-Movement-Allowed" and e["timing"]["maxEndTime"] == 24600
    assert e["speeds"][0]["speed"] == 300 and v["states"][0]["maneuverAssistList"][0]["waitOnStop"] is True
    m = J.decode_frame(bytes.fromhex(MAP_HEX))["value"]["intersections"][0]
    assert m["refPoint"]["lat"] == 417000000 and len(m["laneSet"]) == 4
    assert J.movements(m) == {2: "Northbound left, straight", 4: "Westbound right", 8: "Crosswalk"}
    assert m["laneSet"][3]["nodeList"][1]["offsetYaxis"] == ("large", 5000)
    s = J.decode_frame(bytes.fromhex(SRM_HEX))["value"]
    assert s["requestor"]["type"]["role"] == "fire" and s["requests"][0]["request"]["inBoundLane"] == ("approach", 3)
    a = J.decode_frame(bytes.fromhex(SSM_HEX))["value"]["status"][0]["sigStatus"][0]
    assert a["status"] == "granted" and a["requester"]["id"] == ("stationID", 77)
    for h, mid in ((SPAT_HEX, 19), (MAP_HEX, 18), (SRM_HEX, 29), (SSM_HEX, 30)):
        b = bytes.fromhex(h)
        assert J.encode(mid, J.decode_frame(b)["value"]) == b


def test_damaged_messages_never_raise():
    for h in (SPAT_HEX, MAP_HEX, SRM_HEX, SSM_HEX):
        b = bytearray.fromhex(h)
        for _ in range(300):
            c = bytearray(b)
            for i in RNG.integers(0, len(c), 3):
                c[i] = int(RNG.integers(0, 256))
            J.decode_frame(bytes(c))
            J.find_messages(J.wrap_unsecured(bytes(c)))
    assert J.find_messages(RNG.integers(0, 256, 5000, np.uint8).tobytes()) == []


def test_finding_messages_in_packets():
    f = bytes.fromhex(MAP_HEX)
    plain = J.wrap_unsecured(f)
    signed = b"\x03\x00\x82\x01\x03\x81\x00\x40\x03\x80" + bytes([0x81, len(f)]) + f + bytes(80)
    for p in (plain, signed, b"\x01\x02\x03" + plain):
        assert [m["kind"] for m in J.find_messages(p)] == ["MAP"]


def test_countdown_clock():
    x = {"moy": 59, "timeStamp": 59_000}                  # 12:59:59 by the light's own clock
    now = J.tenths_of_hour(x, 0.0)
    assert J.seconds_left(20, now) == 3.0                 # 2.0 s past the next hour
    assert J.seconds_left(36001, now) is None and J.seconds_left(35980, now) == 0.0


# ---- radio ------------------------------------------------------------------------------------
def test_published_check_values():
    msg = np.unpackbits(np.frombuffer(b"123456789", np.uint8))
    assert C.crc(msg, *C.CRC16) == 0x31C3 and C.crc(msg, *C.CRC24A) == 0xCDE703 and C.crc(msg, *C.CRC24B) == 0x23EF52
    # tables in TS 36.212 / 36.213, read off the standard
    assert C.TURBO[40] == (3, 10) and C.TURBO[6144] == (263, 480) and len(C.TURBO) == 188
    assert C.TBS[0, 0] == 16 and C.TBS[5, 17] == 1544 and C.TBS[26, 109] == 75376
    assert C.riv(1, 0, 10) == 0 and C.riv(10, 0, 10) == 19 and len(C._riv_table(10)) == 55
    # the sequence generator against its definition, bit by bit
    ci, n = 0x155AB3, 200
    x1, x2 = [1] + [0] * 30, [ci >> i & 1 for i in range(31)]
    for i in range(1600 + n):
        x1.append(x1[i + 3] ^ x1[i])
        x2.append(x2[i + 3] ^ x2[i + 2] ^ x2[i + 1] ^ x2[i])
    assert C.gold(ci, n).tolist() == [x1[i + 1600] ^ x2[i + 1600] for i in range(n)]


def test_turbo_and_control_codes():
    for k in (40, 512, 1504, 6144):
        b = RNG.integers(0, 2, k).astype(np.uint8)
        d = C._turbo_encode(b)
        llr = (1 - 2.0 * d) * 2 + 2 * RNG.standard_normal(d.shape)
        assert C._turbo_decode(llr, k, lambda x: np.array_equal(x, b)) is not None, k
    b = RNG.integers(0, 2, 48).astype(np.uint8)
    llr = (1 - 2.0 * C._conv_encode(b)) + 0.7 * RNG.standard_normal((3, 48))
    assert np.array_equal(C._tbcc_decode(llr.astype(np.float32)), b)


def capture(bursts, n, snr_db, cfo=0.0):
    """bursts: (start, samples, gain); snr against one burst's power over the 20 MHz."""
    x = np.zeros(n, complex)
    for a, b, g in bursts:
        x[a:a + b.size] += g * b
    x *= np.exp(2j * np.pi * cfo * np.arange(n) / 20e6)
    s = np.sqrt(np.mean(np.abs(bursts[0][1]) ** 2) / 10 ** (snr_db / 10) / 2) if bursts else 1.0
    return (0.05 * (x + s * (RNG.standard_normal(n) + 1j * RNG.standard_normal(n)))).astype(np.complex64)


def receive(x, nrb=100, block=131072):
    rx = C.Cv2xReceiver(nrb=nrb, threaded=False)
    for i in range(0, x.size, block):
        rx.process(x[i:i + block])
    return rx, rx.take_events()


def packet(hexframe, **kw):
    return C.modulate_subframe(C.build_mac(J.wrap_unsecured(bytes.fromhex(hexframe))), **kw)


def test_light_with_carrier_error_and_noise():
    b = [(300_000 + 200_000 * i, packet(SPAT_HEX, channel=2 * i, l=2, mcs=5, ssf=(3 * i) % 10, shift=3 * i), 1)
         for i in range(4)]
    for cfo, snr in ((-118e3, 10), (0, 0), (95e3, -2)):
        rx, got = receive(capture(b, 1_200_000, snr, cfo))
        assert [g["message"]["kind"] for g in got] == ["SPAT"] * 4, (cfo, snr, rx.stats())


def test_two_senders_at_once_and_an_echo():
    a, b = packet(SPAT_HEX, channel=0, l=2), packet(SRM_HEX, channel=5, l=2, ssf=0, shift=6)
    late = np.concatenate([np.zeros(12), a])                                   # an echo 0.6 us later
    x = capture([(300_000, a, 1), (300_000, late, 0.5j), (300_008, b, 0.6)], 700_000, 10, 20e3)
    _rx, got = receive(x)
    assert sorted(g["message"]["kind"] for g in got) == ["SPAT", "SRM"]


def test_long_message_over_several_blocks():
    f = J.wrap_unsecured(b"\x00\x1f" + bytes([0x80 | 1500 >> 8, 1500 & 255]) + bytes(RNG.integers(4, 256, 1500, np.uint8)))
    # 10 subchannels at 16QAM: more than one turbo code block
    _rx, got = receive(capture([(300_000, C.modulate_subframe(C.build_mac(f), l=8, mcs=12), 1)], 700_000, 20))
    assert [g["message"]["kind"] for g in got] == ["TIM"]
    # and split over two bursts by the RLC layer
    parts = [C.build_mac(f[:800], sn=31, fi=1), C.build_mac(f[800:], sn=0, fi=2)]
    b = [(300_000 + 40_000 * i, C.modulate_subframe(p, l=6, mcs=8, ssf=i), 1) for i, p in enumerate(parts)]
    rx, got = receive(capture(b, 800_000, 15))
    assert [g["message"]["kind"] for g in got] == ["TIM"], rx.stats()


def test_repeat_helps_a_weak_signal():
    mac = C.build_mac(J.wrap_unsecured(bytes.fromhex(SPAT_HEX)))
    alone = both = 0
    for t in range(6):
        w = [C.modulate_subframe(mac, l=2, mcs=9, ssf=2 + 5 * r, retx=r, gap=5) for r in (0, 1)]
        n = [capture([(700, x, 1)], 25_000, -6.5) for x in w]
        z = [C._refit(x, 24_000).astype(np.complex64) for x in n]
        saved = {}
        one = [any(r["tb"] for r in C.decode_subframe(x, 100)) for x in z]
        alone += sum(one) > 0
        both += any(r["tb"] for x in z for r in C.decode_subframe(x, 100, saved))
    assert both >= alone, (alone, both)


def test_narrow_channel_and_offset_recording():
    w = packet(SPAT_HEX, nrb=50, pool=(10, 5), channel=3, l=2)
    _rx, got = receive(capture([(300_000, w, 1)], 700_000, 10), nrb=50)
    assert len(got) == 1
    n = 700_000
    x = capture([(300_000, w, 1)], n, 10) * np.exp(2j * np.pi * 4e6 * np.arange(n) / 20e6)
    rx = C.Cv2xReceiver(nrb=50, offset=4e6, threaded=False)
    rx.process(x.astype(np.complex64))
    rx.process(np.zeros(131072, np.complex64))
    assert len(rx.take_events()) == 1
    for bad in ({"fs": 10e6}, {"offset": 8e6}):
        try:
            C.Cv2xReceiver(threaded=False, **bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_noise_and_other_signals_give_nothing():
    rx, got = receive(capture([], 6_000_000, 0))
    assert got == [] and rx.bursts < 5
    wifiish = RNG.standard_normal(19_000) + 1j * RNG.standard_normal(19_000)
    rx, got = receive(capture([(k * 40_000 + 5000, wifiish, 1) for k in range(20)], 900_000, 20))
    assert got == [] and rx.controls == 0


def test_blocks_of_any_size_and_load():
    b = [(50_000 + 200_000 * i, packet(SPAT_HEX, l=2, ssf=i % 10), 1) for i in range(30)]
    x = capture(b, 6_200_000, 5)
    for block in (131072, 50_001):
        t = time.perf_counter()
        rx, got = receive(x, block=block)
        load = (time.perf_counter() - t) / (x.size / 20e6)
        assert len(got) == 30, (block, len(got), rx.stats())
        print(f"    blocks of {block}: load {load:.2f} s per s of signal")
        assert load < 5.0                                    # generous: shared test machines are slow


# ---- tracker, simulator, tab --------------------------------------------------------------------
def test_simulated_light_through_the_radio():
    from hackrf_studio.sources import SimulatedSource
    src = SimulatedSource(20e6, 5915e6)
    src._t_next = time.monotonic() + 1e9
    rx = C.Cv2xReceiver(threaded=False)
    tr = R.TrafficTracker()
    real_sleep, time.sleep = time.sleep, lambda _s: None      # run faster than real time
    try:
        for _ in range(170):
            rx.process(src.read(131072))
    finally:
        time.sleep = real_sleep
    ev = rx.take_events()
    for e in ev:
        tr.handle(e)
    snap = tr.snapshot(now=ev[-1]["time"])
    c = snap["crossings"][0]
    assert c["name"] == R.SIM_NAME and len(c["lights"]) == 4 and c["lat"] is not None, snap
    assert any(x["name"].startswith("Northbound") for x in c["lights"])
    assert {x["color"] for x in c["lights"]} <= {"red", "yellow", "green"}
    assert snap["counts"]["SPAT"] >= 7 and snap["counts"]["MAP"] >= 1


def _event(k, wall):
    return {"time": wall, "message": J.decode_frame(R.sim_message(k, wall, HOME)), "rssi_db": -40.0, "snr_db": 20.0}


def test_tracker():
    tr, t0 = R.TrafficTracker(), 1_800_000_000.0
    for k in range(100, 160):
        tr.handle(_event(k, t0 + k / 10))
    tr.handle({"time": t0 + 16, "message": {"id": 20, "kind": "BSM", "label": "Car safety message", "size": 40}})
    now = t0 + 15.8
    c = tr.snapshot(now)["crossings"][0]
    assert c["live"] and c["requests"] == [dict(who="Fire truck", answer="granted", time=t0 + 15.5)]
    assert "emergency preemption active" in c["status"]
    for x, which in zip(c["lights"], "aabb"):
        phase, left = R._sim_state(which, now)
        assert x["words"] == J.LIGHT[phase][1] and abs(x["min"] - left) < 0.25, (x, phase, left)
    snap = tr.snapshot(now)
    assert snap["counts"]["BSM"] == 1 and not any("Car" in s for _t, s in snap["log"])
    assert not tr.snapshot(now + 60)["crossings"][0]["live"]
    assert tr.snapshot(now + 4000)["crossings"] == []


def test_every_signal_has_a_tune_target():
    from hackrf_studio.catalog import MODE_TEXT
    from hackrf_studio.roadside_view import signal_preset
    for s in R.SIGNALS:
        p = signal_preset(s)
        assert p.mode in MODE_TEXT and p.freq >= 1e6
    assert signal_preset(next(s for s in R.SIGNALS if "(scan)" in s[0])).is_range


def test_view_offscreen():
    from PySide6 import QtCore, QtWidgets
    from hackrf_studio.decoders.zigbee import ZigbeeTracker
    from hackrf_studio.roadside_view import RoadsideView
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    with tempfile.TemporaryDirectory() as d:
        tr, zb = R.TrafficTracker(), ZigbeeTracker()
        v = RoadsideView(tr, zb, QtCore.QSettings(os.path.join(d, "s.ini"), QtCore.QSettings.IniFormat))
        tuned, started, where = [], [], []
        v.tuneRequested.connect(tuned.append)
        v.v2xStart.connect(started.append)
        v.showOnMap.connect(lambda a, b: where.append((a, b)))
        for b in v.tune_buttons:
            b.click()
        assert [p.mode for p in tuned][:4] == ["V2X", "V2X", "V2X", "ZIGBEE"] and len(tuned) == len(R.SIGNALS)
        v.v2x_btn.click()
        assert started == [{"center": 5915e6, "nrb": 100}]
        t0 = time.time()
        for k in range(100, 130):
            tr.handle(_event(k, t0 - 3 + (k - 100) / 10))
        v.refresh_v2x({"bursts": 1, "blocks": 1}, now=t0)
        assert v.light_table.rowCount() == 4 and "SIM Main St &amp; 1st" in v.cross_lbl.text()
        assert v.light_table.item(0, 2).text().endswith(" s")
        v.map_btn.click()
        assert abs(where[0][0] - 41.904) < 1e-6
        zb.handle({"kind": "Data", "encrypted": True, "seq": 1, "pan": 5, "src": "0x0007", "dst": "", "size": 9,
                   "channel": 12, "freq": 2410e6, "rssi_db": -50.0, "time": time.time()})
        v.refresh_zigbee({"channels": [11, 12, 13, 14]})
        assert v.zb_table.rowCount() == 1 and v.zb_table.item(0, 4).text() == "yes"
        v.show_lights(5920e6)
        assert v.v2x_request() == {"center": 5920e6, "nrb": 50}
        v.set_limits("too narrow", None)
        assert not v.v2x_btn.isEnabled() and v.zb_btn.isEnabled()
        v.close()
        app.processEvents()


if __name__ == "__main__":
    t0 = time.time()
    names = [k for k in sorted(globals()) if k.startswith("test_")]
    for k in names:
        t = time.time()
        globals()[k]()
        print(f"ok  {k}  ({time.time() - t:.1f} s)")
    print(f"all {len(names)} passed in {time.time() - t0:.1f} s")
