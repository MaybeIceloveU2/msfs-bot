"""Is the runway long enough? The bot must work it out before the landing, and not land where it is not.

    python test_runway.py           all cases
    python test_runway.py NAME -v   one case, with the bot's own log
"""
import dataclasses
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import atc
import fly as bot
from flight_model import Plane
from jet import Jet, JetPilot
from pilot import Aircraft, KT, Mission, Pilot, State
from test_jet import GAME_737, JetPlane
from test_pilot import GAME_CARAVAN, wind

LAT, LON, FIELD = 13.9, 100.6, 300.0
NO_WIND = (0.0, 0.0)


def runway(length, heading=70.0):
    """The strip that starts at LAT, LON and runs along 070; from its other end if the heading says so."""
    a, there = math.radians(70.0), 0.0 if heading == 70.0 else length
    return atc.Runway(LAT + there * math.cos(a) / 111132.0, LON + there * math.sin(a) / (111320.0 * math.cos(math.radians(LAT))),
                      heading, FIELD + 4.0, length, 330.0)


# One that answers its elevator as lazily as the game's Pilatus PC-12 did at Pajares, where the sink rate swung by 400 ft/min.
GAME_PC12 = {**GAME_CARAVAN, "mass": 3500, "vs0": 58, "vs1": 78, "area": 25.8, "power": 900e3, "thrust": 14000, "trim_step": 0.4, "notches": 3,
             "measured": {**GAME_CARAVAN["measured"], "elev": 55}}


def tail(kt):
    return wind(250, kt)


# aircraft, length of the runway, wind, what else happens, what must come of it
CASES = {
    "737, calm": ("jet", 2100, NO_WIND, {}, "lands"),
    "737, tailwind": ("jet", 2100, tail(18), {}, "circles"),
    "737, tailwind, long runway": ("jet", 3200, tail(18), {}, "lands"),
    "737, the wind drops": ("jet", 2100, tail(18), {"calm_after": 1}, "lands"),
    "737, ATC turns the runway round": ("jet", 2100, tail(18), {"other_way": True}, "lands"),
    "737, told to land anyway": ("jet", 2100, tail(18), {"any_length": True}, "lands"),
    "Caravan, calm": ("prop", 1100, NO_WIND, {}, "lands"),
    "Caravan, tailwind": ("prop", 1100, tail(15), {}, "lands"),          # by landing short
    "Caravan, tailwind, too short even so": ("prop", 560, tail(15), {}, "circles"),
    "Caravan, the tailwind drops low down": ("prop", 1100, tail(18), {"calm_below": 500.0}, "lands"),
    "Caravan, short strip": ("prop", 497, NO_WIND, {}, "lands"),
    "Caravan, short strip, crosswind": ("prop", 497, wind(160, 10), {}, "lands"),
    "Caravan, short strip, tailwind": ("prop", 497, tail(5), {}, "circles"),
    "PC-12, calm": ("pc12", 1100, NO_WIND, {}, "lands"),
    "PC-12, tailwind": ("pc12", 1100, tail(8), {}, "lands"),
    "PC-12, short strip behind a ridge": ("pc12", 546, NO_WIND, {"glide": 4.5}, "lands"),
    "PC-12, grass": ("pc12", 1100, NO_WIND, {"soft": True}, "lands"),
    "Caravan, grass strip": ("prop", 560, NO_WIND, {"soft": True}, "lands"),
    "Caravan, grass too short": ("prop", 400, NO_WIND, {"soft": True}, "circles"),
    "PC-12, after a skip": ("skip", 1300, NO_WIND, {}, "lands"),
    "PC-12, after a skip, the game wants the other end": ("skip", 1300, NO_WIND, {"asked": 250.0}, "lands"),
    "PC-12, after a skip, told to climb": ("skip", 1300, NO_WIND, {"climb": FIELD + 9000.0}, "lands"),
    "Caravan, headwind": ("prop", 1000, wind(70, 12), {}, "lands"),
}


def skipped(name, length, blowing, asked=None, short=True, climb=None):
    """The Career's skip leaves us 3 km from the field, fast. A short way from there, or the game loses track of us."""
    log, there = [], runway(length)
    plane = Plane(**{**GAME_PC12, "lat": LAT + 0.01, "lon": LON - 0.025, "hdg": 190.0, "field": FIELD, "wind": blowing}, airborne=(2000.0, 200.0))
    pilot = Pilot(Aircraft(58, 78, climb=130, approach=78, flap_notches=3, turboprop=True, pitch_gain=2.5, reverse=True, brakes=1.1, drag=1e-3),
                  Mission(destination=there, land=True, cruise_alt=FIELD + 2000.0, short=short), log=log.append)
    pilot.ac.cruise = 180.0
    pilot.take_over(0.5)
    controls, step, far, top = pilot.update(plane.state()), 0, 0.0, 0.0
    while plane.t < 1500 and not pilot.result:
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2:
            continue
        if climb and step == 1200:          # an old order of the centre, as at Seething
            pilot.assign_altitude(climb)
        if asked and step == 3600:
            pilot.assign_runway(runway(length, asked), "25")
        controls = pilot.update(plane.state())
        far, top = max(far, math.hypot(*pilot._to_xy(plane.lat, plane.lon))), max(top, plane.h / 0.3048)
        if plane.ground and pilot.phase not in ("ROLLOUT", "FLARE"):
            return name, False, f"on the ground in {pilot.phase}", log
    good = pilot.result == "landed and stopped" and not pilot.go_arounds and abs(pilot.course - (asked or 70.0)) < 1 and plane.max_bank < 36 and top < 2600
    return name, good and plane.t < (720 if asked else 600), \
        f"{pilot.result} after {plane.t / 60:.1f} min, never more than {far / 1000:.1f} km away, bank {plane.max_bank:.0f}", log


