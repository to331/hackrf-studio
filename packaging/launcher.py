"""Entry point for the standalone (PyInstaller) build of HackRF Studio."""
import os
import sys
import traceback


def _setup_frozen_paths():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    # Make SoapySDR load the HackRF module bundled with the app, not one from
    # wherever it was built.
    mod_dirs = []
    soapy_lib = os.path.join(base, "lib", "SoapySDR")
    if os.path.isdir(soapy_lib):
        mod_dirs = [os.path.join(soapy_lib, d) for d in os.listdir(soapy_lib)
                    if d.startswith("modules")]
    os.environ["SOAPY_SDR_ROOT"] = base
    if mod_dirs:
        os.environ["SOAPY_SDR_PLUGIN_PATH"] = os.pathsep.join(mod_dirs)
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(base)
    os.environ["PATH"] = base + os.pathsep + os.environ.get("PATH", "")


def _report_crash():
    text = traceback.format_exc()
    try:
        d = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "HackRF Studio")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "crash.log"), "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text[-1500:], "HackRF Studio failed to start", 0x10)
    else:
        sys.stderr.write(text)


def _self_test(out_path: str) -> int:
    """Checks the bundle has everything (used by the release build). Writes a report."""
    lines, ok = [], True

    def check(name, fn, required=True):
        nonlocal ok
        try:
            lines.append(f"ok   {name}: {fn()}")
        except Exception as e:  # noqa: BLE001
            if required:
                ok = False
            lines.append(f"{'FAIL' if required else 'WARN'} {name}: {type(e).__name__}: {e}")

    def soapy():
        import SoapySDR
        mods = SoapySDR.listModules()
        hack = [m for m in mods if "hackrf" in m.lower()]
        if not hack:
            raise RuntimeError(f"HackRF module not found in {mods}")
        err = SoapySDR.loadModule(hack[0])
        if err:
            raise RuntimeError(err)
        SoapySDR.Device.enumerate("driver=hackrf")  # no device needed, must not raise
        return hack[0]

    def adsb():
        from hackrf_studio import adsb as a
        t = a.AdsbTracker()
        t.handle(bytes.fromhex("8D4840D6202CC371C32CE0576098"), 0)
        cs = t.snapshot(now=0)[0]["callsign"]
        assert cs == "KLM1023", cs
        return cs

    def decoders():
        import importlib
        for m in ("aprs", "morse", "rds", "same", "tones"):
            importlib.import_module(f"hackrf_studio.decoders.{m}")
        from hackrf_studio.decoders import ais
        from hackrf_studio.decoders.hub import DecoderHub
        DecoderHub()
        m = ais.parse_ais(ais.encode_static(366123456, "SELF TEST", "W1AW", 70, "HOME"))
        assert m["name"] == "SELF TEST", m
        return "RDS, APRS, AIS, SAME, tones, Morse"

    def drones():
        from hackrf_studio.decoders import ble, remoteid, wifi
        from hackrf_studio import avi, drones as dr, fpv, fpvscan
        assert fpvscan.FpvAutoScan([("F4", 5800e6)]).sweep_channels() == [("F4", 5800e6)]
        msg = remoteid.encode_basic_id("SELFTEST0001")
        got = remoteid.from_ble_adv_data(remoteid.ble_adv_data(msg))
        assert got and got[0]["uas_id"] == "SELFTEST0001", got
        dr.RemoteIdReceiver()
        assert ble.ADV_CHANNELS and hasattr(wifi, "WifiReceiver") and fpv.BANDS and avi.MjpegAviWriter
        return f"Remote ID, Bluetooth, Wi-Fi, FPV video ({sum(len(c) for c in fpv.BANDS.values())} channels)"

    def sweep():
        from hackrf_studio.survey import find_hackrf_sweep
        p = find_hackrf_sweep()
        if not p:
            raise FileNotFoundError("hackrf_sweep")
        return p

    def data():
        import hackrf_studio
        base = os.path.dirname(hackrf_studio.__file__)
        for rel in ("presets.json", os.path.join("web", "map.html"), os.path.join("web", "app_icon.png"),
                    os.path.join("web", "leaflet", "leaflet.js")):
            if not os.path.exists(os.path.join(base, rel)):
                raise FileNotFoundError(rel)
        return base

    check("numpy/scipy", lambda: __import__("scipy.signal").__version__)
    check("sounddevice", lambda: __import__("sounddevice").__version__)
    check("SoapySDR + HackRF module", soapy)
    check("Qt WebEngine", lambda: __import__("PySide6.QtWebEngineWidgets").__version__)
    check("ADS-B decoder", adsb)
    check("decoders", decoders)
    check("drones and FPV video", drones)
    check("hackrf_sweep (band survey)", sweep, required=False)
    check("openpyxl (Excel import/export)", lambda: __import__("openpyxl").__version__)
    check("data files", data)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        _setup_frozen_paths()
    else:  # running from source: make the package importable
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if "--self-test" in sys.argv:
        i = sys.argv.index("--self-test")
        out = sys.argv[i + 1] if i + 1 < len(sys.argv) else "self-test.txt"
        sys.exit(_self_test(out))
    try:
        from hackrf_studio.app import main
        main()
    except SystemExit:
        raise
    except Exception:
        _report_crash()
        sys.exit(1)
