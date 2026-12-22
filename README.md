# HackRF Studio

A receive-only desktop app for the **HackRF One** on Windows (also runs on macOS/Linux).

- **Live spectrum + waterfall** up to 20 MHz wide, click anywhere to tune
- **Listen**: wideband FM (broadcast), narrowband FM, AM, USB/LSB, CW, with squelch and volume
- **Map**: aircraft from ADS-B (1090 MHz), ships from AIS (161.975/162.025 MHz), APRS stations (144.390 MHz) and drones with their pilots (Remote ID) on one live map, with trails and tables
- **FPV video**: watch analog FPV video (drones, FPV cameras) on 900 MHz, 1.2–1.3 GHz, 2.4 GHz, 3.3 GHz and 5.8 GHz: channel tables, *Watch strongest*, snapshots and recording to .avi
- **Drones**: Remote ID receiver (Bluetooth and Wi-Fi: serial number, position, height, speed, pilot location) and a signal finder that sweeps the drone bands, guesses what each signal is (analog video, digital video link, RC control link, Wi-Fi) and tracks one signal's strength for direction finding
- **Decoders**: RDS (FM station name and song), CTCSS/DCS tone codes, DTMF digits, APRS packets, SAME weather alerts, Morse code (5 to 40 WPM)
- **Scanner**: scans any group of the frequency list or a custom range, stops on activity, logs every hit (hold, skip, lock out, CSV export)
- **Band survey**: sweeps 1 MHz to 6 GHz with `hackrf_sweep` and lists the strongest signals with what they probably are
- **640 built-in frequencies** in 18 groups (FM, airband, NOAA weather, marine, FRS/GMRS, MURS, CB, ham VHF/UHF and HF, satellites, public-safety interop, rail, IoT, TV, Wi-Fi, drones and FPV, cellular…), searchable, with right-click actions, plus your own list (import/export Excel or CSV)
- **Record** raw IQ (SigMF, 8-bit or float) and demodulated audio (WAV)
- **Play back** recordings (SigMF or `hackrf_transfer` `.cs8` files) with seek, loop and speed, then listen, re-tune or decode ADS-B from them
- **Sensors** on 433, 915 and 315 MHz: weather stations, thermometers, rain and wind gauges, car tire-pressure (TPMS) sensors and more
- **Wi-Fi hotspot locator**: nearby networks from their beacons with signal strength, channel and security (open networks marked), and a meter to walk to one. Detection only
- **Digital TV** (ATSC 1.0): watch free over-the-air stations inside the app; GNU Radio (radioconda) demodulates, the built-in player shows the picture. Also plays .ts recordings
- **GNU Radio menu**: opens a library of 30 ready-made HackRF flowgraphs in GNU Radio Companion
- **Auto tune**: *Snap to signal* (S) and *Jump to strongest* (J) buttons under the frequency readout
- **Utility meters** on 910–920 MHz: electric, gas and water meter readings (Itron ERT SCM, SCM+, IDM and Neptune R900, like rtlamr; unencrypted meters only)
- **Weather balloons** (radiosondes, 400–406 and 1680 MHz): position, height, temperature, track and predicted landing on the map
- **ACARS** aircraft text messages (129–137 MHz), with positions on the map
- **Phone remote**: use the app from your phone's browser on the same Wi-Fi (spectrum, tuning, audio, map), PIN-protected
- **Trunk scanner**: works like a handheld digital scanner: favorites lists of systems, sites, departments and talkgroups; Scan, Hold, Lockout, Priority, Skip, Avoid encrypted; location-based sites; follows calls with audio for P25 Phase 1 and analog systems (SmartNet, EDACS, LTR, MPT 1327, conventional FM), and shows DMR, NXDN and TETRA calls without audio; records calls, alerts, imports Uniden Sentinel favorites and RadioReference CSVs, and finds control channels by itself
- **Trunking**: P25 control channels: talkgroup activity, call log and talkgroup names (unencrypted systems; encrypted calls only show as "encrypted"; no voice yet)
- **Railroad & vehicles**: train End-of-Train / Head-of-Train telemetry, railroad channels with every defect-detector call saved as a clip, and activity (only *that* something transmitted) for PTC, toll tags and key fobs
- **Camera finder**: finds analog video transmitters and Wi-Fi cameras nearby, with a strength meter to walk to them
- **History**: scroll back through the last 10 minutes of waterfall and save a slice of the last seconds as an IQ recording; **Decode a recording** runs any saved IQ file through the decoders; **Identify** guesses what a signal is
- **Other radios**: RTL-SDR, Airspy R2/Mini and HF+, SDRplay, LimeSDR, ADALM-Pluto and bladeRF work too; tabs a radio can't handle are greyed out
- **Simulator** source so you can try everything without the radio plugged in