def fly(name, verbose=False):
    kind, length, blowing, extra, wanted = CASES[name]
    if kind == "skip":
        return skipped(name, length, blowing, **extra)
    jet, log = kind == "jet", []
    a = math.radians(250.0)
    where = dict(lat=LAT + 12000 * math.cos(a) / 111132.0, lon=LON + 12000 * math.sin(a) / 108000.0, hdg=250.0, field=FIELD, wind=blowing)
    mission = Mission(pattern_height=3000.0 if jet else 1000.0, runway=dataclasses.replace(runway(length), soft=extra.get("soft", False)), land=True, any_length=extra.get("any_length", False),
                      glide=extra.get("glide", 0.0))
    say = print if verbose else log.append
    if jet:
        plane = JetPlane(airborne=(3000.0, 215.0), **where)
        pilot = JetPilot(Jet(**{**GAME_737, "weight": plane.m}), mission, log=say)
    elif kind == "pc12":
        plane = Plane(**{**GAME_PC12, **where}, airborne=(1000.0, 110.0))
        pilot = Pilot(Aircraft(58, 78, climb=130, approach=78, flap_notches=3, turboprop=True, pitch_gain=2.5, reverse=True, brakes=1.1, drag=1e-3),
                      mission, log=say)
    else:
        plane = Plane(**{**GAME_CARAVAN, **where}, airborne=(1000.0, 110.0))
        pilot = Pilot(Aircraft(50, 68, flap_notches=2, turboprop=True), mission, log=say)
    pilot.take_over(0.5)
    swings = []
    controls, step, circled, gear_out, turned = pilot.update(plane.state()), 0, 0.0, 0.0, False
    while plane.t < 4200 and not pilot.result and circled < 700:
        if extra.get("soft"):           # the brakes hold less on grass
            asked, controls.brake = controls.brake, controls.brake * pilot.ON_GRASS
        plane.step(controls, 1 / 60)
        if extra.get("soft"):
            controls.brake = asked
        controls.trim, step = 0, step + 1
        if step % 2:
            continue
        controls = pilot.update(plane.state())
        if plane.ground and pilot.phase not in ("ROLLOUT", "FLARE"):
            return name, False, f"on the ground in {pilot.phase}", log
        if kind == "pc12" and pilot.phase == "FINAL" and 100 < plane.h / 0.3048 < 400:
            swings.append(pilot._last.vs)
        if pilot.go_arounds >= extra.get("calm_after", 99):
            plane.we = plane.wn = 0.0
        if pilot.phase == "FINAL" and plane.h / 0.3048 < extra.get("calm_below", 0.0):
            plane.we = plane.wn = 0.0
        if pilot._holding and pilot.phase == "CIRCUIT":
            if extra.get("other_way") and not turned:
                turned = True
                pilot.assign_runway(runway(length, 250.0), "25")
                continue
            circled += 1 / 30
            gear_out += (1 / 30) * controls.gear_down
            if circled > 60 and abs(plane.h / 0.3048 - mission.pattern_height) > 250:
                return name, False, f"circles at {plane.h / 0.3048:.0f} ft", log
    if wanted == "circles":
        good = circled >= 700 and pilot.go_arounds == 2 and plane.t < 4200 and gear_out < 20
        return name, good, f"did not land: {pilot.go_arounds} approaches, circled for {circled / 60:.0f} min, {pilot.result}", log
    if pilot.result != "landed and stopped":
        return name, False, f"ended in {pilot.phase}: {pilot.result}", log
    if swings and max(swings) - min(swings) > 450.0:
        return name, False, f"the sink rate swings between {min(swings):.0f} and {max(swings):.0f} ft/min", log
    stop = pilot._to_xy(plane.lat, plane.lon)[0]
    times = {"calm_after": 1, "other_way": 2}
    good = stop < length and pilot.go_arounds == sum(n for k, n in times.items() if k in extra)
    return name, good, f"stopped at {stop:.0f} of {length} m, {pilot.go_arounds} approaches broken off", log


