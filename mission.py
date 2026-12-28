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
    return Plan(text("DepartureID"), text("DestinationID"), runway, points, cruise if 1000 <= cruise <= 10000 else 0.0)


def distance(lat1, lon1, lat2, lon2):
    return math.hypot((lat2 - lat1) * 111132, (lon2 - lon1) * 111320 * math.cos(math.radians(lat1)))


def name_of(end):
    return f"{end[0]:02d}" + ("", "L", "R", "C")[end[1] if end[1] < 4 else 0]


def runway_at(airport, end, where_from):
    """(name, Runway) for the planned end; without a plan, the longest runway, landing away from where we come from."""
    choices = []
    for r in airport["runways"]:
        for i, e in enumerate(r["ends"]):
            heading = (r["heading"] + 180.0 * i) % 360
            h, half = math.radians(heading), r["length"] / 2
            start = Runway(lat=r["lat"] - half * math.cos(h) / 111132.0,
                           lon=r["lon"] - half * math.sin(h) / (111320.0 * math.cos(math.radians(r["lat"]))),
                           heading=heading, alt=r["alt"] / 0.3048, length=r["length"],
                           aim=r["starts"][i] + min(330.0, 0.25 * r["length"]) if len(r["starts"]) > i else min(330.0, 0.25 * r["length"]))
            choices.append((e, start))
    if end:
        choices = [c for c in choices if c[0] == end]
    if not choices:
        raise NoPlan("the destination has no such runway")
    e, runway = max(choices, key=lambda c: (round(c[1].length), distance(*where_from, airport["lat"], airport["lon"])
                                            - distance(*where_from, c[1].lat, c[1].lon)))
    return name_of(e), runway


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
    return plan, name, runway
