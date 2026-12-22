"""GNU Radio menu: bundled flowgraph library, finding GNU Radio Companion, launching a copy."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hackrf_studio import grc  # noqa: E402


def test_library_titles():
    lib = grc.library()
    assert len(lib) >= 2 and all(d["bundled"] for d in lib[:2])
    titles = {d["title"] for d in lib}
    assert "FM broadcast radio" in titles


def test_find_and_launch_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(grc, "user_folder", lambda: str(tmp_path / "mine"))
    fake = tmp_path / "gnuradio-companion"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    assert grc.find_companion(str(fake)) == str(fake)
    fg = grc.library()[0]["path"]
    p = grc.launch(str(fake), fg)
    p.wait(10)
    assert (tmp_path / "mine" / os.path.relpath(fg, grc.BUNDLED)).exists()
