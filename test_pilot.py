"""Fly whole missions in the stand-in flight model, several at once.

    python test_pilot.py            all cases
    python test_pilot.py calm -v    one case, with the bot's own log
"""
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

from atc import Runway
from flight_model import Plane
from pilot import Aircraft, KT, Mission, Pilot

LIGHT = dict(vs0=48, vs1=55, mass=1100, area=16.2, power=120e3, thrust=2600, notches=3)
GAME_172 = dict(vs0=40, vs1=48, mass=1000, area=16.2, power=134e3, thrust=2400, notches=3)      # stall speeds as the game gives them
CARAVAN = dict(vs0=50, vs1=68, mass=3050, area=26.0, power=500e3, thrust=9500, notches=2, lag=1.8)

# Fitted from the second real flight (C208B Skydive, MSFS 1.9.37), where it explains 99.6% of the pitch
# acceleration: almost no pitch damping of its own, a slow engine, heavy drag at idle, slow roll.
GAME_CARAVAN = dict(CARAVAN, measured=dict(speed=102, elev=170, stiff=17.0, power=15.0, bias=10.0, qdamp=0.2,
                                           ail=335, pdamp=14.5), power=640e3, thrust=11000, engine_rate=0.11,
                    windmill=2.2, trim_step=0.02)

# A heavy single with a climb speed far above the speed it lifts off with.
PC12 = dict(vs0=60, vs1=74.5, mass=3900, area=25.8, power=890e3, thrust=15000, notches=3, lag=1.8)


KNOWN = {"fast climber": dict(climb=130.0, turboprop=True)}         # what the pilot is told besides the stall speeds


def wind(from_deg, kt):
    a = math.radians(from_deg)
    return -kt * KT * math.sin(a), -kt * KT * math.cos(a)


# The runway heading is 070 in every case.
CASES = {
    "calm": (LIGHT, {}, {}),
    "headwind 15": (LIGHT, dict(wind=wind(70, 15)), {}),
    "tailwind 5": (LIGHT, dict(wind=wind(250, 5)), {}),
    "crosswind left 10": (LIGHT, dict(wind=wind(340, 10)), {}),
    "crosswind right 10": (LIGHT, dict(wind=wind(160, 10)), {}),
    "gusty": (LIGHT, dict(wind=wind(40, 12), gust=1.0), {}),
    "right pattern": (LIGHT, {}, dict(right_pattern=True)),
    "sluggish controls": (LIGHT, dict(response=0.6), {}),
    "sensitive controls": (LIGHT, dict(response=1.6), {}),
    "caravan calm": (CARAVAN, {}, {}),
    "caravan crosswind gusty": (CARAVAN, dict(wind=wind(130, 12), gust=0.8), {}),
    "caravan sensitive": (CARAVAN, dict(response=1.5), {}),
    "game caravan calm": (GAME_CARAVAN, {}, {}),
    "game caravan crosswind": (GAME_CARAVAN, dict(wind=wind(150, 10)), {}),
    "game caravan gusty": (GAME_CARAVAN, dict(wind=wind(30, 12), gust=0.8), {}),
    "game caravan strong trim": (GAME_CARAVAN, dict(trim_step=0.15), {}),
    "game caravan airborne": (GAME_CARAVAN, dict(airborne=(2500, 120)), dict(waypoints=[(13.95, 100.70)])),
    "waypoints then land": (LIGHT, {}, dict(waypoints=[(13.95, 100.70), (14.00, 100.62)], cruise_alt=2500)),
    "airborne start": (LIGHT, dict(airborne=(2500, 95)), dict(waypoints=[(13.95, 100.70)])),
    "cessna 172": (GAME_172, dict(wind=wind(100, 9), gust=0.7), {}),
    "cessna 172 waypoints": (GAME_172, dict(wind=wind(20, 8)), dict(waypoints=[(13.95, 100.70), (14.00, 100.62)], cruise_alt=3000)),
    "near": (GAME_172, {}, dict(near=True)),
    "near, crosswind gusty": (GAME_172, dict(wind=wind(100, 9), gust=0.7), dict(near=True)),
    "near, tailwind on the base side": (GAME_172, dict(wind=wind(340, 12)), dict(near=True, pattern_height=1200.0)),
    "near, headwind 15": (GAME_172, dict(wind=wind(70, 15)), dict(near=True)),
    "near, caravan": (GAME_CARAVAN, dict(wind=wind(30, 12), gust=0.8), dict(near=True)),
    "near, light aircraft right": (LIGHT, dict(wind=wind(160, 10)), dict(near=True, right_pattern=True)),
    "fast climber": (PC12, {}, {}),
    "slow frame rate": (LIGHT, dict(wind=wind(110, 8)), {}),
}


