"""Read the flight the game has planned: where from, where to, which runway, and the points between."""
import glob
import math
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from atc import Runway

FOLDERS = (r"%APPDATA%\Microsoft Flight Simulator 2024",
           r"%LOCALAPPDATA%\Packages\Microsoft.Limitless_8wekyb3d8bbwe\LocalState")
LETTERS = {"": 0, "NONE": 0, "LEFT": 1, "RIGHT": 2, "CENTER": 3}


class NoPlan(Exception):
    pass


@dataclass
class Plan:
    departure: str
    destination: str
    runway: tuple = None            # (number, letter code), if the plan names one
    points: list = field(default_factory=list)      # [(lat, lon)] between the airports
    cruise_alt: float = 0.0         # ft; 0 = the plan does not say
    ifr: bool = False               # ATC leads the flight: from station to station, with altitudes and headings
    career: bool = False            # a flight of the game's Career: its Mission Steps lead
    top: float = 0.0                # ft, the highest the game's own route goes; 0 = not known
    limits: list = field(default_factory=list)      # [(low, high)] ft the route allows at each of the points, 0 = any
    survey: bool = False            # the heights the game gives for the destination contradict each other
    ends: dict = field(default_factory=dict)        # {"20": Runway} of the destination


def newest_plan():
    found = [p for f in FOLDERS for p in glob.glob(os.path.join(os.path.expandvars(f), "MISSIONS", "Custom", "CustomFlight", "*.PLN"))]
    if not found:
        raise NoPlan("the game has no saved flight plan")
    return max(found, key=os.path.getmtime)


def position(text):
    """N13° 41' 9.00",E100° 44' 55.99",+000004.00 -> degrees."""
    out = []
    for sign, d, m, s in re.findall(r"([NSEW])\s*(\d+)\D+(\d+)\D+([\d.]+)", text)[:2]:
        out.append((int(d) + int(m) / 60 + float(s) / 3600) * (-1 if sign in "SW" else 1))
    return tuple(out) if len(out) == 2 else None


def read_plan(path):
    try:
        plan = ET.parse(path).getroot().find("FlightPlan.FlightPlan")
    except (OSError, ET.ParseError) as e:
        raise NoPlan(f"cannot read {path}: {e}") from None
    text = lambda name: ((plan.findtext(name) if plan is not None else "") or "").strip()
    if not text("DepartureID") or not text("DestinationID"):
        raise NoPlan("the game's flight plan has no departure or no destination")
    number = text("ArrivalDetails/RunwayNumberFP")
    runway = (int(number), LETTERS.get(text("ArrivalDetails/RunwayDesignatorFP").upper(), 0)) if number.isdigit() else None
    points = []
    for w in plan.findall("ATCWaypoint"):
        where = position(w.findtext("WorldPosition") or "")
        if where and (w.findtext("ATCWaypointType") or "").strip().lower() != "airport":
            points.append(where)
    try:
        cruise = float(text("CruisingAlt") or 0)
    except ValueError:
        cruise = 0.0
    return Plan(text("DepartureID"), text("DestinationID"), runway, points, cruise if 1000 <= cruise <= 14000 else 0.0,
                text("FPType").upper() == "IFR")


def is_career(text):
    """Does this saved state, from SimConnect.saved_state(), belong to a mission of the game's Career?"""
    return bool(re.search(r"^File\.\d+=.*[\\/]Career[\\/]", text or "", re.M | re.I))


