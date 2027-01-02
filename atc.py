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
ASK_OUT = re.compile(r"request taxi.*(?:straight|depart)", re.I)
ASK_PATTERN = re.compile(r"request taxi.*pattern", re.I)
ASK_PARKING = re.compile(r"request taxi.*parking", re.I)
TUNE_GROUND = re.compile(r"tune\b.*\bground\b", re.I)
GROUND_ON = re.compile(r"\bcontact ground on (\d{3}[.,]\d{1,3})", re.I)
TUNE_TOWER = re.compile(r"tune\b.*\btower\b", re.I)
TOWER_ON = re.compile(r"\btower on (\d{3}[.,]\d{3})", re.I)
TUNE_NEXT = re.compile(r"tune\b.*\b(?:departure|approach|cent(?:er|re)|control|radar|tower)\b", re.I)
CHECK_IN = re.compile(r"^contact\b", re.I)
AIRPORT_LIST = re.compile(r"nearest airport", re.I)
ASK_LANDING = re.compile(r"full.?stop|request.*land(?:ing)?\b", re.I)


@dataclass
class Runway:
    lat: float          # where the runway starts, on its centreline
    lon: float
    heading: float      # true
    alt: float          # what the altimeter shows with the wheels on it, ft
    length: float       # m
    aim: float          # touchdown zone, m from the start
    papi: tuple = ()    # its PAPI lights: (m from the start, the angle in degrees that shows two white and two red)
    soft: bool = False  # grass, earth, snow: longer to get off the ground, and the brakes hold less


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


LETS_DOWN = re.compile(r"\bdescend\b|\bexpedite your descent\b|\bcleared\b.*\b(?:approach|land|option)\b|\bifr\b.*\bcancell?ed\b|\bcancell?ed ifr\b|"
                       r"\bcancellation (?:received|approved)\b|\bdiscretion\b|\bsquawk vfr\b|\bradar services? terminated\b|"
                       r"\bfrequency change approved\b|\b(?:enter|make|join)\b.*\b(?:downwind|base|straight)\b")


def lets_land(text):
    return bool(re.search(r"\bcleared\b.*\b(?:land|option|touch and go|approach)\b", text.lower()))


def lets_down(text):
    """ATC allows us to leave our altitude downwards. "You can cancel IFR" only offers it: we have to cancel first."""
    return bool(LETS_DOWN.search(text.lower()))


def interpret(text):
    """What an instruction asks for: {"go_around", "altitude", "heading", "hold"}."""
    said = text.lower().replace(",", "")
    said = re.sub(r"(?<=\d)[ol](?=\d|\b)", lambda m: "0" if m[0] == "o" else "1", said)
    wants = {}
    if re.search(r"\bgo[ -]?around\b", said):
        wants["go_around"] = True
    m = re.search(r"\b(?:climb|descend|descent|maintain)\b[a-z ]*?\b(\d{1,2} \d{3}|\d \d{4}|\d{3,5})\b(?! *(?:knots|kts))", said)
    if m:
        wants["altitude"] = float(m[1].replace(" ", ""))        # "1 5,000 ft" was no order, and we stayed at 14,000
    m = re.search(r"\bheading\b(?: to| of)? *([0-3] ?\d ?\d|\d{1,3})\b", said)
    if m and 0 < int(m[1].replace(" ", "")) <= 360:
        wants["heading"] = float(m[1].replace(" ", ""))         # "1 05" took us north instead of south-east
    if re.search(r"\bcleared\b.*\bapproach\b|\bresume own navigation\b|\bproceed (?:direct|on course)\b|\bcontinue to\b", said):     # at Emmaboda we flew "heading 010, proceed on course" north for 4 minutes
        wants.pop("heading", None)
        wants["own_way"] = True
    if re.search(r"\bhold (?:position|short)\b|\bcancel take-?off\b", said):
        wants["hold"] = True
    if re.search(r"\b(?:continue|resume) taxi\b|\btaxi (?:to|via)\b", said) and "hold" not in wants:
        wants["taxi"] = True
    if re.search(r"\btaxi to (?:and hold short of )?runway\b", said):
        wants.pop("hold", None)         # the hold line of the take-off runway is where the way ends anyway
        wants["taxi"] = True
    return wants


