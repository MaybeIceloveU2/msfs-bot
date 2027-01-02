"""Minimal SimConnect client for MSFS 2024 (standard library only, 64-bit Python).

Uses the SimConnect library that ships in the game folder, so no SDK is needed.
"""
import ctypes
import os
import shutil
import struct
import subprocess
import tempfile
import time
from ctypes import POINTER, byref, c_char_p, c_double, c_float, c_uint32, c_void_p

USER = 0  # the user's own aircraft
HARD = {0, 4, 15, 16, 17, 18, 19, 20, 23}      # runway surfaces: concrete, asphalt, oiled, steel mats, bitumen, brick, macadam, planks, tarmac
FLOAT64, STRING256 = 4, 9
PERIOD_SIM_FRAME, PERIOD_SECOND = 3, 4
RECV_EXCEPTION, RECV_OPEN, RECV_QUIT, RECV_SIMOBJECT_DATA = 1, 2, 3, 8
RECV_BYTYPE, RECV_FACILITY_DATA, RECV_FACILITY_DATA_END = 9, 28, 29
RECV_SWITCHES, RECV_SWITCH = 34, 35  # the cockpit's own "input events"
AIRCRAFT, GROUND_VEHICLE = 2, 5        # kinds of object, for look_around()
PRIORITY_HIGHEST, FLAG_GROUPID_IS_PRIORITY = 1, 0x10

EXCEPTIONS = {1: "ERROR", 2: "SIZE_MISMATCH", 3: "UNRECOGNIZED_ID", 4: "UNOPENED",
              5: "VERSION_MISMATCH", 7: "NAME_UNRECOGNIZED", 20: "DATA_ERROR",
              21: "INVALID_ARRAY", 25: "INVALID_DATA_TYPE", 26: "INVALID_DATA_SIZE"}


class SimConnectError(RuntimeError):
    pass


def find_dll():
    """MSFS_SIMCONNECT_DLL, then a DLL beside this file, then the running game, then Steam."""
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [os.environ.get("MSFS_SIMCONNECT_DLL"), os.path.join(here, "SimConnect.dll")]
    try:
        exe = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-Process FlightSimulator2024 -ErrorAction SilentlyContinue).Path"],
            capture_output=True, text=True, timeout=20).stdout.strip()
        if exe:
            candidates.append(os.path.join(os.path.dirname(exe), "SimConnect_internal.dll"))
    except (OSError, subprocess.TimeoutExpired):
        pass
    candidates.append(r"C:\Program Files (x86)\Steam\steamapps\common\MSFS2024\SimConnect_internal.dll")
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise SimConnectError("SimConnect DLL not found; set MSFS_SIMCONNECT_DLL to its full path")


def first_heading(heading, number):
    """Which way the first end of a runway points. At one airport (ZJIH) the game gives 291 degrees for "12": the other way."""
    return (heading + 180.0) % 360.0 if 1 <= number <= 36 and abs((heading - 10.0 * number + 180.0) % 360.0 - 180.0) > 90.0 else heading