def sums():
    """The formula alone, against real landings in the game."""
    jet = lambda length, alt: (JetPilot(Jet(**{**GAME_737, "weight": 55565.0}), log=lambda text: None), atc.Runway(34.0, -111.0, 45.0, alt, length, 330.0))
    # Sedona, 29 December: stopped after 1549 m with 10 to 16 kt behind us, 92 ft uphill. It must never be thought long enough.
    pilot, sedona = jet(1558.5, 4752.0)
    assert "landing needs" in pilot.why_not(sedona) and pilot._length is None and pilot.ac.approach > 130
    pilot._use_runway(sedona)
    pilot._uphill = 92.0 / 1558.5
    bare = pilot.landing_distance(14.0 * KT / 1.5) / pilot.SPARE
    assert 1549 <= bare < 1800, bare
    assert pilot.landing_distance(-10 * KT) < pilot.landing_distance() < pilot.landing_distance(5 * KT) < pilot.landing_distance(10 * KT)
    pilot, normal = jet(2990.0, 1082.0)
    assert not pilot.why_not(normal)
    # Caravan: 277 to 434 m from the touchdown to a stop, on runways where it touched down at 35 to 42 m/s.
    small = Pilot(Aircraft(50, 68, flap_notches=2, turboprop=True), log=lambda text: None)
    small._use_runway(atc.Runway(34.0, 132.0, 90.0, 20.0, 2000.0, 200.0))
    assert not small.too_short(10 * KT) and small.landing_distance() < 1100
    small._use_runway(atc.Runway(34.0, 132.0, 90.0, 20.0, 350.0, 200.0))
    assert not small._short and small.aim == 200.0 and small.ac.approach == 85.0        # nothing helps here: as usual
    assert "without wind" in small.too_short() and "tailwind" in small.too_short(3.0) and "headwind" in small.too_short(-3.0)
    small._use_runway(atc.Runway(34.0, 132.0, 90.0, 20.0, 497.0, 200.0))
    assert small._short and not small.too_short() and "tailwind" in small.too_short(3.0) and small.aim == 90.0 and small.ac.approach == 85.0
    small._use_runway(atc.Runway(34.0, 132.0, 90.0, 20.0, 2000.0, 200.0))
    assert not small._short and small.ac.approach == 85.0 and small.aim == 200.0
    small._use_runway(atc.Runway(34.0, 132.0, 90.0, 20.0, 350.0, 200.0))
    small.m.any_length = True
    assert not small.too_short()
    hard, soft = (atc.Runway(34.0, 132.0, 90.0, 20.0, 2000.0, 200.0, soft=s) for s in (False, True))
    small.m.any_length = False
    small._use_runway(hard)
    need = small.landing_distance()
    small._use_runway(soft)
    assert 1.1 * need < small.landing_distance() < 1.6 * need and bot.other_end(soft).soft
    # The take-off: more of the runway on grass and with the wind behind us, never more than there is.
    class Field:
        enough = 650.0
    for length, wind_now, grass, want in ((2000, (70.0, 0.0), False, 650), (2000, (70.0, 0.0), True, 845), (2000, (250.0, 8.0), False, 786),
                                          (800, (250.0, 8.0), True, 710), (600, (70.0, 0.0), True, 650)):
        field = Field()
        bot.with_tailwind(field, (0.0, 0.0, 250.0 - 180.0, float(length), 20.0), wind_now, {"runways": [{"length": length, "heading": 250.0, "soft": grass}]})
        assert abs(field.enough - want) < 1.0, (length, wind_now, grass, field.enough)
    # ATC may not send us to a runway that is too short, and says it only once.
    said = []
    pilot = JetPilot(Jet(**{**GAME_737, "weight": 55565.0}), Mission(runway=runway(3000), land=True), log=said.append)
    pilot.take_over(0.5)
    pilot.update(JetPlane(airborne=(3000.0, 215.0), lat=LAT, lon=LON, hdg=250.0, field=FIELD).state())
    course = pilot.course
    for _ in range(2):
        pilot.assign_runway(runway(1500, 250.0), "25")
    assert pilot.course == course and pilot._length == 3000 and sum("not going there" in text for text in said) == 1
    return "the formula", True, "agrees with the real landings", []


def orders():
    """Kunming lies at 6,100 ft: an order to climb to 5,000 ft on the way there is flown, one to come down below the field is not."""
    for now, told, flown in ((4000.0, 5000.0, True), (9000.0, 5000.0, False), (9000.0, 8000.0, True)):
        pilot = Pilot(Aircraft(58, 78), Mission(destination=runway(1600), land=True), log=lambda _: None)
        pilot.airborne_start, pilot.phase, pilot.alt0, pilot.pattern_alt = False, "CIRCUIT", 6107.0, now
        pilot._last = State(0.0, LAT, LON, now, 3000.0, 0.0, 0.0, 70.0, 150.0, 150.0, 0.0, 70.0, 25.0, False)
        pilot._clear_of_hills = lambda: (None, 0.0)
        pilot.assign_altitude(told)
        assert (pilot.pattern_alt == told) == flown, (now, told, pilot.pattern_alt)


def main():
    orders()
    names = [a for a in sys.argv[1:] if a != "-v"]
    if "-v" in sys.argv:
        results = [fly(n, True) for n in names or CASES]
    else:
        with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
            results = ([] if names else [sums()]) + list(pool.map(fly, names or CASES))
    for name, ok, text, log in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name:32} {text}")
        if not ok:
            print("      " + "\n      ".join(log[-12:]))
    print(f"{sum(r[1] for r in results)} of {len(results)} passed")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