The app never transmits.

---

## 0. Easiest: the standalone .exe
Download **HackRF-Studio-Windows.zip** from the latest [release](https://github.com/to331/hackrf-studio/releases/latest), unzip it anywhere, and run **HackRF Studio.exe**. Nothing else to install (on a PC that has never used a HackRF, see *READ ME FIRST.txt* for the one-time USB driver step). **Help → Check for updates** installs new versions with one click.

The rest of this guide is for running from source.

### GPU edition (NVIDIA)

**HackRF Studio GPU** (`HackRF-Studio-GPU-Windows.zip` on the releases page) is the same app with NVIDIA CUDA built in. It installs next to the standard app, in its own folder with its own shortcuts, settings and updates, so you can keep both and compare them; the frequency list and recordings are shared. It moves the heavy work to the graphics card: the waterfall (which then averages every sample, for a smoother noise floor), the listening filters, the multi-channel filter bank behind trunking, ACARS, railroad, EOT and the trunk scanner, and FPV video. On start it times each job on the card and on the processor, checks the two agree, and uses the faster one; *Tools > GPU acceleration* shows the card, each job's timing, an on/off switch and *Measure again*. Without a usable NVIDIA card (GTX 900 series or newer, driver from 2023 or newer) it runs everything on the processor. From source: `conda env create -f environment-gpu.yml` and set `HACKRF_STUDIO_EDITION=gpu`.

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
3. In the **Frequencies** panel on the right, open *Broadcast FM radio*, double-click an entry, then click any station hump in the waterfall. Use LNA/VGA gain until stations stand well above the floor without the red **OVERLOAD** warning (the app lowers the gain by itself when it overloads).

**Aircraft map (ADS-B)**
1. Collapse the antenna to about **7 cm** (a quarter wave at 1090 MHz). A 1090 MHz antenna by a window works much better.
2. Open the **🗺 Map** tab and type your receiver location (decimal degrees, e.g. `41.88`, `-87.63`) → *Set*. It's optional but adds range rings and distances, and places planes faster.
3. Press **✈ Start ADS-B receiver**. The app retunes to 1090 MHz at 4 Msps and turns on the RF amp (LNA 32, VGA 40). Planes appear as they're heard; click a row to jump to it on the map.
4. The map tiles (Esri Dark/Streets/Satellite, or OpenStreetMap, from the layer switcher at top right) need an internet connection and no API key; decoding works offline.

**Ships (AIS)**: on the Map tab press **⚓ Start AIS receiver** (or double-click *Marine → AIS ship map*). The app tunes 161.9 MHz at 2 Msps and decodes both AIS channels; ships, base stations and buoys appear with name, type, flag, speed and destination. Antenna about **46 cm**, as high as you can. You need to be within roughly 20 miles of a coast, big lake or river with traffic.

**APRS**: double-click *Amateur radio: VHF/UHF → APRS (North America)* (144.390 MHz). Packets show in the Decoders tab and stations with a position go on the map.

**Decoders tab**: with *Pick automatically* on, wideband FM runs RDS, narrowband FM runs tone codes (CTCSS/DCS) and DTMF, CW runs Morse, and list entries add their own (APRS, SAME on the NOAA weather channels, Morse on VOR beacons). Tick boxes to add more. Everything decoded is logged with a time stamp; *Save log…* writes it to a text file. A SAME weather alert turns the tab red.

**Scanner tab**: pick a group of the frequency list (or *Custom range*), set how strong a signal must be (dB above the noise) and how long to wait after it stops, then **▶ Start scanning**. Channels that fit in the sample rate are checked together, so a higher sample rate (10 to 20 Msps) scans wide groups much faster. *Hold* stays, *Skip* ignores a channel for 10 s, *Lock out* ignores it until you restart. Double-click a hit to listen. You can also right-click a group or a range in the frequency list and choose *Scan*.

**Band survey tab**: choose a range (or *Everything*), a resolution and gains, then **▶ Start survey**. The radio view stops while `hackrf_sweep` sweeps the range again and again (about a second for 1 MHz to 6 GHz). You get the latest sweep, an average and a max-hold line, a waterfall of sweeps, and a table of the strongest signals with their band and the closest entry in the frequency list. Double-click a signal (in the table or the plot) to stop and listen to it.

**Drones tab → Remote ID**: press **🛸 Start Remote ID receiver** (also on the Map tab). Drones flying in the US must broadcast Remote ID: serial number, position, height, speed and the pilot's (or take-off) position. *Listen on: Auto* visits Bluetooth (one advertising channel at a time) and Wi-Fi channel 6 (2437 MHz) and 149 (5745 MHz) in turn; pick one to stay on it (DJI uses Wi-Fi beacons, most add-on modules Bluetooth). The app runs at 8 Msps on Bluetooth and 20 Msps on Wi-Fi, with LNA 32 / VGA 30 (lowered automatically if that overloads). Drones show on the map with a trail, their pilot as a yellow **P** and a dashed line between them; the table and the log list everything heard. Expect a few hundred metres of range with the stock antenna (a 2.4 GHz antenna helps a lot).

**FPV video tab**: pick a band (or *All 5.8 GHz channels* etc.), then **▶ Watch strongest** (it measures every channel and shows the strongest), double-click a channel, or type any frequency and press *Watch*. Standard (NTSC/PAL) and polarity are found automatically; there's an option for the 6.5/6.0/5.5 MHz audio subcarrier.
**📡 Auto-scan** works like a scanner: it sweeps the chosen band (*All bands* = every 900 MHz, 1.2–1.3, 2.4, 3.3 and 5.8 GHz channel) over and over, stops on any channel with a live picture and goes back to sweeping when the picture is gone. Carriers that aren't analog video (Wi-Fi, digital links) are skipped for a minute. *⏭ Next* skips the feed you're watching, *Take turns between feeds* moves on every 15 s when several are up, and *Feeds found* lists every feed with its time (double-click one to watch it). *🔍 Scan band* is still there for a one-off measurement. *📷 Snapshot* saves a PNG, *● Record video* an .avi (Motion-JPEG, plays in VLC) in the recordings folder. Use a 5.8 GHz (or 1.2 GHz…) antenna; the telescopic one is poor up there. Analog FPV video is an unencrypted broadcast; digital systems (DJI O3/O4, Walksnail, HDZero) are encrypted or proprietary and can't be watched.

**Drones tab → Signal finder**: tick the bands, press **▶ Start finder** (`hackrf_sweep` runs, the radio view pauses). Each band gets a strength bar and a best guess; the table lists every signal with its width, whether it's on all the time or in bursts, and what it probably is: analog FPV video (→ *📹 Watch video*), a digital video link (shown as a signal only), an RC control link hopping around 915 MHz or 2.4 GHz (ExpressLRS, Crossfire, FrSky…), or Wi-Fi. *🎯 Track strength* holds the HackRF on one signal with a big meter (and an optional tone whose pitch rises with strength): turn a directional antenna, or walk, until it peaks. These are guesses from the spectrum, not decodes.

**🛰 Weather satellites tab**: pictures from **Meteor-M2-4** on 137.1 MHz (the NOAA satellites were switched off in 2025). Enter your location (or set it on the Map tab) and the tab lists the next passes with their time, highest elevation and direction; orbit data comes from CelesTrak and is refreshed daily. Press **▶ Receive now** during a pass, or tick *Receive every pass automatically* and leave the app running: it starts at each pass above the chosen elevation (default 20°), follows the Doppler shift, and saves the colour picture and each channel as PNG in the recordings folder when the pass ends. Needs a 137 MHz antenna outdoors (a V-dipole: two 53 cm rods at 120°, lying flat).

**📡 LoRa / Meshtastic tab**: listens on the US 915 MHz band. Tick the Meshtastic presets to hear (*LongFast* on 906.875 MHz is the default network) or set any other LoRa channel. You get the public channel's chat, a node list (names, hardware, battery, SNR, hops) and a packet log; nodes that send their position appear on the map. Only the public default channel is readable: private channels and direct messages stay encrypted (you can enter your own channel's key). Other LoRa traffic, e.g. LoRaWAN sensors, shows as raw frames with their address and counter.