def fly(name, verbose=False):
    base, extra, mission = CASES[name]
    plane = Plane(**{**base, **extra})
    log = []
    pilot = Pilot(Aircraft(base["vs0"], base["vs1"], flap_notches=base["notches"], **KNOWN.get(name, {})),
                  Mission(**mission), log=print if verbose else log.append)
    every = 6 if name == "slow frame rate" else 2       # control at 20 or 60 Hz, physics at 120 Hz
    airborne = "airborne" in extra
    limit, worst_alt, step = (400 if airborne else 1500), 0.0, 0
    fastest = low = high = 0.0
    climbing, weakest = 0.0, 9999.0     # ft/min between 60 and 300 ft, once the climb has settled
    pattern = plane.field + mission.get("pattern_height", 1000)
    controls = pilot.update(plane.state())
    while plane.t < limit and not pilot.result:
        plane.step(controls, 1 / 120)
        controls.trim = 0
        step += 1
        if step % every == 0:
            controls = pilot.update(plane.state())
        if not airborne and plane.ground and pilot.phase in ("CLIMB", "CIRCUIT", "FINAL"):
            return name, False, f"hit the ground in {pilot.phase}", log
        climbing = climbing + 1 / 120 if pilot.phase == "CLIMB" and not pilot.go_arounds else 0.0
        if climbing > 2.0 and plane.h < 90:
            weakest = min(weakest, plane.state().vs)
        if pilot.phase in ("CLIMB", "CIRCUIT") and plane.h > 30:
            fastest = max(fastest, plane.v / KT / pilot.ac.pattern)
            if pilot.phase == "CIRCUIT" and len(pilot._legs) < 3 and not mission.get("cruise_alt"):
                off = plane.field + plane.h / 0.3048 - pattern
                low, high = min(low, off), max(high, off)
        if airborne:
            worst_alt = max(worst_alt, abs(plane.h / 0.3048 - 2500))
    if airborne:
        ok = worst_alt < 150 and plane.max_bank < 32 and not pilot._legs
        return name, ok, f"altitude within {worst_alt:.0f} ft, bank max {plane.max_bank:.0f}", log
    if pilot.result != "landed and stopped":
        return name, False, f"ended in {pilot.phase}: {pilot.result}", log
    vs, x, y = pilot.touchdown
    _, stop_y = pilot._to_xy(plane.lat, plane.lon)
    ok = (vs > -400 and abs(y) < 8 and abs(stop_y) < 10 and 0 < x < 900
          and plane.max_bank < 32 and plane.min_ratio > 1.05 and fastest < 1.2 and high < 150 and weakest > 200
          # The small circuit comes down to 600 ft for the last turn, and saves a quarter of the time.
          and (plane.field + 450 < pattern + low < plane.field + 700 and plane.t < 540 if mission.get("near") else low > -150))
    return name, ok, (f"touchdown {vs:4.0f} ft/min, {x:3.0f} m along, {y:+.1f} m off centre, "
                      f"bank max {plane.max_bank:.0f}, slowest {plane.min_ratio:.2f} x stall, "
                      f"fastest {fastest:.2f} x circuit speed, height {low:+.0f}/{high:+.0f} ft, "
                      f"weakest climb {weakest:.0f}, {pilot.go_arounds} go-arounds, {plane.t / 60:.1f} min"), log


