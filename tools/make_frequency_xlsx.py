"""Rebuild HackRF_Frequency_Database.xlsx from hackrf_studio/presets.json (needs: pip install openpyxl).

Formula cells get their values when Excel opens the file."""
import json, sys
import os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.utils import get_column_letter
from hackrf_studio.dsp import MODES

data = json.load(open(os.path.join(ROOT, "hackrf_studio", "presets.json"), encoding="utf-8"))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "HackRF_Frequency_Database.xlsx")
F = "Arial"
wb = Workbook()
ws = wb.active
ws.title = "Frequencies"

MODE_TEXT = {"WFM": "Wideband FM", "NFM": "Narrowband FM", "AM": "AM", "USB": "Upper sideband (SSB)",
             "LSB": "Lower sideband (SSB)", "ADSB": "ADS-B decoder (aircraft map)", "VIEW": "Spectrum view only"}
headers = ["ID", "Frequency (MHz)", "Name / use", "Category", "Radio band", "Mode in app", "Mode (description)",
           "Channel bandwidth (kHz)", "Sample rate (Msps)", "1/4-wave antenna (cm)", "Notes", "Category notes"]
ws.append(headers)
r = 1
for c in data["categories"]:
    for it in c["items"]:
        mhz, mode, name, note = it[:4]
        extra = it[4] if len(it) > 4 else {}
        bw = extra.get("bw")
        if bw is None and mode in MODES:
            bw = MODES[mode][1]
        rate = extra.get("rate")
        if mode == "ADSB":
            rate = 4e6
        r += 1
        ws.append([
            r - 1, mhz, name, c["name"],
            f'=IF(B{r}<3,"MF",IF(B{r}<30,"HF",IF(B{r}<300,"VHF",IF(B{r}<3000,"UHF","SHF"))))',
            mode, MODE_TEXT[mode],
            None if bw is None else bw / 1000,
            None if rate is None else rate / 1e6,
            f"=ROUND(7494.8/B{r},1)",
            note or None, c.get("note") or None,
        ])
last = r

font = Font(name=F, size=10)
hfont = Font(name=F, size=10, bold=True, color="FFFFFF")
for row in ws.iter_rows(min_row=1, max_row=last):
    for cell in row:
        cell.font = hfont if cell.row == 1 else font
        cell.alignment = Alignment(vertical="center", wrap_text=cell.column in (3, 11, 12) and cell.row > 1)
for row in range(2, last + 1):
    ws.cell(row, 2).number_format = "0.000###"
    ws.cell(row, 8).number_format = "0.##"
    ws.cell(row, 9).number_format = "0.##"
    ws.cell(row, 10).number_format = "0.0"
widths = [6, 14, 40, 30, 10, 11, 26, 13, 12, 13, 40, 40]
for i, w in enumerate(widths, 1):
    ws.column_dimensions[get_column_letter(i)].width = w
ws.row_dimensions[1].height = 30
for cell in ws[1]:
    cell.alignment = Alignment(vertical="center", wrap_text=True)
tab = Table(displayName="Frequencies", ref=f"A1:L{last}")
tab.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
ws.add_table(tab)
ws.freeze_panes = "C2"

# ---- Summary sheet --------------------------------------------------------------
ss = wb.create_sheet("Summary")
ss.append(["Category", "Entries", "Lowest (MHz)", "Highest (MHz)"])
cats = [c["name"] for c in data["categories"]]
for i, name in enumerate(cats, start=2):
    ss.append([name, f'=COUNTIF(Frequencies!$D$2:$D${last},A{i})',
               f'=_xlfn.MINIFS(Frequencies!$B$2:$B${last},Frequencies!$D$2:$D${last},A{i})',
               f'=_xlfn.MAXIFS(Frequencies!$B$2:$B${last},Frequencies!$D$2:$D${last},A{i})'])
tot = len(cats) + 2
ss.append(["Total", f"=SUM(B2:B{tot-1})", f"=MIN(Frequencies!$B$2:$B${last})", f"=MAX(Frequencies!$B$2:$B${last})"])
ss.append([])
ss.append(["By radio band", "Entries"])
band_hdr = tot + 2
for j, b in enumerate(["MF", "HF", "VHF", "UHF", "SHF"]):
    rr = band_hdr + 1 + j
    ss.append([b, f'=COUNTIF(Frequencies!$E$2:$E${last},A{rr})'])
ss.append([])
ss.append(["By mode", "Entries"])
mode_hdr = band_hdr + 7
for j, m in enumerate(["WFM", "NFM", "AM", "USB", "LSB", "ADSB", "VIEW"]):
    rr = mode_hdr + 1 + j
    ss.append([m, f'=COUNTIF(Frequencies!$F$2:$F${last},A{rr})'])
for row in ss.iter_rows():
    for cell in row:
        cell.font = font
for rr in (1, band_hdr, mode_hdr):
    for cell in ss[rr]:
        cell.font = Font(name=F, size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
for cell in ss[tot]:
    cell.font = Font(name=F, size=10, bold=True)
    cell.border = Border(top=Side(style="thin"))
for rr in range(2, tot + 1):
    ss.cell(rr, 3).number_format = "0.000###"
    ss.cell(rr, 4).number_format = "0.000###"
ss.column_dimensions["A"].width = 38
for col in "BCD":
    ss.column_dimensions[col].width = 15

# ---- About sheet ----------------------------------------------------------------
ab = wb.create_sheet("About")
lines = [
    ("HackRF frequency database", True),
    ("Same list as the Frequencies panel in HackRF Studio (hackrf_studio/presets.json). US-focused.", False),
    ("", False),
    ("Columns", True),
    ("Frequency (MHz): centre frequency to tune. Radio band and 1/4-wave antenna are formulas from it.", False),
    ("Mode in app: WFM, NFM, AM, USB, LSB; ADSB opens the aircraft map; VIEW is spectrum/waterfall only.", False),
    ("Channel bandwidth (kHz): the app's listening filter for that entry (the mode's default unless noted).", False),
    ("Sample rate (Msps): only for entries that need a specific span (e.g. Wi-Fi at 20 Msps, ADS-B at 4 Msps).", False),
    ("1/4-wave antenna (cm): length of a simple quarter-wave whip (7494.8 / MHz), handy for the telescopic antenna.", False),
    ("", False),
    ("Adding your own", True),
    ("Type a new row directly under the table; Excel extends it and fills the formula columns. Example: "
     "162.55 | NOAA Weather Radio WX1 | Weather | (formula) | NFM | Narrowband FM | 12.5", False),
    ("", False),
    ("Caveats", True),
    ("Tower, approach, repeater, police and fire frequencies are local; look yours up (e.g. RadioReference).", False),
    ("Many public-safety systems are digital or trunked; the app's analog modes can't decode them.", False),
    ("Satellite frequencies (Meteor-M, ISS) change over time; check before relying on them.", False),
    ("HackRF covers 1 MHz to 6 GHz; below ~10 MHz it needs a long-wire antenna and is weak.", False),
    ("Receive only. In the US, don't share or act on private communications you overhear.", False),
]
for text, bold in lines:
    ab.append([text])
    ab.cell(ab.max_row, 1).font = Font(name=F, size=12 if ab.max_row == 1 else 10, bold=bold)
ab.column_dimensions["A"].width = 120
wb.move_sheet("About", offset=-2)
wb.active = 1
wb.save(OUT)
print("rows", last - 1)
