"""What the traffic-light receiver has heard, kept for the Traffic & roadside tab, and the list of
roadside signals the app can (and can't) read."""
from __future__ import annotations

import collections
import threading
import time

from .decoders import j2735 as J

# (name, MHz, mode as in the frequency list, what you get, new in this tab?)
SIGNALS = [
    ("Smart traffic lights (SPaT / MAP)", 5915.0, "V2X",
     "Light color per direction, seconds left, intersection name", True),
    ("Emergency vehicle and bus requests to a light", 5915.0, "V2X",
     "Who asks (fire, ambulance, bus) and whether the light granted it", True),
    ("Road signs and work zone messages (V2X)", 5915.0, "V2X", "Shows that one was sent, and which kind", True),
    ("Wireless road sensors, street lights, Zigbee", 2412.5, "ZIGBEE",
     "Device and network numbers, signal, encrypted or not", True),
    ("Highway advisory radio, 1610 AM", 1.61, "AM", "Spoken traffic and road notices, near the signs that announce it",
     True),
    ("Highway advisory radio, 1620-1700 AM (scan)", 1.62, "AM", "The other channels these stations use", True),
    ("Tire pressure sensors of passing cars", 315.0, "SENSOR", "Pressure and temperature (opens Sensors)", False),
    ("Toll tag readers", 915.75, "TOLL", "Activity only, never tag IDs (opens Railroad & vehicles)", False),
    ("Train approaching: end-of-train device", 457.9375, "EOT", "Train movement near a crossing", False),
    ("Truckers, CB channel 19", 27.185, "AM", "Live talk about traffic and road conditions", False),
]

CANT = [
    ("Older emergency strobe systems (Opticom infrared)", "they flash invisible light, not radio"),
    ("GPS-type emergency preemption radios (2.4 GHz / 900 MHz)", "they hop frequencies and are private or encrypted"),
    ("Links between traffic signal cabinets", "private or encrypted radio, cable or cell modem"),
    ("Loops in the road, cameras, walk buttons", "wired; they send no radio signal"),
    ("Traffic radar and speed signs (24 GHz and up)", "far above the HackRF's 6 GHz limit"),
    ("Older DSRC car radios (5.9 GHz)", "US licenses for them ended on December 14, 2026"),
    ("Ordinary traffic lights", "most send nothing; only lights with a 5.9 GHz roadside unit broadcast"),
]


