"""Traffic messages from the roadside: SAE J2735 (UPER) inside IEEE 1609.2 / 1609.3 packets.

Smart traffic lights broadcast, unencrypted and meant for every car around:

* SPaT  what each signal head shows now and when it changes,
* MAP   the intersection's lanes and which signal head controls which movement,
* SRM   a fire truck, ambulance or bus asking a light for priority or preemption,
* SSM   the light's answer to those requests.

These four are decoded from a small schema below (names and ranges as in the public
ISO/TS 19091 module, which J2735 shares).  Other message types are only named: in
particular a car's Basic Safety Message is counted, never decoded, so nobody is tracked.
Messages are digitally signed; the signature is not checked here.

The encoder only makes test signals and the simulator's signals; the app never transmits.
"""
from __future__ import annotations

import math

MESSAGES = {
    18: ("MAP", "Intersection map"), 19: ("SPAT", "Traffic light state"), 20: ("BSM", "Car safety message"),
    21: ("CSR", "Common safety request"), 22: ("EVA", "Emergency vehicle alert"),
    23: ("ICA", "Intersection collision warning"), 24: ("NMEA", "GPS corrections (NMEA)"),
    25: ("PDM", "Probe data management"), 26: ("PVD", "Probe vehicle data"), 27: ("RSA", "Roadside alert"),
    28: ("RTCM", "GPS corrections (RTCM)"), 29: ("SRM", "Signal priority request"),
    30: ("SSM", "Signal priority answer"), 31: ("TIM", "Traveler information"),
    32: ("PSM", "Pedestrian / road worker safety message"),
}


# ======================================================================================
# Unaligned PER bits
# ======================================================================================
class PerError(ValueError):
    pass


class _Reader:
    def __init__(self, data: bytes):
        self.v = int.from_bytes(data, "big")
        self.n = len(data) * 8
        self.p = 0

    def bits(self, k: int) -> int:
        if k < 0 or self.p + k > self.n:
            raise PerError("message ends early")
        self.p += k
        return (self.v >> (self.n - self.p)) & ((1 << k) - 1)

    def length(self) -> int:
        """General length determinant (up to 16383; fragmentation isn't used by these messages)."""
        if not self.bits(1):
            return self.bits(7)
        if self.bits(1):
            raise PerError("fragmented length")
        return self.bits(14)

    def small(self) -> int:
        """Normally small number (number of extension additions - 1)."""
        if self.bits(1):
            raise PerError("too many extensions")
        return self.bits(6)


