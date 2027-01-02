"""Checks for reading the game's flight plan, and for the radio key. Needs no game."""
import math
import os
import tempfile
import time

import inputs
import mission

PLAN = """<?xml version="1.0" encoding="UTF-8"?>
<SimBase.Document><FlightPlan.FlightPlan><DepartureID>VTBS</DepartureID><DestinationID>VTBD</DestinationID>
<CruisingAlt>%s</CruisingAlt>
<ATCWaypoint id="VTBS"><ATCWaypointType>Airport</ATCWaypointType><WorldPosition>N13° 41' 9.00",E100° 44' 55.99",+000004.00</WorldPosition></ATCWaypoint>
<ATCWaypoint id="WP1"><ATCWaypointType>User</ATCWaypointType><WorldPosition>N13° 45' 0.00",E100° 30' 36.00",+002000.00</WorldPosition></ATCWaypoint>
%s</FlightPlan.FlightPlan></SimBase.Document>"""
RUNWAY = "<ArrivalDetails><RunwayNumberFP>3</RunwayNumberFP><RunwayDesignatorFP>LEFT</RunwayDesignatorFP></ArrivalDetails>"


def plan(cruise="-1.000", runway=RUNWAY, text=None):
    path = os.path.join(tempfile.mkdtemp(), "x.PLN")
    with open(path, "w", encoding="utf-8-sig") as f:        # the game writes a byte order mark
        f.write(text or PLAN % (cruise, runway))
    return mission.read_plan(path)


p = plan()
assert (p.departure, p.destination, p.runway, p.cruise_alt) == ("VTBS", "VTBD", (3, 1), 0.0), p
assert len(p.points) == 1 and abs(p.points[0][0] - 13.75) < 1e-6 and abs(p.points[0][1] - 100.51) < 1e-6
assert plan(cruise="3500").cruise_alt == 3500 and plan(runway="").runway is None
for bad in ("not xml", "<SimBase.Document/>"):
    try:
        plan(text=bad)
        raise SystemExit("a broken plan was accepted")
    except mission.NoPlan:
        pass

# As the game describes Don Mueang. Its GPS puts the start of 03L at 13.897139, 100.595948.
VTBD = dict(lat=13.914372, lon=100.605692, alt=1.228, runways=[
    dict(lat=13.911672681570053, lon=100.60415267944336, alt=1.228, heading=28.7339, length=3690.09, width=59.4,
         ends=((3, 1), (21, 2)), starts=[0.0, 0.0]),
    dict(lat=13.913388289511204, lon=100.60926988720894, alt=1.228, heading=28.7111, length=3504.0, width=43.4,
         ends=((3, 2), (21, 1)), starts=[0.0, 346.2])])
name, r = mission.runway_at(VTBD, (3, 1), (13.68, 100.75))
assert name == "03L" and mission.distance(r.lat, r.lon, 13.897138961, 100.595948188) < 3 and abs(r.alt - 4.03) < 0.01
name, r = mission.runway_at(VTBD, (21, 1), (13.68, 100.75))
assert name == "21L" and abs(r.heading - 208.7111) < 1e-6 and abs(r.aim - 676.2) < 0.1     # past the closed-off start
assert mission.runway_at(VTBD, None, (13.68, 100.75))[0] == "03L"       # longest, landing straight on
try:
    mission.runway_at(VTBD, (9, 0), (13.68, 100.75))
    raise SystemExit("a runway that does not exist was accepted")
except mission.NoPlan:
    pass