**🔔 Alerts tab**: get told (Windows pop-up and sound) when a drone appears or comes within a set distance, a plane on your watchlist (callsign or ICAO code, `*` wildcards) is heard, a plane squawks 7500/7600/7700, a plane flies low nearby, a watched ship shows up, or FPV auto-scan finds video. Alerts come from the receivers that are running; double-click one to see it on the map.

**🌡 Sensors tab**: listens on 433.92 MHz (or 915 / 315 MHz) and lists every sensor it hears: weather stations, thermometers, rain and wind gauges, pool and soil sensors, car tire-pressure (TPMS) sensors, with their readings, battery and a log. Most send every 15–60 seconds. *Show unknown signals* also lists bursts it can't name. Save the list or the log as CSV.

**🔌 Utility meters tab**: many electric, gas and water meters broadcast their reading every few seconds for drive-by reading. Press **▶ Start meter receiver**: on a HackRF the app listens to the whole 910–920 MHz band at 12.5 Msps (ERT meters hop around it; smaller radios listen around 912.6 MHz) and decodes Itron ERT **SCM**, **SCM+** and **IDM** messages and **Neptune R900** water meters, each only when its checksum is right. The table shows meter ID, type (electric / gas / water from the ERT type; R900 is water), latest reading, change since first seen, last heard, count, signal level and frequency, plus tamper, leak and backflow flags. Readings are the meter's own counter (the unit and decimal point depend on the meter). Everything is kept for the session and every reading is also written to *Meters\meters_<date>.csv* in the recordings folder (*Open log folder*). Tick *R900 readings are BCD* for Neptune meters that send decimal digits. Encrypted meters (most newer smart-grid and mesh meters) are never decoded: bursts that aren't a valid unencrypted meter message are only counted as *other 900 MHz meter traffic*. The decoders were written from rtlamr's published packet formats and tested on synthetic signals.