class TrafficTracker:
    """Intersections (from SPaT and MAP), priority requests, and counts of everything else.
    Cars' own safety messages are only counted."""

    def __init__(self):
        self.lock = threading.Lock()
        self.clear()

    def clear(self) -> None:
        with self.lock:
            self.crossings: dict = {}
            self.counts: collections.Counter = collections.Counter()
            self.log: collections.deque = collections.deque(maxlen=1000)
            self.version = 0
            self._logged: dict = {}

    def _crossing(self, ref: dict, t: float) -> dict:
        key = (ref.get("region"), ref["id"])
        c = self.crossings.get(key)
        if c is None:
            c = self.crossings[key] = {"key": key, "name": "", "lat": None, "lon": None, "moves": {}, "lights": [],
                                       "status": set(), "requests": {}, "first": t, "spat": None}
        c["last"] = t
        return c

    def _note(self, key, t: float, text: str, every: float = 60.0) -> None:
        if t - self._logged.get(key, -1e9) >= every:
            self._logged[key] = t
            self.log.append((t, text))

    def handle(self, ev: dict) -> None:
        m, t = ev["message"], ev["time"]
        with self.lock:
            self.version += 1
            self.counts[m["kind"]] += 1
            v = m.get("value")
            if v is None:
                if m["kind"] not in ("BSM", "PSM"):
                    self._note(m["kind"], t, f"{m['label']} ({m['kind']})")
                return
            {"SPAT": self._spat, "MAP": self._map, "SRM": self._srm, "SSM": self._ssm}[m["kind"]](v, t, ev)

    def _spat(self, v, t, ev):
        for x in v["intersections"]:
            c = self._crossing(x["id"], t)
            if not c["spat"]:
                self._note(("new", c["key"]), t, f"Traffic light found: {x.get('name') or 'intersection'} #{x['id']['id']}")
            c["name"] = x.get("name") or v.get("name") or c["name"]
            c["rssi_db"] = ev.get("rssi_db")
            now10 = J.tenths_of_hour(x, t)
            c["lights"] = []
            for s in x["states"]:
                e = s["state-time-speed"][0]
                tm = e.get("timing", {})
                c["lights"].append({"group": s["signalGroup"], "name": s.get("movementName", ""), "phase": e["eventState"],
                                    "min": J.seconds_left(tm.get("minEndTime"), now10),
                                    "max": J.seconds_left(tm.get("maxEndTime"), now10)})
            new = x["status"] - c["status"]
            c["status"], c["spat"] = x["status"], t
            for f in new & {"preemptIsActive", "signalPriorityIsActive"}:
                self._note((c["key"], f, t), t, f"{self._title(c)}: {J.STATUS_TEXT[f]}")

    def _map(self, v, t, _ev):
        for g in v.get("intersections", []):
            c = self._crossing(g["id"], t)
            c["name"] = c["name"] or g.get("name", "")
            la, lo = g["refPoint"]["lat"], g["refPoint"]["long"]
            if abs(la) <= 900000000 and abs(lo) <= 1800000000:
                c["lat"], c["lon"] = la / 1e7, lo / 1e7
            c["moves"] = J.movements(g)

    def _srm(self, v, t, _ev):
        role = J.ROLE_TEXT.get(v["requestor"].get("type", {}).get("role"), "Vehicle")
        for r in v.get("requests", []):
            q = r["request"]
            c = self._crossing(q["id"], t)
            c["requests"][q["requestID"]] = {"who": role, "answer": "canceled" if q["requestType"] == "cancel" else "asking",
                                             "time": t}
            self._note((c["key"], "srm", role), t, f"{role} asks {self._title(c)} for priority", 10.0)

    def _ssm(self, v, t, _ev):
        for s in v["status"]:
            c = self._crossing(s["id"], t)
            for p in s["sigStatus"]:
                who = p.get("requester", {})
                rid = who.get("request", -1)
                role = J.ROLE_TEXT.get(who.get("role") or who.get("typeData", {}).get("role"))
                old = c["requests"].get(rid, {})
                role = role or old.get("who", "Vehicle")
                c["requests"][rid] = {"who": role, "answer": p["status"], "time": t}
                if old.get("answer") != p["status"]:
                    self._note((c["key"], "ssm", role, p["status"]), t, f"{self._title(c)} answers {role}: {p['status']}", 5.0)

    @staticmethod
    def _title(c) -> str:
        return c["name"] or f"Intersection {c['key'][1]}"

    def snapshot(self, now: float | None = None) -> dict:
        """Lights with the time left counted down to `now`."""
        now = time.time() if now is None else now
        out = []
        with self.lock:
            for k in [k for k, c in self.crossings.items() if now - c["last"] > 3600]:
                del self.crossings[k]
            for c in self.crossings.values():
                age = now - c["spat"] if c["spat"] else None
                lights = []
                for x in c["lights"]:
                    color, words = J.LIGHT[x["phase"]]
                    left = [None if x[k] is None else max(0.0, x[k] - age) for k in ("min", "max")]
                    lights.append({"group": x["group"], "color": color, "words": words, "min": left[0], "max": left[1],
                                   "name": c["moves"].get(x["group"]) or x["name"] or f"Signal {x['group']}"})
                reqs = [r for r in c["requests"].values() if now - r["time"] < 30]
                out.append({"key": c["key"], "name": self._title(c), "lat": c["lat"], "lon": c["lon"], "age": age,
                            "live": age is not None and age < 3.0, "lights": lights, "requests": reqs,
                            "status": [J.STATUS_TEXT[s] for s in J.STATUS_TEXT if s in c["status"]],
                            "rssi_db": c.get("rssi_db"), "last": c["last"]})
            counts, log = dict(self.counts), list(self.log)
        out.sort(key=lambda c: (not c["live"], c["name"]))
        return {"crossings": out, "counts": counts, "log": log}


def time_left(light: dict) -> str:
    lo, hi = light["min"], light["max"]
    if lo is None:
        return ""
    if hi is None or hi <= lo + 0.5:
        return f"{lo:.0f} s" if hi is not None else f"at least {lo:.0f} s"
    return f"{lo:.0f} to {hi:.0f} s"