class Radio:
    def __init__(self, sim, reader=None, open_window=None, log=print, notes=None):
        self.sim, self.reader, self.open_window = sim, reader, open_window
        self.log, self.notes = log, notes       # notes: an open text file for everything read
        self.data = sim.subscribe(VARS)
        self.values = None
        self.hold = False
        self.let_go = False         # ATC has said "services terminated"
        self.tower = None           # (MHz, lat, lon) of the destination: call it when near
        self.destination = None     # its code, to pick it from the game's list of airports
        self.menu = None            # {number: answer} the game offers now; None if its radio window is closed
        self._serial = 0
        self._heard = []            # [(when, squeezed text, altitude ordered in it)]
        self._doubted = {}          # altitudes read once in words we know with another number: {altitude: when}
        self._chosen = {}           # answer -> [times chosen, when last]
        self._unseen = self._opened = 0     # readings without the radio window; times we tried to open it
        self._open_time = -99.0
        self._blind = None          # when to answer without seeing the menu
        self._waiting = None        # since when we wait for take-off clearance
        self._called = False
        self.arrived = False        # on the ground for good: no more take-offs
        self._let_down = self._let_land = False     # ATC allowed the descent, the landing, before we came
        self._line_up = None        # (MHz of the tower to wait with for the take-off, since when)
        self.leaving = ASK_OUT      # how we asked to leave: ASK_OUT or ASK_PATTERN
        self.want_taxi = None       # ask for a way: ASK_PARKING, ASK_OUT or ASK_PATTERN
        self.taxiing = False        # on the way out: too early to ask for the take-off
        self.behind = []            # MHz of the airport we came from: never to be tuned again on the way
        self.departure = []         # MHz of all towers of the airport we leave: one of them gives the take-off
        self.other_towers = []      # MHz of the destination's further towers
        self._ack_seen = None       # since when the menu wants an acknowledgement
        self.taxi_given = False     # ATC gave it
        self.ground = []            # MHz of the ground stations here, to ask in turn
        self.steps = None           # steps.Steps, to do what the "Mission Steps" panel asks for
        self.ifr = False            # ATC hands us from station to station
        self.runways = {}           # of the destination, by name
        self.career = False         # the game's Career tunes and speaks for us: all it wants is Enter
        self._offered = None        # (a station to tune, since when the menu offers it)
        self.named_ground = None    # MHz, where ATC sent us after the landing
        self._station = None        # (which of them, since when)
        self._told = {}
        self._reader_error = None

    def poll(self):
        _, values = self.sim.read(self.data)
        self.values = values or self.values
        return self.values

    def may_take_off(self):
        v = self.poll()
        # Down already in a Career mission that still has us arriving, and off once more: nobody will clear that take-off.
        arriving = self.career and self.steps and self.steps.phase in ("Descent", "Approach", "Landing")
        return not self.hold and (not v or not v["towered"] or bool(v["cleared_takeoff"] or arriving))

    def step(self, pilot, now):
        """Call often. Reads the variables and the screen, answers, and passes instructions to the pilot."""
        v = self.poll()
        if v is None:
            return
        if self._let_down and pilot.phase:
            pilot.allow_descent()
        if self._let_land and pilot.phase:
            pilot.allow_landing()
        for key, text in (("cleared_takeoff", "cleared for take-off, runway {takeoff_rw}"),
                          ("cleared_landing", "cleared to land, runway {landing_rw}")):
            if v[key] and not self._told.get(key):
                self.log("  ATC: " + text.format(**v))
                if key == "cleared_landing":
                    pilot.allow_descent()
                    pilot.allow_landing()
            self._told[key] = v[key]
        tuned = (v["station"], v["station_type"], round(v["frequency"], 3))
        if self._told.get("tuned") != tuned:
            self.log(f"  radio: {tuned[0]} {tuned[1]} {tuned[2]:.3f}")
            self._told["tuned"] = tuned
        if "altitude" not in self._told and pilot.phase and v["altitude"] > v.get("alt", v["altitude"]) + 2000.0:
            self._told["altitude"] = v["altitude"]      # we take over in the air: an order from before the descent
        if v["altitude"] > 100 and self._told.get("altitude") != v["altitude"] and pilot.phase:
            self._told["altitude"] = v["altitude"]
            # In the Career it said 8,000 ft while the controller said 4,000; and it wanders by itself once ATC has let us go.
            if not self.career and not self.let_go:     # then only the spoken words count
                pilot.assign_altitude(v["altitude"])
        # In the Career the route names the runway; the place the game gives for it here was 2 km off after a skip.
        if v["landing_rw"] not in ("", "None") and pilot.phase and not self.career:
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
        if self.steps:
            self.steps.step(lines, now)
            if self.career and self.steps.down:     # in the Career that is the word to go by, ATC may stay silent
                pilot.allow_descent()
            if self.career and self.steps.land:
                pilot.allow_landing()
            if self.career and self.steps.runway in self.runways and pilot.phase == "CIRCUIT":     # not in the last minute
                pilot.assign_runway(self.runways[self.steps.runway], self.steps.runway)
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
            if history and ours:                # said before we listened: may we still come down?
                if lets_down(text):
                    self._let_down = True
                elif re.search(r"\bclimb\b", text.lower()):
                    self._let_down = False
                self._let_land = lets_land(text) or self._let_land and not re.search(r"\bgo[ -]?around\b", text.lower())
            if not self._new(flat, now, interpret(text).get("altitude"), history) or history:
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
            if self.career and self.steps:
                self.steps.asked_again(text, now)
            named = GROUND_ON.search(text)
            if named:
                self.named_ground = float(named[1].replace(",", "."))
            if lets_down(text):
                pilot.allow_descent()
            if lets_land(text):
                pilot.allow_landing()
            self._obey(interpret(text), pilot, v)
            if "CLEARED" in flat:
                self.hold = False
            if "SERVICES TERMINATED" in text.upper():
                self.let_go = True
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
                if self.career:
                    return
                self.sim.event("ATC_MENU_1")
                self.log("  bot: answering ATC without seeing the menu (choice 1)")
            return
        if self.career:
            return self._watch_career()
        for number, text in sorted(self.menu.items()):
            if ACKNOWLEDGE.search(text):
                self._ack_seen = self._ack_seen or now
                if now - self._ack_seen < 3.0:      # answering before ATC has spoken cuts it off
                    return
                if self.want_taxi and "taxi" in text.lower():       # it was given, even if we missed the words
                    self.taxi_given = True
                return self._choose(number, text, now)
        self._ack_seen = None
        if self.want_taxi:
            if not self.taxi_given and not self._ask(self.want_taxi, now):
                if not any(self.want_taxi.search(text) for text in self.menu.values()):
                    self._tune_ground(now, v)
            return
        if self.arrived or self.taxiing:
            return
        if not pilot.phase and v["towered"] and not v["cleared_takeoff"]:
            self._waiting = self._waiting or now
            if now - self._waiting > 8.0 and self._ask(ASK_TAKEOFF, now):
                self._line_up = v["frequency"], now
            elif now - self._waiting > 8.0:
                if self.departure and not any(ASK_TAKEOFF.search(text) for text in self.menu.values()):
                    self._find_tower(now, v)
        elif self.ifr and pilot.phase and self._next_station(now):
            return
        elif self.tower and pilot.phase in ("CIRCUIT", "CRUISE") and not v["cleared_landing"]:
            mhz, lat, lon = self.tower
            if math.hypot((lat - v["lat"]) * 111132, (lon - v["lon"]) * 111320 * math.cos(math.radians(lat))) < (9000 if self.ifr else 18000):
                if abs(v["frequency"] - mhz) > 0.004:
                    if now - self._chosen.get("tune", (0, -99.0))[1] > 10.0:
                        self._chosen["tune"] = (1, now)
                        self.log(f"  bot: calling the destination's tower on {mhz:.3f}")
                        self.sim.event("COM_RADIO_SET_HZ", round(mhz * 1e6))
                elif not self._called:
                    self._called = self._ask(ASK_LANDING, now)
                    if not self._called and not any(ASK_LANDING.search(text) for text in self.menu.values()):
                        if self.other_towers and now - self._chosen.get("tune", (0, now))[1] > 40.0:
                            self.other_towers.append(mhz)       # this one does not want us: the next
                            self.tower = self.other_towers.pop(0), lat, lon
                        else:
                            self._pick_airport(now)

    def _watch_career(self):
        """In the Career the Mission Steps say when to speak, and steps.py presses Enter for them. Here we only listen."""
        if self.want_taxi and any("taxi" in text.lower() and ACKNOWLEDGE.search(text) for text in self.menu.values()):
            self.taxi_given = True

    def _next_station(self, now):
        """Under ATC's lead: tune the station we are handed to, and report there."""
        if self._ask(CHECK_IN, now):
            return True
        offers = [(n, t) for n, t in sorted(self.menu.items()) if TUNE_NEXT.search(t) and not any(
            abs(float(m.replace(",", ".")) - mhz) < 0.004 for m in re.findall(r"1\d\d[.,]\d{2,3}", t) for mhz in self.behind)]
        if not offers:
            self._offered = None
            return False
        if self._offered is None:
            self._offered = now
        if now - self._offered > 4.0:
            self._choose(*offers[0], now)
        return True

    def _find_tower(self, now, v):
        """At the hold line, and the menu offers no take-off: go where ground sends us, or try all stations."""
        if self._line_up and now - self._line_up[1] < 300.0:
            # That tower has us in its queue. Stay with it: on another frequency we would miss the clearance.
            mhz = self._line_up[0]
            if abs(v["frequency"] - mhz) > 0.004 and now - self._chosen.get("tower", (0, -99.0))[1] > 15.0:
                self._chosen["tower"] = (1, now)
                self.log(f"  bot: back to the tower on {mhz:.3f}")
                self.sim.event("COM_RADIO_SET_HZ", round(mhz * 1e6))
            return
        if self._ask(TUNE_TOWER, now, True):        # ground names the right one of several towers
            self._chosen["tower"] = (1, now)
            named = next(filter(None, (TOWER_ON.search(text) for text in self.menu.values())), None)
            if named:       # it may know us already and offer nothing until it is our turn
                self._line_up = float(named[1].replace(",", ".")), now
            return
        if any(ASK_OUT.search(text) or ASK_PATTERN.search(text) for text in self.menu.values()):
            wanted = any(self.leaving.search(text) for text in self.menu.values())
            self._ask(self.leaving if wanted else re.compile(f"{ASK_OUT.pattern}|{ASK_PATTERN.pattern}", re.I), now)     # ground has not let us go yet
            self._chosen["tower"] = (1, now)
            return
        if now - self._chosen.get("tower", (0, -99.0))[1] > 15.0:
            stations = self.departure + self.ground[:1]
            tuned = next((i for i, mhz in enumerate(stations) if abs(v["frequency"] - mhz) < 0.004), -1)
            mhz = stations[(tuned + 1) % len(stations)]
            self._chosen["tower"] = (1, now)
            self.log(f"  bot: calling {'ground' if mhz in self.ground else 'the tower'} on {mhz:.3f}")
            self.sim.event("COM_RADIO_SET_HZ", round(mhz * 1e6))

    def _pick_airport(self, now):
        """The menu can still be about another station; then the airport must be chosen from a list first."""
        code = squeeze(self.destination or "").replace("O", "0")
        for number, text in sorted(self.menu.items()):
            if code and code in squeeze(text).replace("O", "0") and "ATIS" not in text.upper():        # the screen reader confuses O and 0
                return self._choose(number, text, now)
        if now - self._chosen["tune"][1] > 6.0 if "tune" in self._chosen else True:
            return self._ask(AIRPORT_LIST, now, True)

    def _tune_ground(self, now, v):
        if not self.ground:         # not known: whatever the menu offers
            return self._ask(TUNE_GROUND, now, True)
        # The menu may still offer the ground station of the airport we came from, so go by our own list,
        # but begin with the station ATC named, or the one we are on: once we leave it, it may forget us.
        if self._station is None:
            first = [m for m in self.ground if abs(m - (self.named_ground or v["frequency"])) < 0.02]
            self.ground = first + [m for m in self.ground if m not in first]
        if self._station is None or now - self._station[1] > (40.0 if self._station[0] == 0 and self.named_ground else 20.0):
            n = 0 if self._station is None else (self._station[0] + 1) % len(self.ground)
            self._station = n, now
            mhz = self.ground[n]
            if abs(v["frequency"] - mhz) > 0.004:
                self.log(f"  bot: calling ground on {mhz:.3f}")
                self.sim.event("COM_RADIO_SET_HZ", round(mhz * 1e6))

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

    def _new(self, flat, now, altitude=None, history=False):
        """Not on the screen before. The same words with another altitude are a new order, once it was read twice:
        "descend and maintain 2100 ft" was taken for the 5900 ft before it, and the bot stayed up there."""
        self._heard = [h for h in self._heard if now - h[0] < 90]
        twin = False
        for i, (_, old, height) in enumerate(self._heard):
            if flat in old or difflib.SequenceMatcher(None, flat, old).ratio() > 0.8:
                if altitude and height and altitude != height:
                    twin = True
                    continue
                self._heard[i] = (now, old, height)     # still on the screen
                return False
        if twin and not history:
            self._doubted = {a: t for a, t in self._doubted.items() if now - t < 20}
            if altitude not in self._doubted:
                self._doubted[altitude] = now
                return False
        self._heard.append((now, flat, altitude))
        return True

    def _obey(self, wants, pilot, v):
        if wants.get("hold"):
            self.hold = True
        if wants.get("taxi"):
            self.hold = False
            self.taxi_given = True
        if not getattr(pilot, "phase", None):       # we only drive: "expedite your climb" is for nobody here
            return
        if wants.get("go_around"):
            pilot.order_go_around("ATC says so")
        if "altitude" in wants:
            pilot.assign_altitude(wants["altitude"])
        if wants.get("own_way"):
            pilot.own_navigation()
        if "heading" in wants:
            pilot.assign_heading(wrap(wants["heading"] + v["magvar"]) % 360)
