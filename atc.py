"""The radio: hear what the simulator's ATC wants, answer from its menu, and tell the pilot.

Two sources. The simulator publishes clearances, the assigned altitude and the runway as variables; those
are exact. What is said is only drawn on the screen, so it is read from there, and an instruction from the
screen is obeyed only if it carries our own callsign.
"""
import difflib
import math
import re
from dataclasses import dataclass

from pilot import wrap

VARS = {
    "lat": ("PLANE LATITUDE", "degrees"), "lon": ("PLANE LONGITUDE", "degrees"), "alt": ("PLANE ALTITUDE", "feet"),
    "magvar": ("MAGVAR", "degrees"),
    "towered": ("ATC AIRPORT IS TOWERED", "bool"),
    "cleared_takeoff": ("ATC CLEARED TAKEOFF", "bool"), "cleared_landing": ("ATC CLEARED LANDING", "bool"),
    "altitude": ("ATC ASSIGNED ALTITUDE", "feet"),
    "selected": ("ATC RUNWAY SELECTED", "bool"),
    "rw_hdg": ("ATC RUNWAY HEADING DEGREES TRUE", "degrees"),
    "rw_len": ("ATC RUNWAY LENGTH", "meters"), "rw_width": ("ATC RUNWAY WIDTH", "meters"),
    "rw_x": ("ATC RUNWAY RELATIVE POSITION X", "meters"),       # + = right of the centreline
    "rw_y": ("ATC RUNWAY RELATIVE POSITION Y", "meters"),       # height of the wheels
    "rw_z": ("ATC RUNWAY RELATIVE POSITION Z", "meters"),       # from the middle, + = towards the far end
    "td_z": ("ATC RUNWAY TDPOINT RELATIVE POSITION Z", "meters"),
    "frequency": ("COM ACTIVE FREQUENCY:1", "MHz"),
    "callsign": ("ATC ID", None), "airline": ("ATC AIRLINE", None), "flight": ("ATC FLIGHT NUMBER", None),
    "takeoff_rw": ("ATC DESIGNATED RUNWAY TAKEOFF", None), "landing_rw": ("ATC DESIGNATED RUNWAY LANDING", None),
    "station": ("COM ACTIVE FREQ IDENT:1", None), "station_type": ("COM ACTIVE FREQ TYPE:1", None),
}

SPOKEN = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", (
    "ALFA BRAVO CHARLIE DELTA ECHO FOXTROT GOLF HOTEL INDIA JULIETT KILO LIMA MIKE NOVEMBER OSCAR PAPA QUEBEC "
    "ROMEO SIERRA TANGO UNIFORM VICTOR WHISKEY XRAY YANKEE ZULU ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINER"
).split()))

RADIO_WORDS = re.compile(r"\b(cleared|clearance|runway|tower|ground|approach|departure|center|centre|contact|"
                         r"maintain|climb|descend|heading|go around|hold|traffic|squawk|wind|acknowledge|"
                         r"downwind|landing|take-?off|report|roger|wilco|frequency|altimeter)\b", re.I)
OPTION = re.compile(r"^\W*(\d)\s*[-\u2013\u2014.:]\s*(.+)$")       # "1 - Acknowledge Taxi Clearance"
ACKNOWLEDGE = re.compile(r"acknowledge|read ?back|\bwilco\b|\broger\b", re.I)
# What to ask for, if the game offers it: before the take-off, and near the destination.
ASK_TAKEOFF = re.compile(r"request.*take-?off|ready for (?:take-?off|departure)", re.I)
ASK_PARKING = re.compile(r"request taxi.*parking", re.I)
TUNE_GROUND = re.compile(r"tune\b.*\bground\b", re.I)
ASK_LANDING = re.compile(r"full.?stop|request.*land(?:ing)?\b", re.I)


@dataclass
class Runway:
    lat: float          # where the runway starts, on its centreline
    lon: float
    heading: float      # true
    alt: float          # what the altimeter shows with the wheels on it, ft
    length: float       # m
    aim: float          # touchdown zone, m from the start


def runway_from(v):
    """The runway ATC has selected, or None."""
    if not v or not v["selected"] or v["rw_len"] < 200:
        return None
    back, right = v["rw_z"] + v["rw_len"] / 2, v["rw_x"]
    h = math.radians(v["rw_hdg"])
    north = -(back * math.cos(h) - right * math.sin(h))
    east = -(back * math.sin(h) + right * math.cos(h))
    aim = v["rw_z"] - v["td_z"] + v["rw_len"] / 2
    if not 50 < aim < 0.6 * v["rw_len"]:
        aim = min(300.0, 0.25 * v["rw_len"])
    return Runway(lat=v["lat"] + north / 111132.0,
                  lon=v["lon"] + east / (111320.0 * math.cos(math.radians(v["lat"]))),
                  heading=v["rw_hdg"] % 360, alt=v["alt"] - v["rw_y"] / 0.3048, length=v["rw_len"], aim=aim)