class SimConnect:
    def __init__(self, name="msfs-bot", dll=None):
        self.dll = ctypes.WinDLL(dll or find_dll())
        self._prototypes()
        self.handle = c_void_p()
        self.connected = False
        self.quit = False
        self.app = ""
        self.errors = []
        self._defs = {}      # define id -> [(key, datatype), ...]
        self._latest = {}    # define id -> (monotonic time, {key: value})
        self._setters = {}   # simvar -> define id
        self._events = {}    # event name -> client event id
        self._facility = {}  # request id -> [records] until complete, see airport()
        self._looks = {}     # request id -> what look_around() has found so far
        self._look = None    # its definition and request ids
        self.around = {}     # kind -> [(lat, lon, speed kt, wing span ft)], complete answers only
        self._switches = {}  # name -> hash of the cockpit's own switches, see switches()
        self._switch_reply = {}  # request id -> its value, or None when the list is complete
        self._sent = {}      # packet id -> description, to explain exceptions
        self._next = 1
        hr = self.dll.SimConnect_Open(byref(self.handle), name.encode(), None, 0, None, 0)
        if hr < 0 or not self.handle:
            raise SimConnectError(f"cannot connect to the simulator (0x{hr & 0xFFFFFFFF:08X}); is it running?")
        end = time.monotonic() + 10
        while not self.connected:
            self.poll()
            if time.monotonic() > end:
                self.close()
                raise SimConnectError("the simulator did not answer within 10 s")
            time.sleep(0.02)

    def _prototypes(self):
        u, p, s = c_uint32, c_void_p, c_char_p
        for name, args in {
            "Open": [POINTER(p), s, p, u, p, u],
            "Close": [p],
            "GetNextDispatch": [p, POINTER(p), POINTER(u)],
            "GetLastSentPacketID": [p, POINTER(u)],
            "AddToDataDefinition": [p, u, s, s, u, c_float, u],
            "RequestDataOnSimObject": [p, u, u, u, u, u, u, u, u],
            "SetDataOnSimObject": [p, u, u, u, u, u, p],
            "MapClientEventToSimEvent": [p, u, s],
            "TransmitClientEvent": [p, u, u, u, u, u],
            "RequestDataOnSimObjectType": [p, u, u, u, u],
            "AddToFacilityDefinition": [p, u, s],
            "FlightSave": [p, s, s, s, u],
            "RequestFacilityData": [p, u, u, s, s],
            "EnumerateInputEvents": [p, u],
            "GetInputEvent": [p, u, ctypes.c_uint64],
            "SetInputEvent": [p, ctypes.c_uint64, u, p],
        }.items():
            fn = getattr(self.dll, "SimConnect_" + name)
            fn.argtypes, fn.restype = args, ctypes.c_long

    def _call(self, what, name, *args):
        hr = getattr(self.dll, "SimConnect_" + name)(self.handle, *args)
        if hr < 0:
            raise SimConnectError(f"{name} failed for {what}: 0x{hr & 0xFFFFFFFF:08X}")
        pid = c_uint32()
        self.dll.SimConnect_GetLastSentPacketID(self.handle, byref(pid))
        self._sent[pid.value] = what
        if len(self._sent) > 4000:
            for key in list(self._sent)[:2000]:
                del self._sent[key]

    def _new_id(self):
        self._next += 1
        return self._next

    def subscribe(self, variables, period=PERIOD_SIM_FRAME):
        """variables: {key: (simvar, units)}; units None means a string. Returns an id for read()."""
        did = self._new_id()
        layout = []
        for key, (var, units) in variables.items():
            kind = STRING256 if units is None else FLOAT64
            self._call(var, "AddToDataDefinition", did, var.encode(),
                       units.encode() if units else None, kind, 0.0, 0xFFFFFFFF)
            layout.append((key, kind))
        self._defs[did] = layout
        self._call("data request", "RequestDataOnSimObject", did, did, USER, period, 0, 0, 0, 0)
        return did

    def read(self, did):
        """Latest (age in seconds, values), or (None, None) before the first sample."""
        if did not in self._latest:
            return None, None
        when, values = self._latest[did]
        return time.monotonic() - when, values

    def set(self, var, units, value):
        did = self._setters.get((var, units))
        if did is None:
            did = self._setters[(var, units)] = self._new_id()
            self._call(var, "AddToDataDefinition", did, var.encode(), units.encode(), FLOAT64, 0.0, 0xFFFFFFFF)
        self._call(f"set {var}", "SetDataOnSimObject", did, USER, 0, 0, 8, byref(c_double(value)))

    def event(self, name, value=0):
        eid = self._events.get(name)
        if eid is None:
            eid = self._events[name] = self._new_id()
            self._call(name, "MapClientEventToSimEvent", eid, name.encode())
        self._call(f"event {name}", "TransmitClientEvent", USER, eid, int(value) & 0xFFFFFFFF,
                   PRIORITY_HIGHEST, FLAG_GROUPID_IS_PRIORITY)

    def switches(self, timeout=4.0):
        """The names of this aircraft's own cockpit switches and covers. They reach what no event does,
        such as the avionics switches of the C208B."""
        if not self._switches:
            rid = self._new_id()
            self._call("switches", "EnumerateInputEvents", rid)
            self._wait_for_switch(rid, timeout)
        return set(self._switches)

    def _wait_for_switch(self, rid, timeout):
        end = time.monotonic() + timeout
        while rid not in self._switch_reply and time.monotonic() < end:
            self.poll()
            time.sleep(0.01)
        return self._switch_reply.pop(rid, None)

    def switch(self, name, timeout=2.0):
        """Where a cockpit switch stands, or None if the aircraft has none of that name."""
        if name not in self.switches():
            return None
        rid = self._new_id()
        self._call(f"read {name}", "GetInputEvent", rid, self._switches[name])
        return self._wait_for_switch(rid, timeout)

    def set_switch(self, name, value):
        if name in self.switches():
            self._call(f"set {name}", "SetInputEvent", self._switches[name], 8, byref(c_double(value)))

    def airport(self, icao, timeout=8.0):
        """The game's own airport data: {"lat", "lon", "alt", "runways": [...]}, or None. Metres, degrees true.
        A runway's lat/lon is its middle; "ends" gives number and letter, "starts" the closed-off start and
        "papi" (m from the start, degrees) or () for each end; "soft" is grass, earth, gravel, snow and what the game does not name."""
        lights = [f"{end}_{side}_VASI" for end in ("PRIMARY", "SECONDARY") for side in ("LEFT", "RIGHT")]
        records = self._facility_records(icao, timeout, (
                      "OPEN AIRPORT", "LATITUDE", "LONGITUDE", "ALTITUDE", "OPEN RUNWAY",
                      "LATITUDE", "LONGITUDE", "ALTITUDE", "HEADING", "LENGTH", "WIDTH", "SURFACE",
                      "PRIMARY_NUMBER", "PRIMARY_DESIGNATOR", "SECONDARY_NUMBER", "SECONDARY_DESIGNATOR",
                      "OPEN PRIMARY_THRESHOLD", "LENGTH", "CLOSE PRIMARY_THRESHOLD",
                      "OPEN SECONDARY_THRESHOLD", "LENGTH", "CLOSE SECONDARY_THRESHOLD",
                      *(f for name in lights for f in (f"OPEN {name}", "TYPE", "BIAS_Z", "ANGLE", f"CLOSE {name}")),
                      "CLOSE RUNWAY", "CLOSE AIRPORT"))
        found, runways = None, {}
        for record in records or ():
            unique, parent, _, body = record
            if found is None:
                found = dict(zip(("lat", "lon", "alt"), struct.unpack_from("<3d", body)), runways=[])
            elif parent in runways and len(body) >= 12:     # lights beside it: left and right of the first end, then of the other
                kind, ahead, angle = struct.unpack_from("<i2f", body)
                runways[parent]["lights"].append((runways[parent]["length"] / 2 - ahead, angle) if kind else ())
            elif parent in runways:         # a threshold of a runway we have: first primary, then secondary
                runways[parent]["starts"].append(struct.unpack_from("<f", body)[0])
            else:
                v = struct.unpack_from("<3d3f5i", body)
                r = dict(zip(("lat", "lon", "alt", "heading", "length", "width"), v), soft=v[6] not in HARD, ends=(v[7:9], v[9:11]), starts=[], lights=[])
                r["heading"] = first_heading(r["heading"], v[7])
                runways[unique] = r
                found["runways"].append(r)
        for r in runways.values():
            left_right = r.pop("lights") + [()] * 4
            r["papi"] = [left_right[0] or left_right[1], left_right[2] or left_right[3]]
        return found

    def _facility_records(self, icao, timeout, fields):
        did, request = self._new_id(), self._new_id()
        for field in fields:
            self._call(f"airport field {field}", "AddToFacilityDefinition", did, field.encode())
        self._call(f"airport {icao}", "RequestFacilityData", did, request, icao.encode(), b"")
        end = time.monotonic() + timeout
        while None not in self._facility.get(request, []):
            if time.monotonic() > end:
                return None
            self.poll()
            time.sleep(0.01)
        return self._facility.pop(request)[:-1]

    def taxiways(self, icao, timeout=8.0):
        """The game's map of an airport's ground: {"lat", "lon", "points", "holds", "paths", "parking"}, or None.
        Points are (x, y), metres east and north of lat/lon; holds are the numbers of those where one waits
        before a runway; paths (kind, point, point or parking);
        parking (x, y, kind, radius, heading, name, number, suffix)."""
        records = self._facility_records(icao, timeout, (
            "OPEN AIRPORT", "LATITUDE", "LONGITUDE",
            "OPEN TAXI_PARKING", "TYPE", "NAME", "SUFFIX", "NUMBER", "HEADING", "RADIUS", "BIAS_X", "BIAS_Z", "CLOSE TAXI_PARKING",
            "OPEN TAXI_POINT", "TYPE", "BIAS_X", "BIAS_Z", "CLOSE TAXI_POINT",
            "OPEN TAXI_PATH", "TYPE", "START", "END", "CLOSE TAXI_PATH", "CLOSE AIRPORT"))
        if not records:
            return None
        body = {kind: [r[3] for r in records if r[2] == kind] for kind in (0, 14, 15, 16)}
        lat, lon = struct.unpack_from("<2d", body[0][0])
        parking = [struct.unpack_from("<3iI4f", b) for b in body[15]]
        return dict(lat=lat, lon=lon, points=[struct.unpack_from("<2f", b, 4) for b in body[14]],
                    holds=[i for i, b in enumerate(body[14]) if struct.unpack_from("<i", b)[0] in (2, 4, 5, 6)],
                    paths=[struct.unpack_from("<3i", b) for b in body[16]],
                    parking=[(x, y, kind, radius, heading, name, number, suffix)
                             for kind, name, suffix, number, heading, radius, x, y in parking])

    def saved_state(self, timeout=6.0):
        """The game's own description of this moment, as text: it saves the flight to a temporary file,
        which is read and removed. Among much else it holds the taxi route that ATC gave. None if it fails."""
        folder = tempfile.mkdtemp(prefix="msfs-bot-")
        path = os.path.join(folder, "now")
        try:
            self._call("save", "FlightSave", path.encode("mbcs"), b"now", b"", 0)
            end, size = time.monotonic() + timeout, -1
            while time.monotonic() < end:
                self.poll()
                time.sleep(0.2)
                found = [f for f in os.listdir(folder) if f.lower().endswith(".flt")]
                if found:       # wait until it stops growing
                    now = os.path.getsize(os.path.join(folder, found[0]))
                    if now and now == size:
                        with open(os.path.join(folder, found[0]), encoding="latin-1") as f:
                            return f.read()
                    size = now
            return None
        except OSError:
            return None
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def stations(self, icao, kind, timeout=8.0):
        """The frequencies of an airport's radio, MHz. kind: 5 ground, 6 tower."""
        records = self._facility_records(icao, timeout, (
            "OPEN AIRPORT", "OPEN FREQUENCY", "TYPE", "FREQUENCY", "CLOSE FREQUENCY", "CLOSE AIRPORT"))
        found = (struct.unpack_from("<2i", r[3]) for r in records or () if len(r[3]) >= 8)
        return [hertz / 1e6 for k, hertz in found if k == kind]

    def tower(self, icao):
        return next(iter(self.stations(icao, 6)), None)

    def look_around(self, radius=3000):
        """Ask for the aircraft and vehicles near us; the answer appears in self.around while polling."""
        if self._look is None:
            did = self._new_id()
            for var, units in (("PLANE LATITUDE", "degrees"), ("PLANE LONGITUDE", "degrees"),
                               ("GROUND VELOCITY", "knots"), ("WING SPAN", "feet")):
                self._call(var, "AddToDataDefinition", did, var.encode(), units.encode(), FLOAT64, 0.0, 0xFFFFFFFF)
            self._call("TITLE", "AddToDataDefinition", did, b"TITLE", None, STRING256, 0.0, 0xFFFFFFFF)
            self._look = did, {self._new_id(): kind for kind in (AIRCRAFT, GROUND_VEHICLE)}
        did, requests = self._look
        for request, kind in requests.items():
            self._looks[request] = []
            self._call("objects nearby", "RequestDataOnSimObjectType", request, did, int(radius), kind)

    def poll(self):
        """Handle every message waiting in the queue."""
        data, size = c_void_p(), c_uint32()
        while self.dll.SimConnect_GetNextDispatch(self.handle, byref(data), byref(size)) >= 0 and data:
            raw = ctypes.string_at(data, size.value)
            kind = struct.unpack_from("<I", raw, 8)[0]
            if kind == RECV_OPEN:
                self.connected = True
                ver = struct.unpack_from("<4I", raw, 268)
                self.app = raw[12:268].split(b"\0")[0].decode("utf-8", "replace") + " " + ".".join(map(str, ver))
            elif kind == RECV_QUIT:
                self.quit = True
            elif kind == RECV_EXCEPTION:
                code, sent, _ = struct.unpack_from("<3I", raw, 12)
                self.errors.append(f"{EXCEPTIONS.get(code, code)} from {self._sent.get(sent, sent)}")
            elif kind == RECV_SIMOBJECT_DATA:
                did = struct.unpack_from("<3I", raw, 12)[2]
                self._store(did, raw)
            elif kind == RECV_BYTYPE:
                request, _, _, _, entry, total = struct.unpack_from("<6I", raw, 12)
                if request in self._looks:
                    if total and len(raw) >= 72:
                        self._looks[request].append((*struct.unpack_from("<4d", raw, 40),
                                                     raw[72:].split(b"\0")[0].decode("utf-8", "replace")))
                    if entry >= total:
                        self.around[self._look[1][request]] = self._looks[request]
            elif kind == RECV_SWITCHES:
                request, count, entry, total = struct.unpack_from("<4I", raw, 12)
                for pos in range(28, 28 + 76 * count, 76):      # name[64], hash, type
                    name = raw[pos:pos + 64].split(b"\0")[0].decode("utf-8", "replace")
                    self._switches[name] = struct.unpack_from("<Q", raw, pos + 64)[0]
                if entry + 1 >= total:
                    self._switch_reply[request] = None
            elif kind == RECV_SWITCH:
                request, numeric = struct.unpack_from("<2I", raw, 12)
                self._switch_reply[request] = struct.unpack_from("<d", raw, 20)[0] if numeric == 0 else None
            elif kind == RECV_FACILITY_DATA:
                request, unique, parent, what = struct.unpack_from("<4I", raw, 12)
                self._facility.setdefault(request, []).append((unique, parent, what, raw[40:]))
            elif kind == RECV_FACILITY_DATA_END:
                self._facility.setdefault(struct.unpack_from("<I", raw, 12)[0], []).append(None)
            data = c_void_p()

    def _store(self, did, raw):
        values, pos = {}, 40
        for key, kind in self._defs.get(did, ()):
            if kind == STRING256:
                values[key] = raw[pos:pos + 256].split(b"\0")[0].decode("utf-8", "replace")
                pos += 256
            else:
                values[key] = struct.unpack_from("<d", raw, pos)[0]
                pos += 8
        self._latest[did] = (time.monotonic(), values)

    def close(self):
        if self.handle:
            self.dll.SimConnect_Close(self.handle)
            self.handle = c_void_p()
