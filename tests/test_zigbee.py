"""Self-tests for the 802.15.4 (Zigbee / road sensor) receiver (no hardware needed).

    python -m pytest -q tests/test_zigbee.py      or      python tests/test_zigbee.py
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hackrf_studio.decoders import zigbee as Z  # noqa: E402

RNG = np.random.default_rng(15_4)


def data_frame(pan, dst, src, seq, body=b"hello", secured=False):
    fc = 0x8841 | (8 if secured else 0)              # data, PAN compression, short addresses
    return (fc.to_bytes(2, "little") + bytes([seq]) + pan.to_bytes(2, "little") + dst.to_bytes(2, "little")
            + src.to_bytes(2, "little") + body)


def scene(items, n, snr_db, center=Z.STEPS[0][0]):
    """items: (channel, start sample, frame, carrier error Hz); snr in the 2 MHz channel."""
    x = np.zeros(n, np.complex128)
    for ch, at, fr, cfo in items:
        s = Z.modulate(fr)
        x[at:at + s.size] += s * np.exp(2j * np.pi * (Z.CHANNELS[ch] - center + cfo) * np.arange(s.size) / 20e6 + 1j)
    sigma = np.sqrt(10 ** (-snr_db / 10) * 10 / 2)   # 20 MHz of noise is ten times the channel's
    return (0.1 * (x + sigma * (RNG.standard_normal(n) + 1j * RNG.standard_normal(n)))).astype(np.complex64)


def receive(x, block=131072):
    rx = Z.ZigbeeReceiver(threaded=False)
    for i in range(0, x.size, block):
        rx.process(x[i:i + block])
    return rx.take_events()


def test_reference_values():
    # the acknowledgement example in the 802.15.4 standard's FCS clause
    assert Z.fcs(bytes([0x02, 0x00, 0x6A])) == bytes([0xE4, 0x79])
    # rows of the standard's symbol-to-chip table
    row = lambda s: "".join(map(str, Z.CHIPS[s]))
    assert row(1) == "11101101100111000011010100100010"
    assert row(7) == "10011100001101010010001011101101"
    assert row(8) == "10001100100101100000011101111011"
    assert row(15) == "11001001011000000111011110111000"


def test_headers():
    m = Z.parse_frame(data_frame(0x1A62, 0x0000, 0x4F21, 9, secured=True))
    assert (m["kind"], m["pan"], m["dst"], m["src"], m["encrypted"]) == ("Data", 0x1A62, "0x0000", "0x4f21", True)
    beacon = bytes.fromhex("0080 05 621a 0000 ff cf 0000".replace(" ", ""))
    m = Z.parse_frame(beacon)
    assert (m["kind"], m["pan"], m["src"], m["dst"]) == ("Beacon", 0x1A62, "0x0000", "")
    for k in range(len(beacon)):
        Z.parse_frame(beacon[:k])                     # cut short: must not raise


def test_four_channels_with_carrier_error():
    items = [(ch, 60_000 + 150_000 * i + 777 * i, data_frame(0x1A62, 0, 0x100 + i, i, bytes(range(20 + 25 * i))), cfo)
             for i, (ch, cfo) in enumerate([(11, -110e3), (12, 40e3), (13, -33e3), (14, 120e3)])]
    got = receive(scene(items, 800_000, 12))
    assert [(g["channel"], g["src"]) for g in got] == [(11, "0x0100"), (12, "0x0101"), (13, "0x0102"), (14, "0x0103")], got
    for g, it in zip(got, items):
        assert abs(g["cfo_hz"] - it[3]) < 5e3 and g["size"] == len(it[2])


def test_weak_and_back_to_back():
    fr = [(12, 20_000 + 30_000 * k, data_frame(1, 2, 3, k), 25e3) for k in range(20)]
    got = receive(scene(fr, 640_000, 4))
    assert len(got) >= 18, len(got)


def test_noise_gives_nothing():
    assert receive(scene([], 4_000_000, 0)) == []


def test_steps_and_tracker():
    tuned = []
    rx = Z.ZigbeeReceiver(retune=tuned.append, center_getter=lambda: tuned[-1] if tuned else Z.STEPS[0][0],
                          dwell_s=0.0, threaded=False)
    rx._since -= 1
    noise = scene([], 131072, 0)
    rx.process(noise)                                 # asks for the next tuning
    assert tuned == [Z.STEPS[1][0]]
    rx.process(noise)                                 # the first block there switches the channels
    assert [c.number for c in rx.chans] == [15, 16, 17, 18]
    rx.dwell_s = 99
    x = scene([(17, 50_000, data_frame(5, 0, 7, 1), 0.0)], 262_144, 15, center=Z.STEPS[1][0])
    rx.process(x)
    rx.process(noise)
    tr = Z.ZigbeeTracker()
    for m in rx.take_events():
        m["time"] = 1000.0
        tr.handle(m)
    d = tr.snapshot(now=1001.0)
    assert len(d) == 1 and d[0]["src"] == "0x0007" and d[0]["channel"] == 17 and d[0]["count"] == 1
    assert tr.snapshot(now=1e6) == []


def test_keeps_up():
    rx = Z.ZigbeeReceiver(threaded=False)
    x = scene([(11, 5000, data_frame(1, 2, 3, 4), 0)], 4_000_000, 10)
    t = time.perf_counter()
    for i in range(0, x.size, 131072):
        rx.process(x[i:i + 131072])
    load = (time.perf_counter() - t) / (x.size / 20e6)
    print(f"    load {load:.2f} s per s of signal")
    assert load < 3.0                                 # generous: shared test machines are slow


if __name__ == "__main__":
    t0 = time.time()
    names = [k for k in sorted(globals()) if k.startswith("test_")]
    for k in names:
        t = time.time()
        globals()[k]()
        print(f"ok  {k}  ({time.time() - t:.1f} s)")
    print(f"all {len(names)} passed in {time.time() - t0:.1f} s")