def squeeze(text):
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def names_for(v):
    """The ways ATC may address us, squeezed to letters and digits."""
    tail = squeeze(v.get("callsign", ""))
    names = {tail} if len(tail) > 2 else set()
    if len(tail) > 3:
        names.add("".join(SPOKEN[c] for c in tail[-3:]))
        names.add(tail[-3:])
    if v.get("airline") and v.get("flight"):
        names.add(squeeze(v["airline"] + v["flight"]))
    return names


def paragraphs(lines, gap=0.0):
    """Join text lines that stand under each other. gap: the most between two lines, if known."""
    groups = []
    for line in sorted(lines, key=lambda l: (l["y"], l["x"])):
        for g in groups:
            last = g[-1]
            if 0 <= line["y"] - last["y"] < (gap or 3 * max(last["h"], 10)) and line["x"] < last["r"] and line["r"] > last["x"]:
                g.append(line)
                break
        else:
            groups.append([line])
    return [" ".join(l["text"] for l in g) for g in groups]


def radio_window(lines):
    """(messages, {number: answer}) from the text lines of the game's radio window; None if it is not shown."""
    inside = sorted((l for l in lines if l.get("radio")), key=lambda l: l["y"])
    if not inside:
        return None
    options, rest = {}, []
    head = next((i for i, l in enumerate(inside) if "MHz" in l["text"]), 0)
    for line in inside[head + 1:]:
        m = OPTION.match(line["text"])
        if m:
            options[int(m[1])] = m[2].strip()
        else:
            rest.append(line)
    heights = sorted(l["h"] for l in inside)
    return paragraphs(rest, 2.3 * heights[len(heights) // 2]), options


def interpret(text):
    """What an instruction asks for: {"go_around", "altitude", "heading", "hold"}."""
    said = text.lower().replace(",", "")
    said = re.sub(r"(?<=\d)[ol](?=\d|\b)", lambda m: "0" if m[0] == "o" else "1", said)
    wants = {}
    if re.search(r"\bgo[ -]?around\b", said):
        wants["go_around"] = True
    m = re.search(r"\b(?:climb|descend|maintain)\b[a-z ]*?\b(\d{3,5})\b(?! *(?:knots|kts))", said)
    if m:
        wants["altitude"] = float(m[1])
    m = re.search(r"\bheading\b(?: to| of)? *(\d{1,3})\b", said)
    if m and 0 < int(m[1]) <= 360:
        wants["heading"] = float(m[1])
    if re.search(r"\bhold (?:position|short)\b|\bcancel take-?off\b", said):
        wants["hold"] = True
    if re.search(r"\b(?:continue|resume) taxi\b|\btaxi (?:to|via)\b", said) and "hold" not in wants:
        wants["taxi"] = True
    return wants


class Radio:
    def __init__(self, sim, reader=None, open_window=None, log=print, notes=None):
        self.sim, self.reader, self.open_window = sim, reader, open_window
        self.log, self.notes = log, notes       # notes: an open text file for everything read
        self.data = sim.subscribe(VARS)
        self.values = None
        self.hold = False
        self.tower = None           # (MHz, lat, lon) of the destination: call it when near
        self.menu = None            # {number: answer} the game offers now; None if its radio window is closed
        self._serial = 0
        self._heard = []            # [(when, squeezed text)]
        self._chosen = {}           # answer -> [times chosen, when last]
        self._unseen = self._opened = 0     # readings without the radio window; times we tried to open it
        self._open_time = -99.0
        self._blind = None          # when to answer without seeing the menu
        self._waiting = None        # since when we wait for take-off clearance
        self._called = False
        self.arrived = False        # on the ground for good: no more take-offs
        self.want_taxi = False      # ask for the way to parking
        self.taxi_given = False     # ATC gave it
        self._told = {}
        self._reader_error = None

    def poll(self):
        _, values = self.sim.read(self.data)
        self.values = values or self.values
        return self.values

    def may_take_off(self):
        v = self.poll()
        return not self.hold and (not v or not v["towered"] or bool(v["cleared_takeoff"]))

    def step(self, pilot, now):
        """Call often. Reads the variables and the screen, answers, and passes instructions to the pilot."""
        v = self.poll()
        if v is None:
            return
        for key, text in (("cleared_takeoff", "cleared for take-off, runway {takeoff_rw}"),
                          ("cleared_landing", "cleared to land, runway {landing_rw}")):
            if v[key] and not self._told.get(key):
                self.log("  ATC: " + text.format(**v))
            self._told[key] = v[key]
        tuned = (v["station"], v["station_type"], round(v["frequency"], 3))
        if self._told.get("tuned") != tuned:
            self.log(f"  radio: {tuned[0]} {tuned[1]} {tuned[2]:.3f}")
            self._told["tuned"] = tuned
        if v["altitude"] > 100 and self._told.get("altitude") != v["altitude"] and pilot.phase:
            self._told["altitude"] = v["altitude"]
            pilot.assign_altitude(v["altitude"])
        if v["landing_rw"] not in ("", "None") and pilot.phase:
            runway = runway_from(v)
            if runway:
                pilot.assign_runway(runway, v["landing_rw"])
        self._read_screen(pilot, now, v)

    def _read_screen(self, pilot, now, v):
        if not self.reader:
            return
        if self.reader.error != self._reader_error:
            self._reader_error = self.reader.error
            if self._reader_error:
                self.log(f"  radio: cannot read the screen ({self._reader_error})")
        if not self.reader.latest or self.reader.latest[0] == self._serial:
            return
        self._serial, lines, _ = self.reader.latest
        names, window = names_for(v), radio_window(lines)
        if window:
            texts, menu = window
            history = self.menu is None         # just opened: what it shows was said before
            self.menu, self._unseen, self._opened, self._blind = menu, 0, 0, None
        else:
            texts, history = paragraphs(lines), False
            self._unseen += 1
            if self._unseen > 2:                # one reading may simply have failed
                self.menu = None
        for text in (t for t in texts if len(t.split()) >= 3):
            flat = squeeze(text)
            ours = [flat.index(n) for n in names if n in flat]
            if not ours and not RADIO_WORDS.search(text):
                continue
            if not self._new(flat, now) or history:
                continue
            if self.notes:
                self.notes.write(f"{now:.1f}\t{text}\n")
                self.notes.flush()
            if not ours:
                continue
            # The radio window puts "You" above our words. Elsewhere: ATC says our name first, we say it last.
            if text.startswith("You ") or (any(flat.endswith(n) for n in names) and min(ours) > 0.5 * len(flat)):
                self.log(f"  we said: {text}")
                continue
            self.log(f"  ATC: {text}")
            self._obey(interpret(text), pilot, v)
            if "CLEARED" in flat:
                self.hold = False
            if self.menu is None:
                self._blind = now + 6.0         # by then ATC has finished speaking
        self._work_window(now)
        self._answer(pilot, now, v)

    def _work_window(self, now):
        """Keep the game's radio window open: only there can its answers be read."""
        if self.menu is None and self._unseen > 2 and self.open_window and self._opened < 3 and now - self._open_time > 15.0:
            if self.open_window():
                self._open_time = now
                self._opened += 1

    def _answer(self, pilot, now, v):
        """Choose what to say from the menu. This is a game command, so it needs no window in front."""
        if self.menu is None:
            if self._blind and now > self._blind:       # to acknowledge is the first choice after ATC spoke
                self._blind = None
                self.sim.event("ATC_MENU_1")
                self.log("  bot: answering ATC without seeing the menu (choice 1)")
            return
        for number, text in sorted(self.menu.items()):
            if ACKNOWLEDGE.search(text):
                return self._choose(number, text, now)
        if self.arrived:
            if self.want_taxi and not self.taxi_given and not self._ask(ASK_PARKING, now):
                if not any(ASK_PARKING.search(text) for text in self.menu.values()):
                    self._ask(TUNE_GROUND, now, True)
            return
        if not pilot.phase and v["towered"] and not v["cleared_takeoff"]:
            self._waiting = self._waiting or now
            if now - self._waiting > 8.0:
                self._ask(ASK_TAKEOFF, now)
        elif self.tower and pilot.phase in ("CIRCUIT", "CRUISE") and not v["cleared_landing"]:
            mhz, lat, lon = self.tower
            if math.hypot((lat - v["lat"]) * 111132, (lon - v["lon"]) * 111320 * math.cos(math.radians(lat))) < 18000:
                if abs(v["frequency"] - mhz) > 0.004:
                    if now - self._chosen.get("tune", (0, -99.0))[1] > 10.0:
                        self._chosen["tune"] = (1, now)
                        self.log(f"  bot: calling the destination's tower on {mhz:.3f}")
                        self.sim.event("COM_RADIO_SET_HZ", round(mhz * 1e6))
                elif not self._called:
                    self._called = self._ask(ASK_LANDING, now)

    def _ask(self, pattern, now, tuning=False):
        for number, text in sorted(self.menu.items()):
            if pattern.search(text) and (tuning or not text.startswith("[")):
                return self._choose(number, text, now)
        return False

    def _choose(self, number, text, now):
        """The menu may be deaf while somebody speaks, so choose again while the answer is still offered."""
        times, when = self._chosen.get(text, (0, -99.0))
        if now - when > 60.0:
            times = 0
        if times >= 5 or now - when < 5.0:
            return False
        self._chosen[text] = (times + 1, now)
        self.sim.event(f"ATC_MENU_{number}")
        self.log(f"  bot: to ATC: {text}")
        return True

    def _new(self, flat, now):
        self._heard = [(t, f) for t, f in self._heard if now - t < 90]
        for i, (_, old) in enumerate(self._heard):
            if flat in old or difflib.SequenceMatcher(None, flat, old).ratio() > 0.8:
                self._heard[i] = (now, old)     # still on the screen
                return False
        self._heard.append((now, flat))
        return True

    def _obey(self, wants, pilot, v):
        if wants.get("hold"):
            self.hold = True
        if wants.get("taxi"):
            self.hold = False
            self.taxi_given = True
        if wants.get("go_around"):
            pilot.order_go_around("ATC says so")
        if "altitude" in wants:
            pilot.assign_altitude(wants["altitude"])
        if "heading" in wants:
            pilot.assign_heading(wrap(wants["heading"] + v["magvar"]) % 360)
