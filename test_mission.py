"""Checks for reading the game's flight plan, and for the radio key. Needs no game."""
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