# Lights beside the runway: from its end, and from a runway of which we only know where it starts and leads.
lit = dict(VTBD, runways=[dict(VTBD["runways"][0], papi=[(400.0, 3.0), ()]), dict(VTBD["runways"][1], papi=[(), (520.0, 3.2)])])
assert mission.runway_at(lit, (3, 1), (13.68, 100.75))[1].papi == (400.0, 3.0) and not mission.runway_at(lit, (21, 2), (13.68, 100.75))[1].papi
r = mission.runway_at(lit, (21, 1), (13.68, 100.75))[1]
assert abs(mission.papi_of(lit, r)[0] - 520.0) < 1 and mission.papi_of(lit, r)[1] == 3.2
assert mission.papi_of(lit, mission.runway_at(lit, (21, 2), (13.68, 100.75))[1]) == () == mission.papi_of(VTBD, r)
# Standing 6 m before the start of 03L, where the game says that we are not on a runway; not from the side, nor looking away.
start = mission.runway_at(VTBD, (3, 1), (13.68, 100.75))[1]
before = lambda m: (start.lat - m * math.cos(math.radians(start.heading)) / 111132.0,
                    start.lon - m * math.sin(math.radians(start.heading)) / (111320.0 * math.cos(math.radians(start.lat))))
assert mission.standing_at(VTBD, *before(6), 29.0) == start
assert mission.standing_at(VTBD, *before(6), 120.0) is None and mission.standing_at(VTBD, *before(90), 29.0) is None
assert mission.standing_at(VTBD, start.lat, start.lon + 0.0005, 29.0) is None
print("ok   flight plan checks")


class Screen:
    """Stands in for Windows: which window is in front, and where the keys land."""
    GAME, OTHER = 7, 9

    def __init__(self, front, obeys=True):
        self.front, self.obeys, self.typed = front, obeys, []

    def install(self):
        inputs.game_window = lambda: self.GAME
        inputs.user = type("U", (), dict(GetForegroundWindow=lambda _: self.front, SendInput=lambda *a: 1,
                                         SetForegroundWindow=lambda _, h: self.obeys and setattr(self, "front", h)))()
        inputs._type = lambda vk: (self.typed.append(self.front), time.sleep(0.1))
        inputs.quiet_for = lambda: 9.0


for front, obeys, typed in ((7, True, [7]), (9, True, [7]), (9, False, [])):
    s, said = Screen(front, obeys), []
    s.install()
    key = inputs.RadioKey(said.append)
    assert key() and not key(), "a second press must wait for the first"
    key.wait()
    assert s.typed == typed and s.front == front and bool(said) == (not typed), (front, obeys, s.typed, s.front, said)
print("ok   the radio key goes to the game only, and the window in front comes back")