def new_altitude():
    """ATC gives another altitude while we fly the downwind leg of the destination: on to the corner, no circuit more."""
    for side in (1.0, -1.0):
        plane = Plane(**PC12, airborne=(2500, 120), hdg=250.0)
        there = Runway(plane.lat, plane.lon, 70.0, plane.field, 1500.0, 300.0)
        pilot = Pilot(Aircraft(60, 74.5, flap_notches=3, climb=130.0, turboprop=True), Mission(destination=there, pattern_height=1500.0), log=lambda *_: None)
        plane.step(pilot.update(plane.state()), 1 / 120)        # only now it has a speed over the ground
        pilot._begin_route(plane.state())
        pilot.m.right_pattern, pilot.pattern_alt = side > 0, plane.field + 1500.0
        off, _, base_x = pilot._circuit_shape()
        a = math.radians(pilot.course)
        x, y = base_x + 3500.0, off      # past the runway, and flying away from it
        plane.lat += (x * math.cos(a) - y * math.sin(a)) / 111132.0
        plane.lon += (x * math.sin(a) + y * math.cos(a)) / (111320.0 * math.cos(math.radians(plane.lat)))
        pilot._rejoin(plane.state(), straight_on=True)
        ends = [there for _, there, _ in pilot._legs]
        far = sum(math.dist(p, q) for p, q, _ in pilot._legs)
        direct = (x - base_x) + abs(off)
        if len(ends) != 2 or abs(ends[0][0] - base_x) > 1.0 or abs(ends[0][1] - off) > 1.0 or far > direct + 100.0:
            return "new altitude on downwind", False, f"side {side:+.0f}: {far:.0f} m instead of {direct:.0f}, by {ends}", []
    return "new altitude on downwind", True, f"{far:.0f} m left to the final, the shortest is {direct:.0f}", []


def new_route():
    """A clearance in the air with another route than the one we left with: its points, in its order, and nothing twice."""
    plane = Plane(**PC12, airborne=(3500, 120), hdg=230.0)
    lat, lon = plane.lat, plane.lon
    goal = Runway(lat - 0.9, lon - 1.7, 270.0, plane.field, 2500.0, 300.0)
    old, new = [(lat - 0.6, lon - 0.6), (lat - 0.8, lon - 1.3)], [(lat + 0.03, lon + 0.15), (lat - 0.1, lon + 0.16)]
    said = []
    pilot = Pilot(Aircraft(60, 74.5, flap_notches=3, climb=130.0, turboprop=True), Mission(destination=goal, waypoints=list(old), land=True), log=said.append)
    for _ in range(3):
        plane.step(pilot.update(plane.state()), 1 / 120)
    same = pilot.new_route(list(old))
    done, again = pilot.new_route(new + old, [(0.0, 0.0)] * 4), pilot.new_route(new + old, [(0.0, 0.0)] * 4)
    here, first, way = plane.state(), pilot._legs[0][1], [pilot._to_xy(*p) for p in new + old]
    ok = not same and done and not again and pilot._via == way[:len(pilot._via)] and math.dist(first, way[0]) < 1.0
    return "new route from ATC", ok, f"{len(pilot._via)} points, first leg {math.dist(pilot._to_xy(here.lat, here.lon), first) / 1000:.0f} km" if ok else \
        f"{same} {done} {again} first {first} of {way}, via {pilot._via}", said


def main():
    names = [a for a in sys.argv[1:] if a != "-v"]
    if "-v" in sys.argv:
        results = [fly(n, True) for n in names or CASES]
    else:
        # Leave half the cores to the game.
        with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
            results = list(pool.map(fly, names or CASES))
    if not names:
        results += [new_altitude(), new_route()]
    failed = 0
    for name, ok, text, log in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name:24} {text}")
        if not ok:
            failed += 1
            print("      " + "\n      ".join(log[-8:]))
    print(f"{len(results) - failed} of {len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
