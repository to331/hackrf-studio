# HackRF Studio

A receive-only desktop app for the **HackRF One** on Windows (also runs on macOS/Linux).

- **Live spectrum + waterfall** up to 20 MHz wide, click anywhere to tune
- **Listen**: wideband FM (broadcast), narrowband FM, AM, USB/LSB, with squelch and volume
- **Aircraft map**: decodes ADS-B on 1090 MHz and shows nearby planes on a live map with callsign, altitude, speed, heading and trails
- **209 built-in frequencies** in 15 groups (FM, airband, NOAA weather, marine, FRS/GMRS, CB, ham, WWV, rail, satellites, ISM, Wi-Fi/cellular views…), searchable, plus your own saved list
- **Record** raw IQ (SigMF, 8-bit or float) and demodulated audio (WAV)
- **Play back** recordings (SigMF or `hackrf_transfer` `.cs8` files) with seek, loop and speed, then listen, re-tune or decode ADS-B from them
- **Simulator** source so you can try everything without the radio plugged in

The app never transmits.

---

## 0. Easiest: the standalone .exe
Download **HackRF-Studio-Windows.zip** from the latest [release](https://github.com/to331/hackrf-studio/releases/latest), unzip it anywhere, and run **HackRF Studio.exe**. Nothing else to install (on a PC that has never used a HackRF, see *READ ME FIRST.txt* for the one-time USB driver step). **Help → Check for updates** installs new versions with one click.

The rest of this guide is for running from source.

## 1. One-time setup on Windows (from source)

### a) USB driver (skip if `hackrf_info` already finds your board)
Windows needs the **WinUSB** driver for the HackRF. Recent HackRF firmware usually gets it automatically. If not:
1. Plug in the HackRF, download **Zadig** from <https://zadig.akeo.ie/> and run it.
2. *Options → List All Devices*, pick **HackRF One**.
3. Make sure the target driver says **WinUSB**, click *Install/Replace Driver*.

### b) Install Miniforge (Python + conda-forge)
Download and run **Miniforge3-Windows-x86_64.exe** from <https://github.com/conda-forge/miniforge/releases/latest>. Defaults are fine ("Just me").

### c) Create the app's environment
Unzip this folder somewhere (for example `Documents\hackrf-studio`) and **double-click `setup_windows.bat`**.
It creates a conda environment called `hackrf-studio` with SoapySDR, the HackRF driver module, Qt and the rest, then runs `hackrf_info` to check that your HackRF is visible.

Doing it by hand instead, in the **Miniforge Prompt**:
```bat
cd %USERPROFILE%\Documents\hackrf-studio
conda env create -f environment.yml
conda activate hackrf-studio
hackrf_info
SoapySDRUtil --find="driver=hackrf"
```
Both commands should list your board's serial number.

## 2. Run it
Double-click **`run_windows.bat`**, or from the Miniforge Prompt:
```bat
conda activate hackrf-studio
python -m hackrf_studio          # add --sim to start in the simulator
```

## 3. Using it

**Listen to FM radio**
1. Extend the telescopic antenna (about 75 cm for FM).
2. Device = *HackRF One*, Sample rate = *10 Msps*, press **▶ Start** (or Space).
3. In the **Frequencies** panel on the right, open *Broadcast FM radio*, double-click an entry, then click any station hump in the waterfall. Use LNA/VGA gain until stations stand well above the floor without the red **OVERLOAD** warning.

**Aircraft map (ADS-B)**
1. Collapse the antenna to about **7 cm** (a quarter wave at 1090 MHz). A 1090 MHz antenna by a window works much better.
2. Open the **✈ Aircraft (ADS-B)** tab and type your receiver location (decimal degrees, e.g. `41.88`, `-87.63`) → *Set*. It's optional but adds range rings and distances, and places planes faster.
3. Press **✈ Start ADS-B receiver**. The app retunes to 1090 MHz at 4 Msps and turns on the RF amp (LNA 32, VGA 40). Planes appear as they're heard; click a row to jump to it on the map.
4. The map tiles (Esri Dark/Streets/Satellite, or OpenStreetMap, from the layer switcher at top right) need an internet connection and no API key; decoding works offline.

**Presets**: search box filters by name, MHz or mode. *＋ Save current* stores what you're tuned to under *My frequencies* (kept in `%APPDATA%\HackRF Studio\my_frequencies.json`). Entries marked *View* are spectrum-only (Wi-Fi, cellular, TV).
The same list is in `HackRF_Frequency_Database.xlsx` for browsing and filtering in Excel.

**Recording and playback**
- *● Record IQ* saves the whole visible band as `iq_<date>_<MHz>.sigmf-data` + `.sigmf-meta` in the folder shown (default `HackRF Recordings` in your user folder). 8-bit IQ at 10 Msps is 20 MB per second, so keep captures short or lower the sample rate.
- *● Record audio* saves what you hear as a WAV.
- *Open recording…* plays a capture back in real time. You can click-tune within it, change mode, or start the ADS-B receiver if it was recorded at 1090 MHz (2/4/8 Msps). Raw `hackrf_transfer` files: pick format *ci8* and enter the rate and frequency you used.

**Keyboard**: Space = start/stop, M = mute, Ctrl+O = open recording, arrow keys/mouse wheel on the frequency box step by the chosen step.

## 4. Tips and limits
- **CPU**: 8–10 Msps is the sweet spot. At 16–20 Msps the spectrum is fine but audio may stutter on slower PCs.
- The HackRF has a spike at the exact centre frequency. The app keeps it just outside the channel you listen to; you'll see it in the waterfall, which is normal.
- **Protect the input**: max about −5 dBm. Keep the RF amp off near transmitters (e.g. your own walkie-talkie or a nearby broadcast tower).
- HackRF covers 1 MHz–6 GHz but is weak below ~10 MHz; shortwave/HF needs a long-wire antenna.
- Most police/fire systems are digital or trunked (P25, DMR); this app's analog modes can't decode those.
- In the US, listening is generally legal, but don't share or act on private conversations you overhear.

## 5. Troubleshooting
| Problem | Fix |
|---|---|
| "No HackRF found" | Re-plug, try another USB port/cable, re-run Zadig (WinUSB), close other SDR programs (SDR#, SDR++, GQRX can't share the radio). `hackrf_info` must work first. |
| "SoapySDR Python bindings are not installed" | You're not in the `hackrf-studio` environment. Use `run_windows.bat` or `conda activate hackrf-studio`. |
| No sound | Check the Windows default output device and the Volume/Mute controls; the status bar says if no audio device was found. |
| Choppy audio | Lower the sample rate (8 or 10 Msps) and FFT size. |
| Map is blank but planes are listed | No internet for map tiles, or a firewall blocks `server.arcgisonline.com`. Try the layer switcher (top right of the map). |
| No planes | Antenna length/position matters most; put it high, near a window. Check that the spectrum at 1090 MHz shows short bursts. |

## 6. Publishing an update
1. Bump `__version__` in `hackrf_studio/__init__.py` (e.g. `0.2.1`), commit and push to `main`.
2. On GitHub: **Releases → Draft a new release**, tag `v0.2.1` (create it on `main`), add notes, **Publish**.
3. GitHub Actions (`.github/workflows/release.yml`) builds the Windows .exe, runs its self-check, and attaches `HackRF-Studio-Windows.zip` to that release (about 10 minutes). Installed copies offer it under **Help → Check for updates** (and check quietly once a day).

To build the .exe locally instead: run `tools\build_exe.bat` (after `setup_windows.bat`).

## 7. For tinkerers
```
hackrf_studio/
  app.py            main window, controls, tuning logic
  engine.py         radio thread: source → recorders, ADS-B, spectrum, demodulator → audio
  sources.py        HackRF (SoapySDR), file playback, simulator
  dsp.py            mixer, polyphase decimators, FM/AM/SSB demodulators, spectrum
  adsb.py           Mode S demodulator, CRC + 1-bit error fix, CPR position decoding, tracker
  views.py          spectrum + waterfall widget
  aircraft_view.py  Leaflet map + aircraft table
  updater.py        GitHub Releases update check + self-install
  presets.json      built-in frequency list (edit freely)
  web/              map page + bundled Leaflet 1.9.4
packaging/          PyInstaller spec + launcher for the standalone .exe
tools/              build_exe.bat, fix_qt_dll_conflict.py, make_frequency_xlsx.py
tests/test_core.py  self-tests (no hardware): python -m pytest tests
```