def _listed(text):
    """[(real, lat, lon, ft, (low, high))] of the route in a saved state, without the airports. The game's own marks are not real points."""
    points, last = [], -1
    # "Waypoint" is the route ATC has given; before that there is only the one asked for, "waypoint".
    rows = re.findall(r"^Waypoint\.(\d+)=(.*)$", text or "", re.M) or re.findall(r"^waypoint\.(\d+)=(.*)$", text or "", re.M)
    for n, fields in rows:
        if int(n) <= last:          # the list comes more than once
            break
        last, fields = int(n), [f.strip() for f in fields.split(",")]
        if len(fields) < 7 or fields[4] == "A":
            continue
        out = []
        for part in fields[5:7]:
            m = re.match(r"([NSEW])\s*(\d+)\D+([\d.]+)", part)
            out.append((int(m[2]) + float(m[3]) / 60) * (-1 if m[1] in "SW" else 1) if m else None)
        high = re.match(r"[+-][\d.]+$", fields[7]) if len(fields) > 7 else None
        if None not in out:
            one, two, kind = fields[17:20] if len(fields) > 19 else ("", "", "")
            one, two = (float(f) if re.match(r"\d+(\.\d+)?$", f) else 0.0 for f in (one, two))
            # at, between, at or above, at or below; the second number of the others is something else
            limit = {"A": (one, one), "B": (min(one, two), max(one, two)), "+": (one, 0.0), "-": (0.0, one)}.get(kind, (0.0, 0.0))
            points.append((bool(fields[0]), *out, float(high[0]) if high else 0.0, limit))
    return points


def full_route(text, runway):
    """[(lat, lon)] of all points the game flies by, with those of the departure and the approach, out of
    SimConnect.saved_state(). The last 18 km are left out: there we follow our own final. [] if it names none."""
    return [(lat, lon) for real, lat, lon, *_ in _listed(text) if real and distance(lat, lon, runway.lat, runway.lon) > 18000]


def limits(text, runway):
    """(highest ft of the game's route, [(low, high)] ft for each point of full_route()): the altitudes that the published
    arrival and approach allow there, 0 = no limit. The estimate the game writes beside each point ignores them. Those of
    the departure are left out, for we climb as fast as we can."""
    way = _listed(text)
    top, up, out = max((p[3] for p in way), default=0.0), False, []
    for real, lat, lon, high, limit in way:
        up = up or high > top - 1.0
        if real and distance(lat, lon, runway.lat, runway.lon) > 18000:
            out.append(limit if up else (0.0, 0.0))
    return top, out


def still_ahead(points, start, lat, lon, goal=None):
    """The points left to fly when we are already on the way: from the end of the leg that is nearest to us."""
    def off(a, b):
        k = 111320 * math.cos(math.radians(lat))
        ax, ay, bx, by = (a[1] - lon) * k, (a[0] - lat) * 111132, (b[1] - lon) * k, (b[0] - lat) * 111132
        size = (bx - ax) ** 2 + (by - ay) ** 2
        t = min(1.0, max(0.0, -(ax * (bx - ax) + ay * (by - ay)) / size)) if size else 0.0
        return math.hypot(ax + t * (bx - ax), ay + t * (by - ay))
    legs = list(zip([start, *points], [*points, goal] if goal and points else points))
    return points[min(range(len(legs)), key=lambda i: off(*legs[i])):] if legs else []


def distance(lat1, lon1, lat2, lon2):
    return math.hypot((lat2 - lat1) * 111132, (lon2 - lon1) * 111320 * math.cos(math.radians(lat1)))


def name_of(end):
    return f"{end[0]:02d}" + ("", "L", "R", "C")[end[1] if end[1] < 4 else 0]


def doubtful(airport, runway):
    """The game gives the airport and its runway different heights: Sedona's differ by 51 m, and both are wrong."""
    return abs(airport.get("alt", runway["alt"]) - runway["alt"]) > 8.0


def papi_of(airport, runway):
    """The PAPI lights of a runway we know only by its place, as Runway.papi, measured from where that one starts."""
    for r in airport["runways"]:
        for i, lights in enumerate(r.get("papi", ())):
            h = math.radians(r["heading"] + 180.0 * i)
            north = (runway.lat - r["lat"]) * 111132.0
            east = (runway.lon - r["lon"]) * 111320.0 * math.cos(math.radians(r["lat"]))
            beside = east * math.cos(h) - north * math.sin(h)
            if lights and abs((math.degrees(h) - runway.heading + 180) % 360 - 180) < 5 and abs(beside) < 25:
                return lights[0] - r["length"] / 2 - (north * math.cos(h) + east * math.sin(h)), lights[1]
    return ()