# An IFR flight: the game's own list, with the departure and the approach (as saved in the air after Kagoshima).
from atc import Runway
LIST = """Waypoint.0=RJ, RJFK, , RJFK, A, N31° 48.2000', E130° 43.1667', +000892.62, , 0
Waypoint.1=, TAKE, , TT:ATC.VFR_PATTERN.TAKEOFF, I, N31° 48.7472', E130° 42.7947', +000910.62, , 0
Waypoint.2=RJ, OVSID, , OVSID, I, N31° 57.3205', E130° 39.7150', +004535.91, , 0
Waypoint.3=, ALTC, , ALTC, G, N31° 58.4855', E130° 39.2401', +005000.00, , 0
Waypoint.4=RJ, RAFUL, , RAFUL, I, N32° 24.7110', E131° 6.1605', +011000.00, Y45, 0
Waypoint.5=RJ, MISEN, , MISEN, I, N34° 26.1437', E132° 38.5148', +004177.10, , 0
Waypoint.6=RJ, MACKY, RJOA, MACKY, I, N34° 26.1552', E132° 44.9962', +002972.20, , 0
Waypoint.7=RJ, RJOA, , RJOA, A, N34° 26.1667', E132° 55.1667', +001082.04, , 0
waypoint.0=RJ, RJFK, , RJFK, A, N31° 48.2000', E130° 43.1667', +000892.62, , 0
Waypoint.1=RJ, AGAIN, , AGAIN, I, N33° 24.7110', E131° 6.1605', +011000.00, Y45, 0
"""
hiroshima = Runway(34.436, 132.903, 90.0, 1082.0, 2990.0, 330.0)
way = mission.full_route(LIST, hiroshima)
assert [(round(a, 2), round(b, 2)) for a, b in way] == [(31.96, 130.66), (32.41, 131.1), (34.44, 132.64)], way
only_asked = LIST[:LIST.index("waypoint.0")].replace("Waypoint", "waypoint")      # in the Career, before the take-off
assert mission.full_route(only_asked, hiroshima) == way
assert mission.full_route(None, hiroshima) == [] and mission.full_route("", hiroshima) == []
assert mission.limits(LIST, hiroshima) == (11000.0, [(0.0, 0.0)] * 3) and mission.limits(None, hiroshima) == (0.0, [])
# San Francisco to Los Angeles: the altitudes of the arrival, not the game's estimate beside each point.
LIMITS = """Waypoint.0=K2, KSFO, , KSFO, A, N37° 37.1283', W122° 22.5250', +000009.15, , , , , , NONE, 0, -1.000000, -1, -1, 0, +, 0
Waypoint.4=K2, MAAYS, , MAAYS, I, N37° 26.0', W122° 10.0', +009224.34, , , , , , NONE, 0, 6000.000000, -1, 6000, 0, +, 1
Waypoint.8=K2, SUSEY, , SUSEY, I, N36° 25.9478', W121° 3.7998', +029000.00, , , , , , NONE, 0, 0.000000, -1, 0, 0,  , 1
Waypoint.11=K2, CROWY, , CROWY, I, N34° 54.9058', W119° 28.5707', +029000.00, , , , , , NONE, 0, 26000.000000, -1, 29000, 26000, B, 1
Waypoint.19=K2, BAYST, , BAYST, I, N34° 1.7788', W118° 39.8200', +026652.22, , , , , , NONE, 0, 9000.000000, -1, 9000, 0, +, 1
Waypoint.24=K2, PETYR, KLAX, PETYR, I, N33° 54.9080', W118° 3.7265', +023600.03, , , , , , NONE, 0, 5000.000000, -1, 5000, 0, A, 1
Waypoint.25=, ALTC, , ALTC, G, N33° 55.2344', W118° 15.9783', +010000.00, , , , , , NONE, 0, 0.000000, -1, 0, 0,  , 0
Waypoint.27=K2, TURKA, KLAX, TURKA, I, N33° 55.5252', W118° 31.2307', +002058.41, , , , , , NONE, 0, 1800.000000, -1, 1800, 1800, +, 1
"""
angeles = Runway(33.93555, -118.42209, 82.961, 121.0, 3939.0, 300.0)
assert mission.limits(LIMITS, angeles) == (29000.0, [(0, 0), (0, 0), (26000, 29000), (9000, 0), (5000, 5000)]), mission.limits(LIMITS, angeles)
assert len(mission.full_route(LIMITS, angeles)) == 5
assert mission.is_career("[ObjectFile]\nFile.3=missions\\Asobo\\SR\\Career\\CommercialFlight\\Logic\n")
assert not mission.is_career(LIMITS) and not mission.is_career(None)
start = (31.803, 130.719)
assert mission.still_ahead(way, start, 31.9, 130.69) == way and mission.still_ahead(way, start, 32.2, 130.9) == way[1:]
assert mission.still_ahead([(34.6958, 136.9568)], (34.6, 133.9), 34.7012, 137.0286, (34.75, 137.70)) == []
assert mission.still_ahead([(34.6958, 136.9568)], (34.6, 133.9), 34.69, 136.90, (34.75, 137.70)) == [(34.6958, 136.9568)]
assert mission.still_ahead(way, start, 33.4, 131.9) == way[2:] and mission.still_ahead([], start, 33.4, 131.9) == []
assert plan(cruise="11000").cruise_alt == 11000 and not plan().ifr
assert plan(text=(PLAN % ("11000", RUNWAY)).replace("<CruisingAlt>", "<FPType>IFR</FPType><CruisingAlt>")).ifr