**🎈 Weather balloons tab**: the National Weather Service launches radiosondes twice a day (about 5–6 AM and 5–6 PM Central). *Search 400–406 MHz* finds them by themselves (Vaisala RS41 and Lockheed LMS6), or type a frequency; 1680 MHz finds the older LMS6/MK2A type. You get serial number, height, climb rate, temperature, humidity and the track on the map, plus a predicted landing spot while it comes down. Needs 8 Msps for the whole 400 MHz band; smaller radios search 402–404 MHz.

**✉ ACARS tab**: short text messages between airliners and their airlines on 129–137 MHz (the four busiest US channels by default, or all of them at 10 Msps): flight, registration, message type and text, with positions shown on the map when a message includes one. Save the log as text or CSV.

**📱 Phone remote tab**: **Turn on remote access** and open the address it shows on your phone (same Wi-Fi). You get the spectrum, tuning, presets, receivers on/off, gains and the live map, and *Listen* plays the audio on the phone. A PIN keeps others out; untick *Allow control* to let the phone only watch. Windows may ask once to allow the app through the firewall (choose *Private networks*).

**📟 Trunk scanner tab**: build favorites lists in *Systems & channels* (system > site > department > channel), or import them: *Import from Sentinel* reads your Uniden Sentinel favorites folder (Documents\Uniden\<model>\favorites_lists, or the scanner's SD card) without changing it, and offers to re-sync when the files change; RadioReference talkgroup or frequency CSVs work too. Don't know your frequencies? **Find control channels** sweeps 150–174, 450–470, 763–776, 851–869 and 935–940 MHz, works out which kind of system each control channel is, and adds them as a new system. Then press **Scan**: it watches every control channel in range of your location (GPS, the Map tab's location or one you type), follows calls to their voice channel and plays them. *Hold* stays on the talkgroup, *Lockout* skips it (for now or for good), *Priority* jumps to it, *Avoid encrypted* skips encrypted calls. Tick *Record* on a channel (or *Record every call*) to save calls as WAV files in *Scanner*, and *Alert* to get a beep and pop-up. Every call is logged with date and time in *Trunking\scanner_calls_<date>.csv*. Audio: P25 Phase 1 and analog (SmartNet/SmartZone analog, EDACS analog, LTR, MPT 1327, conventional FM). DMR, NXDN, TETRA and P25 Phase 2 calls are shown with talkgroup and radio ID but no audio (their voice codecs are patented), and encrypted calls are never decoded. The radio watches up to 20 MHz at once on a HackRF; sites further apart are taken in turns.

**📻 Trunking tab**: type your county's P25 control-channel frequency (RadioReference.com lists them) and press Start. You get the system (WACN, system, site), every talkgroup that's active with its frequency and the radio ID that keyed up, and a call log. Import talkgroup names from a CSV or a RadioReference export, or double-click to name them. Encrypted talkgroups show only as "encrypted"; the app never tries to decrypt them. Listening to the voice itself isn't in yet.

**🚂 Railroad & vehicles tab**: *End-of-Train* decodes the box on the last car (457.9375 MHz) and the locomotive's commands (452.9375 MHz): unit number, brake-pipe pressure, motion, marker light, battery. *Railroad channels* watches the AAR channels (160.215–161.565 MHz) and saves each transmission, such as a defect detector's spoken report, as a WAV clip you can play. *Activity* shows only when PTC (220 MHz), toll-tag readers (915 MHz) or key fobs (315/433 MHz) transmit: time, channel and strength. It never shows or keeps tag IDs or fob codes.

**📷 Camera finder tab**: sweeps 900 MHz, 1.2, 2.4 and 5.8 GHz for analog video transmitters and listens on 2.4 GHz Wi-Fi for devices from camera makers or sending a steady video-like stream. Pick one and *Track* it: the meter (and tone) gets stronger as you get closer. It only detects; it doesn't show encrypted video. Many cameras use Wi-Fi modes this receiver can't read, so it can miss some.

**⏪ History tab**: the waterfall of the last 10 minutes; drag the slider back to see what you missed. Click a spot from the last 30 seconds to *Save IQ* there or *Identify* it. **Tools > Decode a recording…** runs a saved IQ file through every decoder that fits it (ADS-B, AIS, ACARS, sensors, balloons, LoRa, P25, End-of-Train). **Tools > Identify the signal I'm tuned to** guesses the modulation and what the signal probably is.

**Other radios**: pick yours under *Device*. The drivers for RTL-SDR, Airspy, Airspy HF+, LimeSDR, ADALM-Pluto and bladeRF come with the app (on Windows the RTL-SDR and Airspy still need the WinUSB driver from Zadig, like the HackRF). SDRplay radios need SDRplay's own API installed first (free from sdrplay.com; its licence doesn't let us bundle it) and the SoapySDRPlay3 module. Each radio offers only the sample rates it supports; tabs it can't use at all (e.g. FPV video and Remote ID on an RTL-SDR) are greyed out, and modes that need more than it can do say so when you start them. The gain sliders set the radio's overall gain.

**🎞 Recordings tab**: everything in the recordings folder (IQ, audio, video, snapshots, weather pictures, logs) with frequency, date, length and size. Double-click an IQ recording to play it back in the app; other files open in their usual program. Rename, delete (to the Recycle Bin) and show in folder from the buttons or the right-click menu.

**📍 Your location** (Map tab, second row): *Typed in*, *Windows Location* (turn on Settings > Privacy & security > Location), a *USB / serial GPS* (pick its COM port; most use 4800 or 9600 baud), or *NMEA over the network* from a phone app that shares its GPS. With a live source the ⌂ follows you, and *Keep the map on me* pans the map along.

**🌡 Signal heat map** (Map tab, third row): enter a frequency (or *Use current*) and a width, then **● Start mapping** and walk or drive around with a live location. The app measures that signal from the live spectrum about twice a second, whatever mode is running (the frequency just has to be inside the band the radio shows), and paints coloured squares on the map, red = strongest. *Save…* writes the samples as CSV (opens in Excel) or the squares as GeoJSON (Google Earth, QGIS); *Open…* shows a saved one again.

**Frequency list**: the search box filters by name, MHz, mode or decoder. Double-click to listen (a range entry starts the scanner). Right-click for: listen, scan the range or the whole group, record audio or IQ there, add to *My frequencies*, rename/remove your own, copy the frequency or details, show the band around it in the survey, or look the signal up on the Signal Identification Wiki. *＋ Save current* stores what you're tuned to under *My frequencies* (kept in `%APPDATA%\HackRF Studio\my_frequencies.json`); *My list ▾* imports from or exports to Excel or CSV. Entries marked *View* are spectrum-only (Wi-Fi, cellular, TV). Groups such as *Railroad* (all 91 AAR channels, EOT/HOT, PTC), *Vehicles* (tire pressure, key fobs, toll tags), *Sensors*, *Video transmitters and hidden cameras*, weather balloons, ACARS, LoRa and GPS open the matching tab and start it on that frequency when you double-click them.
The same list is in `HackRF_Frequency_Database.xlsx` for browsing and filtering in Excel.

**Tools menu** (between File and Help):
- *⟲ Reset radio* (Ctrl+R, or the **⟲ Reset** button next to Start): closes and reopens the HackRF, puts the gains back to LNA 16 / VGA 20 / amp off, clears the warnings and carries on with what was running (ADS-B, AIS, Remote ID, video or auto-scan). Use it when the picture or the audio seems stuck.
- *Open the frequency database in Excel*: opens your own copy in `Documents\HackRF Studio` (app updates don't overwrite it). Add rows or change names there, save, then
- *Import frequencies from Excel or CSV…*: adds the rows that aren't in the app yet to *My frequencies*; rows the app already has are skipped, so you can import the whole database again after each edit. Columns: Frequency (MHz), Mode, Name, Notes, Bandwidth (kHz).
- *Export My frequencies to Excel or CSV…*
- *Reset layout*: puts the Controls and Frequencies panels, the tabs and the window size back where they start (handy when a panel got dragged off or closed). Nothing else changes.
- *Restore default settings…*: puts every setting (frequency, mode, sample rate, gains, volume, recordings folder, map location, decoder/scanner/survey/drone/video options, window layout) back to stock and restarts the app. My frequencies, your recordings and your copy of the database are kept. (*Reset radio* only touches the radio and the gains.)

**Recording and playback**
- *● Record IQ* saves the whole visible band as `iq_<date>_<MHz>.sigmf-data` + `.sigmf-meta` in the folder shown (default `HackRF Recordings` in your user folder). 8-bit IQ at 10 Msps is 20 MB per second, so keep captures short or lower the sample rate.
- *● Record audio* saves what you hear as a WAV.
- *Open recording…* plays a capture back in real time. You can click-tune within it, change mode, or start the ADS-B receiver if it was recorded at 1090 MHz (2/4/8 Msps). Raw `hackrf_transfer` files: pick format *ci8* and enter the rate and frequency you used.

**Keyboard**: Space = start/stop, Ctrl+R = reset the radio, M = mute, Ctrl+O = open recording, arrow keys/mouse wheel on the frequency box step by the chosen step.

## 4. Tips and limits
- **CPU**: 8–10 Msps is the sweet spot. At 16–20 Msps the spectrum is fine but audio may stutter on slower PCs.
- The HackRF has a spike at the exact centre frequency. The app keeps it just outside the channel you listen to; you'll see it in the waterfall, which is normal.
- **Protect the input**: max about −5 dBm. Keep the RF amp off near transmitters (e.g. your own walkie-talkie or a nearby broadcast tower).
- HackRF covers 1 MHz–6 GHz but is weak below ~10 MHz; shortwave/HF needs a long-wire antenna.
- Most police/fire systems are digital or trunked (P25, DMR); this app's analog modes can't decode those.
- Pagers and cell phones are left out on purpose: US law forbids intercepting them.
- Drones: Remote ID is a public broadcast meant to be received by anyone, and analog FPV video is unencrypted. Digital drone video and control links are encrypted or proprietary: the app only shows them as signals and never tries to decode them.
- In the US, listening is generally legal, but don't share or act on private conversations you overhear.

## 5. Troubleshooting
| Problem | Fix |
|---|---|
| "No HackRF found" | Re-plug, try another USB port/cable, re-run Zadig (WinUSB), close other SDR programs (SDR#, SDR++, GQRX can't share the radio). `hackrf_info` must work first. |
| "SoapySDR Python bindings are not installed" | You're not in the `hackrf-studio` environment. Use `run_windows.bat` or `conda activate hackrf-studio`. |
| No sound | Check the Windows default output device and the Volume/Mute controls; the status bar says if no audio device was found. |
| Choppy audio | Lower the sample rate (8 or 10 Msps) and FFT size. |
| Map is blank but planes are listed | No internet for map tiles, or a firewall blocks `server.arcgisonline.com`. Try the layer switcher (top right of the map). |
| No planes | Antenna length/position matters most; put it high, near a window. Check that the spectrum at 1090 MHz shows short bursts. "Strong bursts clip (fine for decoding)" near an airport is normal. Still nothing: press **⟲ Reset**. |
| No weather picture | It only works during a pass (see the pass list) and needs the satellite above ~20° and an outdoor 137 MHz antenna. "Orbit data couldn't update" means no internet to CelesTrak; the built-in copy works for a few weeks. |
| No Meshtastic nodes | Nodes announce themselves every 15 min to a few hours; leave it running. Use a 915 MHz antenna (8 cm quarter wave) and check which preset your local mesh uses (LongFast is the default). |
| GPS says no fix | USB GPS: check the COM port in Device Manager and try 9600 baud; give it a few minutes outdoors the first time. Windows Location: turn on Location and "Let desktop apps access your location" in Windows Settings. |
| Something seems stuck (no picture, no audio, frozen waterfall) | Press **⟲ Reset** (Ctrl+R). If that doesn't help, unplug the HackRF, plug it back in and press Start. |
| No ships | AIS only reaches about 20 miles from the water. Use a vertical antenna about 46 cm long, up high. |
| Band survey says hackrf_sweep wasn't found | It's in the Windows download. From source, it comes with the `hackrf` conda package (`conda install -c conda-forge hackrf`). |
| Band survey stops right away | Another program has the HackRF open (close SDR#/SDR++), or re-plug it. |
| No drones on the map | Remote ID range is short: get within a few hundred metres, use a 2.4 GHz antenna, try *Listen on* Wi-Fi channel 6 for DJI. Older drones without Remote ID (or with it switched off) can't be seen this way; the Signal finder still shows their radio links. |
| FPV picture rolls, tears or stays "No signal" | Raise the LNA/VGA gain until the carrier is well above the noise (but no OVERLOAD); make sure it's an analog transmitter; try Standard = NTSC or PAL and Polarity = Inverted. |
| Choppy FPV video | Video needs 20 Msps: close other programs; a faster PC gives more frames per second. |
| Red **OVERLOAD** | Too much signal for the HackRF's input. With *Lower the gain automatically on overload* ticked (RF gain panel) the app switches the RF amp off, then lowers LNA, then VGA until it stops; it never raises the gain, so turn it back up for weak signals. It only does this while you listen or watch video: ADS-B, AIS and Remote ID keep their gain, because a close plane or ship clipping for a moment doesn't hurt decoding. Modes that set their own gain put yours back when they stop. |
| Orange **DROPPING SAMPLES** | The PC isn't reading the HackRF fast enough. Lower the sample rate, close other programs, and plug the HackRF straight into a USB port on the PC (not a hub or front-panel port). Remote ID uses 8 Msps on Bluetooth and 20 Msps on Wi-Fi. |

## 6. Publishing an update
1. Bump `__version__` in `hackrf_studio/__init__.py` (e.g. `0.2.1`), commit and push to `main`.
2. On GitHub: **Releases → Draft a new release**, tag `v0.2.1` (create it on `main`), add notes, **Publish**.
3. GitHub Actions (`.github/workflows/release.yml`) builds the Windows .exe, runs its self-check, and attaches `HackRF-Studio-Windows.zip` to that release (about 10 minutes). Installed copies offer it under **Help → Check for updates** (and check quietly once a day).

To build the .exe locally instead: run `tools\build_exe.bat` (after `setup_windows.bat`).

## 7. For tinkerers
```
hackrf_studio/
  app.py            main window, controls, tuning logic
  engine.py         radio thread: source → recorders, ADS-B/AIS, scanner, Remote ID, FPV video, meters, spectrum,
                    demodulator → audio → decoders
  sources.py        HackRF (SoapySDR), file playback, simulator (with RDS, CTCSS, Morse, APRS, AIS, Remote ID and
                    FPV video test signals)
  dsp.py            mixer, polyphase decimators, FM/AM/SSB/CW demodulators, spectrum
  adsb.py           Mode S demodulator, CRC + 1-bit error fix, CPR position decoding, tracker
  decoders/         rds, aprs (AFSK + AX.25), ais (GMSK), same, tones (CTCSS/DCS/DTMF), morse; hub.py runs them;
                    remoteid (ASTM F3411 messages), ble (Bluetooth LE advertising), wifi (802.11 DSSS/OFDM beacons)
  drones.py         Remote ID receiver: listen plans (Bluetooth / Wi-Fi channels), routing into the drone tracker
  fpv.py            analog FPV video decoder (FM → NTSC/PAL picture) and the FPV channel tables; fpv_view.py is its tab
  dronefinder.py    drone-band sweep and signal guesses; finder_view.py + drones_view.py are the Drones tab
  rfmeter.py        channel power scan and the strength tracker (radio thread)
  avi.py            tiny Motion-JPEG .avi writer for video recordings
  scanner.py        scanner logic (runs on the radio thread); scanner_view.py is its tab
  survey.py         hackrf_sweep runner, sweep accumulator, peak finder; survey_view.py is its tab
  catalog.py        the frequency list without GUI code (used by the app, scanner and Excel builder)
  views.py          spectrum + waterfall widget
  aircraft_view.py  Leaflet map (aircraft, ships, APRS, drones) + tables
  decoders_view.py  Decoders tab
  presets_view.py   frequency list panel with right-click actions
  updater.py        GitHub Releases update check + self-install
  presets.json      built-in frequency list (edit freely)
  web/              map page + bundled Leaflet 1.9.4
packaging/          PyInstaller spec + launcher for the standalone .exe
tools/              build_exe.bat, fix_qt_dll_conflict.py, make_presets.py (writes presets.json),
                    make_frequency_xlsx.py (writes the Excel file from it), make_icons.py
tests/              self-tests (no hardware): python -m pytest tests
```