class _Writer:
    def __init__(self):
        self.v = 0
        self.n = 0

    def bits(self, x: int, k: int) -> None:
        if not 0 <= x < (1 << k):
            raise PerError(f"{x} doesn't fit in {k} bits")
        self.v = (self.v << k) | x
        self.n += k

    def length(self, x: int) -> None:
        if x < 128:
            self.bits(x, 8)
        else:
            self.bits(0x8000 | x, 16)

    def bytes(self) -> bytes:
        pad = -self.n % 8
        return (self.v << pad).to_bytes((self.n + pad) // 8, "big")


# ======================================================================================
# Schema types: each has read(r) and write(w, value)
# ======================================================================================
class Int:
    def __init__(self, lo, hi):
        self.lo, self.hi, self.k = lo, hi, (hi - lo).bit_length()

    def read(self, r):
        v = self.lo + r.bits(self.k)
        if v > self.hi:
            raise PerError("value out of range")
        return v

    def write(self, w, v):
        w.bits(int(v) - self.lo, self.k)


class Bool:
    def read(self, r):
        return bool(r.bits(1))

    def write(self, w, v):
        w.bits(int(bool(v)), 1)


class Enum:
    """names in order; ext: the type has an extension marker."""

    def __init__(self, names, ext=False):
        self.names, self.ext = names.split() if isinstance(names, str) else list(names), ext
        self.k = (len(self.names) - 1).bit_length()

    def read(self, r):
        if self.ext and r.bits(1):
            return f"ext{r.small()}"
        i = r.bits(self.k)
        if i >= len(self.names):
            raise PerError("unknown enumeration value")
        return self.names[i]

    def write(self, w, v):
        if self.ext:
            w.bits(0, 1)
        w.bits(self.names.index(v), self.k)


class Bits:
    """BIT STRING as the set of names of the bits that are on (fixed size, optionally extensible)."""

    def __init__(self, size, names="", ext=False):
        self.size, self.ext = size, ext
        self.names = names.split() + [f"bit{i}" for i in range(len(names.split()), size)]

    def read(self, r):
        n = r.length() if self.ext and r.bits(1) else self.size
        v = r.bits(n)
        return {self.names[i] if i < self.size else f"bit{i}" for i in range(n) if v >> (n - 1 - i) & 1}

    def write(self, w, v):
        if self.ext:
            w.bits(0, 1)
        w.bits(sum(1 << (self.size - 1 - self.names.index(b)) for b in v), self.size)


class Octets:
    def __init__(self, n):
        self.n = n

    def read(self, r):
        return r.bits(8 * self.n).to_bytes(self.n, "big")

    def write(self, w, v):
        w.bits(int.from_bytes(v, "big"), 8 * self.n)


class Text:
    """IA5String with a size range."""

    def __init__(self, lo, hi):
        self.size = Int(lo, hi)

    def read(self, r):
        return "".join(chr(r.bits(7)) for _ in range(self.size.read(r)))

    def write(self, w, v):
        self.size.write(w, len(v))
        for c in v:
            w.bits(ord(c), 7)


class ListOf:
    def __init__(self, item, lo, hi):
        self.item, self.size = item, Int(lo, hi)

    def read(self, r):
        return [self.item.read(r) for _ in range(self.size.read(r))]

    def write(self, w, v):
        self.size.write(w, len(v))
        for x in v:
            self.item.write(w, x)


class Open:
    """An open type: kept as bytes."""

    def read(self, r):
        return r.bits(8 * (n := r.length())).to_bytes(n, "big")

    def write(self, w, v):
        w.length(len(v))
        w.bits(int.from_bytes(v, "big"), 8 * len(v))


class Seq:
    """fields: (name, type); a trailing '?' on the name marks it OPTIONAL."""

    def __init__(self, *fields, ext=True):
        self.fields = [(n.rstrip("?"), n.endswith("?"), t) for n, t in fields]
        self.ext = ext

    def read(self, r):
        more = self.ext and r.bits(1)
        present = [bool(r.bits(1)) if opt else True for _n, opt, _t in self.fields]
        out = {n: t.read(r) for (n, _o, t), on in zip(self.fields, present) if on}
        if more:                              # additions from a newer version of the standard: skipped
            flags = [r.bits(1) for _ in range(r.small() + 1)]
            for f in flags:
                if f:
                    r.bits(8 * r.length())
        return out

    def write(self, w, v):
        unknown = set(v) - {n for n, _o, _t in self.fields}
        if unknown:
            raise PerError(f"unknown fields {unknown}")
        if self.ext:
            w.bits(0, 1)
        for n, opt, _t in self.fields:
            if opt:
                w.bits(int(n in v), 1)
        for n, _o, t in self.fields:
            if n in v:
                t.write(w, v[n])


class Choice:
    """Value: (name, value)."""

    def __init__(self, *alts, ext=False):
        self.alts, self.ext = alts, ext
        self.k = (len(alts) - 1).bit_length()

    def read(self, r):
        if self.ext and r.bits(1):
            i = r.small()
            return f"ext{i}", r.bits(8 * r.length())
        i = r.bits(self.k)
        if i >= len(self.alts):
            raise PerError("unknown choice")
        n, t = self.alts[i]
        return n, t.read(r)

    def write(self, w, v):
        i = [n for n, _t in self.alts].index(v[0])
        if self.ext:
            w.bits(0, 1)
        w.bits(i, self.k)
        self.alts[i][1].write(w, v[1])


# ======================================================================================
# The messages
# ======================================================================================
_U7, _U8, _U16 = Int(0, 127), Int(0, 255), Int(0, 65535)
_Name = Text(1, 63)
_Moy = Int(0, 527040)
_Regional = Seq(("regionId", _U8), ("regExtValue", Open()), ext=False)
_REG = ("regional?", ListOf(_Regional, 1, 4))
_RefId = Seq(("region?", _U16), ("id", _U16), ext=False)
_Lat, _Lon = Int(-900000000, 900000001), Int(-1800000000, 1800000001)
_Pos = Seq(("lat", _Lat), ("long", _Lon), ("elevation?", Int(-4096, 61439)), _REG)
_Mark = Int(0, 36001)
_Zone = Int(0, 10000)

PHASES = ("unavailable dark stop-Then-Proceed stop-And-Remain pre-Movement permissive-Movement-Allowed "
          "protected-Movement-Allowed permissive-clearance protected-clearance caution-Conflicting-Traffic")
_Assist = ListOf(Seq(("connectionID", _U8), ("queueLength?", _Zone), ("availableStorageLength?", _Zone),
                     ("waitOnStop?", Bool()), ("pedBicycleDetect?", Bool()), _REG), 1, 16)
_Timing = Seq(("startTime?", _Mark), ("minEndTime", _Mark), ("maxEndTime?", _Mark), ("likelyTime?", _Mark),
              ("confidence?", Int(0, 15)), ("nextTime?", _Mark), ext=False)
_Advice = Seq(("type", Enum("none greenwave ecoDrive transit", ext=True)), ("speed?", Int(0, 500)),
              ("confidence?", Int(0, 7)), ("distance?", _Zone), ("class?", _U8), _REG)
_Event = Seq(("eventState", Enum(PHASES)), ("timing?", _Timing), ("speeds?", ListOf(_Advice, 1, 16)), _REG)
_Movement = Seq(("movementName?", _Name), ("signalGroup", _U8), ("state-time-speed", ListOf(_Event, 1, 16)),
                ("maneuverAssistList?", _Assist), _REG)
_Status = Bits(16, "manualControlIsEnabled stopTimeIsActivated failureFlash preemptIsActive signalPriorityIsActive "
                   "fixedTimeOperation trafficDependentOperation standbyOperation failureMode off "
                   "recentMAPmessageUpdate recentChangeInMAPassignedLanesIDsUsed noValidMAPisAvailableAtThisTime "
                   "noValidSPATisAvailableAtThisTime")
SPAT = Seq(("timeStamp?", _Moy), ("name?", _Name), ("intersections", ListOf(Seq(
    ("name?", _Name), ("id", _RefId), ("revision", _U7), ("status", _Status), ("moy?", _Moy), ("timeStamp?", _U16),
    ("enabledLanes?", ListOf(_U8, 1, 16)), ("states", ListOf(_Movement, 1, 255)), ("maneuverAssistList?", _Assist),
    _REG), 1, 32)), _REG)

_Speeds = ListOf(Seq(("type", Enum(
    "unknown maxSpeedInSchoolZone maxSpeedInSchoolZoneWhenChildrenArePresent maxSpeedInConstructionZone vehicleMinSpeed "
    "vehicleMaxSpeed vehicleNightMaxSpeed truckMinSpeed truckMaxSpeed truckNightMaxSpeed vehiclesWithTrailersMinSpeed "
    "vehiclesWithTrailersMaxSpeed vehiclesWithTrailersNightMaxSpeed", ext=True)), ("speed", Int(0, 8191)), ext=False), 1, 9)
_Turns = Bits(12, "straight left right uturn leftOnRed rightOnRed laneChange noStopping yield goWithHalt caution")


def _xy(half):
    o = Int(-half, half - 1)
    return Seq(("x", o), ("y", o), ext=False)


_Delta = Choice(("xy1", _xy(512)), ("xy2", _xy(1024)), ("xy3", _xy(2048)), ("xy4", _xy(4096)), ("xy5", _xy(8192)),
                ("xy6", _xy(32768)), ("latlon", Seq(("lon", _Lon), ("lat", _Lat), ext=False)), ("regional", _Regional))
_Crown = Int(-128, 127)
_LaneData = Choice(("pathEndPointAngle", Int(-150, 150)), ("laneCrownPointCenter", _Crown), ("laneCrownPointLeft", _Crown),
                   ("laneCrownPointRight", _Crown), ("laneAngle", Int(-180, 180)), ("speedLimits", _Speeds),
                   ("regional", ListOf(_Regional, 1, 4)), ext=True)
_SegAttr = ListOf(Enum([f"attr{i}" for i in range(38)], ext=True), 1, 8)
_NodeAttr = Seq(("localNode?", ListOf(Enum([f"attr{i}" for i in range(12)], ext=True), 1, 8)), ("disabled?", _SegAttr),
                ("enabled?", _SegAttr), ("data?", ListOf(_LaneData, 1, 8)), ("dWidth?", Int(-512, 511)),
                ("dElevation?", Int(-512, 511)), _REG)
_Scale = Int(-2048, 2047)
_Offset = Choice(("small", Int(-2047, 2047)), ("large", Int(-32767, 32767)))
_Nodes = Choice(("nodes", ListOf(Seq(("delta", _Delta), ("attributes?", _NodeAttr)), 2, 63)),
                ("computed", Seq(("referenceLaneId", _U8), ("offsetXaxis", _Offset), ("offsetYaxis", _Offset),
                                 ("rotateXY?", Int(0, 28800)), ("scaleXaxis?", _Scale), ("scaleYaxis?", _Scale), _REG)),
                ext=True)
_LaneType = Choice(("vehicle", Bits(8, ext=True)), ("crosswalk", Bits(16)), ("bikeLane", Bits(16)), ("sidewalk", Bits(16)),
                   ("median", Bits(16)), ("striping", Bits(16)), ("trackedVehicle", Bits(16)), ("parking", Bits(16)), ext=True)
_Connection = Seq(("connectingLane", Seq(("lane", _U8), ("maneuver?", _Turns), ext=False)), ("remoteIntersection?", _RefId),
                  ("signalGroup?", _U8), ("userClass?", _U8), ("connectionID?", _U8), ext=False)
_Lane = Seq(("laneID", _U8), ("name?", _Name), ("ingressApproach?", Int(0, 15)), ("egressApproach?", Int(0, 15)),
            ("laneAttributes", Seq(("directionalUse", Bits(2, "ingressPath egressPath")), ("sharedWith", Bits(10)),
                                   ("laneType", _LaneType), ("regional?", _Regional), ext=False)),
            ("maneuvers?", _Turns), ("nodeList", _Nodes), ("connectsTo?", ListOf(_Connection, 1, 16)),
            ("overlays?", ListOf(_U8, 1, 5)), _REG)
_Geometry = Seq(("name?", _Name), ("id", _RefId), ("revision", _U7), ("refPoint", _Pos), ("laneWidth?", Int(0, 32767)),
                ("speedLimits?", _Speeds), ("laneSet", ListOf(_Lane, 1, 255)),
                ("preemptPriorityData?", ListOf(Seq(("zone", _Regional)), 1, 32)), _REG)


class _MapData(Seq):
    """MAP: reads as far as the intersections; road segments and restriction lists after them are left alone."""

    def __init__(self):
        super().__init__(("timeStamp?", _Moy), ("msgIssueRevision", _U7),
                         ("layerType?", Enum([f"layer{i}" for i in range(8)], ext=True)), ("layerID?", Int(0, 100)),
                         ("intersections?", ListOf(_Geometry, 1, 32)), ("roadSegments?", None), ("dataParameters?", None),
                         ("restrictionList?", None), _REG)

    def read(self, r):
        r.bits(1)
        present = [bool(r.bits(1)) if opt else True for _n, opt, _t in self.fields]
        return {n: t.read(r) for (n, _o, t), on in list(zip(self.fields, present))[:5] if on}


MAP = _MapData()

ROLES = ("basicVehicle publicTransport specialTransport dangerousGoods roadWork roadRescue emergency safetyCar "
         "none-unknown truck motorcycle roadSideSource police fire ambulance dot transit slowMoving stopNgo cyclist "
         "pedestrian nonMotorized military")
_Access = Choice(("lane", _U8), ("approach", Int(0, 15)), ("connection", _U8), ext=True)
_VehId = Choice(("entityID", Octets(4)), ("stationID", Int(0, 4294967295)))
# iso3883 is 0..100 in J2735 (the ISO module widens it to 0..255)
_ReqType = Seq(("role", Enum(ROLES, ext=True)), ("subrole?", Int(0, 15)), ("request?", Int(0, 15)), ("iso3883?", Int(0, 100)),
               ("hpmsType?", Enum([f"hpms{i}" for i in range(16)], ext=True)), ("regional?", _Regional))
SRM = Seq(("timeStamp?", _Moy), ("second", _U16), ("sequenceNumber?", _U7), ("requests?", ListOf(Seq(
    ("request", Seq(("id", _RefId), ("requestID", _U8),
                    ("requestType", Enum("reserved request update cancel", ext=True)),
                    ("inBoundLane", _Access), ("outBoundLane?", _Access), _REG)),
    ("minute?", _Moy), ("second?", _U16), ("duration?", _U16), _REG), 1, 32)),
    ("requestor", Seq(("id", _VehId), ("type?", _ReqType),
                      ("position?", Seq(("position", _Pos), ("heading?", Int(0, 28800)),
                                        ("speed?", Seq(("transmisson", Int(0, 7)), ("speed", Int(0, 8191)), ext=False)))),
                      ("name?", _Name), ("routeName?", _Name), ("transitStatus?", Bits(8)), ("transitOccupancy?", Int(0, 7)),
                      ("transitSchedule?", Int(-122, 121)), _REG)), _REG)
ANSWERS = "unknown requested processing watchOtherTraffic granted rejected maxPresence reserviceLocked"
SSM = Seq(("timeStamp?", _Moy), ("second", _U16), ("sequenceNumber?", _U7), ("status", ListOf(Seq(
    ("sequenceNumber", _U7), ("id", _RefId), ("sigStatus", ListOf(Seq(
        ("requester?", Seq(("id", _VehId), ("request", _U8), ("sequenceNumber", _U7), ("role?", Enum(ROLES, ext=True)),
                           ("typeData?", _ReqType))),
        ("inboundOn", _Access), ("outboundOn?", _Access), ("minute?", _Moy), ("second?", _U16), ("duration?", _U16),
        ("status", Enum(ANSWERS, ext=True)), _REG), 1, 32)), _REG), 1, 32)), _REG)

SCHEMAS = {18: MAP, 19: SPAT, 29: SRM, 30: SSM}


def encode(msg_id: int, value: dict) -> bytes:
    """MessageFrame bytes (tests and simulator only)."""
    w = _Writer()
    SCHEMAS[msg_id].write(w, value)
    body = w.bytes()
    f = _Writer()
    f.bits(msg_id, 16)
    f.length(len(body))
    return f.bytes() + body


def decode_frame(data: bytes) -> dict | None:
    """MessageFrame -> {"id", "kind", "label", "size", "value"?}; None if it isn't one.
    `value` is there for SPaT, MAP, SRM and SSM; `error` says why one of those didn't decode."""
    r = _Reader(data)
    try:
        mid = r.bits(16)
        n = r.length()
    except PerError:
        return None
    if mid not in MESSAGES or n == 0 or r.p // 8 + n > len(data):
        return None
    out = {"id": mid, "kind": MESSAGES[mid][0], "label": MESSAGES[mid][1], "size": n}
    if mid in SCHEMAS:
        try:
            out["value"] = SCHEMAS[mid].read(_Reader(data[r.p // 8:r.p // 8 + n]))
        except PerError as e:
            out["error"] = str(e)
    return out


def wrap_unsecured(frame: bytes, psid: int = 0x82) -> bytes:
    """WSMP header + unsigned 1609.2 data around a MessageFrame (tests and simulator only)."""
    sec = b"\x03\x80" + _coer_len(len(frame)) + frame
    p = bytes([psid]) if psid < 0x80 else (0x8000 | (psid - 0x80)).to_bytes(2, "big")
    n = len(sec)
    return b"\x03\x00" + p + (bytes([n]) if n < 128 else (0x8000 | n).to_bytes(2, "big")) + sec


def _coer_len(n: int) -> bytes:
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def find_messages(payload: bytes) -> list[dict]:
    """The J2735 messages in a radio payload, whatever headers come first: IEEE 1609.2 wraps the
    message as version 3, content 'unsecuredData', length, bytes (also inside signed data)."""
    out, i = [], 0
    while (i := payload.find(b"\x03\x80", i)) >= 0:
        i += 2
        if i >= len(payload):
            break
        n, j = payload[i], i + 1
        if n & 0x80:
            k = n & 0x7F
            if not 1 <= k <= 2 or j + k > len(payload):
                continue
            n, j = int.from_bytes(payload[j:j + k], "big"), j + k
        if j + n > len(payload):
            continue
        m = decode_frame(payload[j:j + n])
        if m is not None:
            out.append(m)
            i = j + n
    return out


# ======================================================================================
# Plain-language helpers
# ======================================================================================
LIGHT = {   # phase -> (colour, words)
    "unavailable": ("unknown", "unknown"), "dark": ("off", "dark"),
    "stop-Then-Proceed": ("red", "flashing red"), "stop-And-Remain": ("red", "red"),
    "pre-Movement": ("yellow", "red + yellow"), "permissive-Movement-Allowed": ("green", "green (yield)"),
    "protected-Movement-Allowed": ("green", "green"), "permissive-clearance": ("yellow", "yellow (yield)"),
    "protected-clearance": ("yellow", "yellow"), "caution-Conflicting-Traffic": ("yellow", "flashing yellow"),
}
ROLE_TEXT = {"fire": "Fire truck", "police": "Police", "ambulance": "Ambulance", "emergency": "Emergency vehicle",
             "transit": "Bus / transit", "publicTransport": "Bus / transit", "roadWork": "Road works",
             "roadRescue": "Road rescue", "truck": "Truck", "dot": "Highway department", "basicVehicle": "Vehicle"}
STATUS_TEXT = {"preemptIsActive": "emergency preemption active", "signalPriorityIsActive": "bus/transit priority active",
               "failureFlash": "flashing (fault)", "failureMode": "fault", "manualControlIsEnabled": "manual control",
               "stopTimeIsActivated": "timer stopped", "off": "signals off"}


def tenths_of_hour(intersection: dict, wall: float) -> float:
    """'Now' in tenths of a second past the UTC hour: from the intersection's own clock if it
    sends one, else from the PC's clock."""
    if "moy" in intersection and intersection.get("timeStamp", 65535) < 61000:
        return (intersection["moy"] % 60) * 600 + intersection["timeStamp"] / 100.0
    return (wall % 3600.0) * 10.0


def seconds_left(mark: int | None, now_tenths: float) -> float | None:
    """TimeMark -> seconds from now (None = not known)."""
    if mark is None or mark >= 36000:
        return None
    d = (mark - now_tenths + 18000) % 36000 - 18000        # may cross the top of the hour
    return max(0.0, d / 10.0)


COMPASS = ("Northbound", "Northeastbound", "Eastbound", "Southeastbound", "Southbound", "Southwestbound", "Westbound",
           "Northwestbound")


def _lane_heading(lane: dict) -> float | None:
    """Direction of travel (degrees) of a lane into the intersection.  Its nodes start at the stop
    line and lead away from it, each an offset from the one before."""
    kind, nodes = lane["nodeList"]
    if kind != "nodes":
        return None
    for nd in nodes[1:]:
        k, d = nd["delta"]
        if k.startswith("xy") and (d["x"] or d["y"]):
            return math.degrees(math.atan2(-d["x"], -d["y"])) % 360
    return None


def movements(geometry: dict) -> dict[int, str]:
    """Signal group -> words such as 'Northbound left, straight' from a MAP intersection."""
    found: dict[int, dict] = {}
    for lane in geometry.get("laneSet", []):
        walk = lane["laneAttributes"]["laneType"][0] in ("crosswalk", "sidewalk")
        head = _lane_heading(lane)
        for c in lane.get("connectsTo", []):
            if "signalGroup" not in c:
                continue
            g = found.setdefault(c["signalGroup"], {})
            where = "Crosswalk" if walk else COMPASS[round(head / 45.0) % 8] if head is not None else f"Lane {lane['laneID']}"
            turns = g.setdefault(where, set())
            if not walk:
                turns |= c["connectingLane"].get("maneuver", set()) & {"left", "straight", "right", "uturn"}
    order = {"left": 0, "straight": 1, "right": 2, "uturn": 3}
    return {sg: "; ".join((w + " " + ", ".join(sorted(t, key=order.get)).replace("uturn", "U-turn")).strip()
                          for w, t in sorted(g.items())) for sg, g in found.items()}