def runway_at(airport, end, where_from):
    """(name, Runway) for the planned end; without a plan, the longest runway, landing away from where we come from."""
    choices = []
    for r in airport["runways"]:
        for i, e in enumerate(r["ends"]):
            heading = (r["heading"] + 180.0 * i) % 360
            h, half = math.radians(heading), r["length"] / 2
            start = Runway(lat=r["lat"] - half * math.cos(h) / 111132.0,
                           lon=r["lon"] - half * math.sin(h) / (111320.0 * math.cos(math.radians(r["lat"]))),
                           heading=heading, alt=max(r["alt"], airport["alt"] if doubtful(airport, r) else r["alt"]) / 0.3048, length=r["length"],
                           aim=r["starts"][i] + min(330.0, 0.25 * r["length"]) if len(r["starts"]) > i else min(330.0, 0.25 * r["length"]),
                           papi=tuple(r["papi"][i]) if r.get("papi") else (), soft=bool(r.get("soft")))
            choices.append((e, start))
    if end:
        choices = [c for c in choices if c[0] == end]
    if not choices:
        raise NoPlan("the destination has no such runway")
    e, runway = max(choices, key=lambda c: (round(c[1].length), distance(*where_from, airport["lat"], airport["lon"])
                                            - distance(*where_from, c[1].lat, c[1].lon)))
    return name_of(e), runway


def standing_at(airport, lat, lon, hdg):
    """The Runway whose start we stand at, looking along it, or None. Career put the jet 6 m before the start of
    Chongqing's 03L, and the game said that it was not on a runway."""
    for r in airport["runways"]:
        for e in r["ends"]:
            runway = runway_at({**airport, "runways": [r]}, e, (lat, lon))[1]
            h = math.radians(runway.heading)
            n, x = (lat - runway.lat) * 111132.0, (lon - runway.lon) * 111320.0 * math.cos(math.radians(lat))
            along, right = n * math.cos(h) + x * math.sin(h), x * math.cos(h) - n * math.sin(h)
            if -60.0 < along < 100.0 and abs(right) < r["width"] / 2 and abs((runway.heading - hdg + 180.0) % 360.0 - 180.0) < 20.0:
                return runway
    return None


def load(sim, lat, lon, on_ground, path=None):
    """(Plan, runway name, Runway) for the flight in the game now."""
    plan = read_plan(path or newest_plan())
    start = sim.airport(plan.departure) or sim.airport(plan.departure)      # sometimes left unanswered
    if start is None or (on_ground and distance(lat, lon, start["lat"], start["lon"]) > 8000):
        raise NoPlan(f"the game's plan starts at {plan.departure}, but we are not there")
    airport = sim.airport(plan.destination) or sim.airport(plan.destination)
    if airport is None:
        raise NoPlan(f"the game does not know the airport {plan.destination}")
    name, runway = runway_at(airport, plan.runway, plan.points[-1] if plan.points else (start["lat"], start["lon"]))
    plan.ends = {}
    for r in airport["runways"]:
        for end in r["ends"]:
            called, there = runway_at(airport, end, (lat, lon))
            plan.ends[called] = there
    plan.survey = any(doubtful(airport, r) for r in airport["runways"]
                      if distance(r["lat"], r["lon"], runway.lat, runway.lon) < 0.6 * r["length"])
    state = sim.saved_state()
    plan.career = is_career(state)
    if plan.ifr:
        route = full_route(state, runway)
        plan.points = route or plan.points
        if route:
            plan.top, plan.limits = limits(state, runway)
    if not on_ground:
        plan.points = still_ahead(plan.points, (start["lat"], start["lon"]), lat, lon, (runway.lat, runway.lon))
        plan.limits = plan.limits[len(plan.limits) - len(plan.points):] if plan.limits else []
    return plan, name, runway
