"""Digital TV: US channel plan and finding GNU Radio's python / grcc."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hackrf_studio import tv  # noqa: E402


def test_channel_plan():
    assert tv.channel_center(2) == 57e6 and tv.channel_center(4) == 69e6
    assert tv.channel_center(5) == 79e6 and tv.channel_center(6) == 85e6
    assert tv.channel_center(7) == 177e6 and tv.channel_center(13) == 213e6
    assert tv.channel_center(14) == 473e6 and tv.channel_center(36) == 605e6
    assert abs(tv.pilot(14) - 470.309440559e6) < 1


def test_bad_channel():
    try:
        tv.channel_low_edge(37)
    except ValueError:
        return
    raise AssertionError("channel 37 accepted")


if __name__ == "__main__":
    test_channel_plan()
    test_bad_channel()
    print("ok  tv")
