"""Small checks of what the radio module understands."""
from atc import ASK_LANDING, ASK_TAKEOFF, interpret, lets_down, lets_land, names_for, paragraphs, radio_window, runway_from, squeeze
import screen
from pilot import wrap

assert interpret("IRW, please expedite your climb 1 5,000 ft.") == {"altitude": 15000}      # as the screen reader gave it
assert interpret("ASXGS, climb and maintain 3,500") == {"altitude": 3500}
assert interpret("descend and maintain 2,O00 feet") == {"altitude": 2000}
assert interpret("turn left heading 270, maintain 2500") == {"heading": 270, "altitude": 2500}
assert interpret("QNH 1022 Turn left heading 1 05")["heading"] == 105
wants = interpret("QNH 988 Turn right heading 01 0, proceed on course, Climb and maintain 12,000 ft")
assert wants == {"altitude": 12000, "own_way": True}, wants
assert interpret("turn right heading 70 5 miles from VIN")["heading"] != 705
assert lets_land("Cessna 115, cleared to land runway 27") and lets_land("cleared visual approach runway 27")
assert not lets_land("Cessna JA7115, is cleared to Hamamatsu airport as filed. Squawk 0102.") and not lets_land("Maintain present altitude.")
assert not lets_down("Cessna 115, you can cancel IFR. Continue VFR to your destination.")
assert not lets_down("Cessna 115, you are 800 ft below your assigned altitude. Climb and maintain 14,000 ft Altimeter 3008")
assert not lets_down("Cessna JA7115, is cleared to Hamamatsu airport as filed. Squawk 0102.")
assert all(map(lets_down, ("descend and maintain 5,000", "cleared visual approach runway 27", "IFR cancellation received, squawk VFR",
                           "cleared to land runway 27", "enter left downwind runway 27", "Your IFR flight plan is cancelled")))
assert interpret("maintain 120 knots until final") == {}
assert interpret("Go around, traffic on the runway") == {"go_around": True}
assert interpret("hold short of runway 20R") == {"hold": True}
assert interpret("taxi to and hold short of runway 27 using taxiway E") == {"taxi": True}
assert interpret("cleared to land runway 20R, wind 120 at 3") == {}
assert "XGS" in names_for({"callsign": "ASXGS"}) and squeeze("X-ray Golf Sierra") in names_for({"callsign": "ASXGS"})
assert names_for({"callsign": ""}) == set()
assert paragraphs([dict(text="go around", x=10, y=40, r=90, h=14), dict(text="ASXGS, Tower,", x=10, y=20, r=110, h=14),
                   dict(text="FUEL", x=900, y=30, r=950, h=14)]) == ["ASXGS, Tower, go around", "FUEL"]

# As read from the game: parked at the start of Suvarnabhumi 20R.
v = dict(selected=1, rw_len=4247.137, rw_hdg=194.3456, rw_x=2.417, rw_y=0.03, rw_z=-2102.975, td_z=-313.16,
         lat=13.701, lon=100.73862, alt=8.07)
r = runway_from(v)
north, east = (r.lat - v["lat"]) * 111132, (r.lon - v["lon"]) * 111320 * 0.9715
assert 19 < north < 22 and abs((north ** 2 + east ** 2) ** 0.5 - 20.7) < 0.5, (north, east)
assert abs(r.aim - 333.8) < 0.5 and wrap(r.heading - 194.35) < 0.01 and abs(r.alt - 7.97) < 0.05
assert runway_from({**v, "selected": 0}) is None and runway_from(None) is None

# The game's radio window, as the text reader gave it at Don Mueang.
def line(text, x, y, h=14):
    return dict(text=text, x=x, y=y, r=x + 8 * len(text), h=h, radio=True)
shown = [line("Communication", 1428, 317), line("DON MUEANG - 121.900 MHz", 1394, 389), line("You", 1579, 450),
         line("Ground, Cessna ASXGS, taxi to", 1579, 471, 17), line("parking.", 1579, 492, 18), line("DON MUEANG", 1440, 540),
         line("Cessna ASXGS, taxi to general", 1440, 560), line("aviation parking using taxiway A", 1440, 581),
         line("DON MUEANG", 1440, 671, 13), line("Cessna XGS, acknowledge last", 1440, 691), line("transmission.", 1440, 712),
         line("1 - Acknowledge Taxi Clearance", 1398, 740), line("2 - Say Again", 1398, 773)]
assert radio_window(shown + [dict(text="FLAPS", x=1588, y=919, r=1702, h=12)]) == (
    ["You Ground, Cessna ASXGS, taxi to parking.", "DON MUEANG Cessna ASXGS, taxi to general aviation parking using taxiway A",
     "DON MUEANG Cessna XGS, acknowledge last transmission."], {1: "Acknowledge Taxi Clearance", 2: "Say Again"}), radio_window(shown)
assert radio_window([dict(text="FLAPS", x=1588, y=919, r=1702, h=12)]) is None
assert not any(ASK_LANDING.search(o) for o in ("Request Taxi to Gates", "[ Tune Bangkok ATIS on 118.550 ]", "Request power supply", "Say Again"))
assert ASK_LANDING.search("Request Full Stop Landing") and ASK_TAKEOFF.search("Request Takeoff Clearance")

# Windows may still hold a picture open: the reader must take another file, not go deaf.
held, tries = {"b", "c"}, []
def capture(path, area=None, zoom=1):
    tries.append(path)
    if path in held:
        raise OSError(22, "Invalid argument")
    return 1920, 1080
real, screen.capture = screen.capture, capture
reader = screen.Reader.__new__(screen.Reader)
reader.paths, reader._turn = ["a", "b", "c", "d"], 0
assert reader._picture((0, 0, 9, 9), 2) == ("d", (1920, 1080)) and tries == ["b", "c", "d"], tries
screen.capture = real
print("ok   radio and runway checks")

# After the landing at Saga: ground is on the frequency we are on already, so stay there.
from atc import GROUND_ON, Radio
assert GROUND_ON.search("SAGA Cessna XGS, contact ground on 126.2.")[1] == "126.2" and not GROUND_ON.search("Contact tower on 122.7 when ready.")
class Sim:
    def __init__(self): self.sent = []
    def subscribe(self, _): return 0
    def event(self, name, value=0): self.sent.append((name, value))
for named, on, first in ((126.2, 126.2, []), (None, 126.2, []), (126.2, 118.025, [126200000]), (None, 122.7, [118025000])):
    sim = Sim()
    r = Radio(sim, log=lambda *_: None)
    r.ground, r.named_ground, r.menu = [118.025, 126.2], named, {1: "[ Tune Nagasaki Ground on 121.600 ]"}
    r._tune_ground(100.0, {"frequency": on})
    r._tune_ground(115.0, {"frequency": on})
    assert [v for _, v in sim.sent] == first, (named, on, sim.sent)
    r._tune_ground(141.0, {"frequency": 126.2 if first != [118025000] else 118.025})
    assert len(sim.sent) == len(first) + 1, (named, on, sim.sent)

# Dalian: the second order differs from the first only in its number.
assert interpret("DALIAN IRW, please expedite your descent 2100 ft.") == {"altitude": 2100} and lets_down("please expedite your descent 2100 ft.")
r = Radio(Sim(), log=lambda *_: None)
high, low = ((squeeze(f"DALIAN IRW, Descend and maintain {n} ft"), n) for n in (5900.0, 2100.0))
assert [r._new(f, t, n) for t, (f, n) in enumerate((high, high, low, high, low, low, high))] == [True, False, False, False, True, False, False]
assert [r._new(squeeze("DALIAN IRW, Descend and maintain 5000 ft"), t, 5000.0) for t in (8, 40)] == [False, False]       # misread now and then

# Under instrument rules ATC hands us from station to station (menus as read at Kagoshima).
assert interpret("Cessna 506, turn right heading 070, descend and maintain 5,000") == {"heading": 70, "altitude": 5000}
assert interpret("fly heading 070, maintain 3,600 until established, cleared ILS runway 10 approach") == {"altitude": 3600, "own_way": True}
assert interpret("Kagoshima Departure, Altimeter 2992, radar contact, continue to OVSID.") == {"own_way": True}
sim = Sim()
r = Radio(sim, log=lambda *_: None)
r.ifr = True
class Up:
    phase = "CIRCUIT"
up, v = Up(), dict(towered=0, cleared_takeoff=1, cleared_landing=0, lat=32.0, lon=130.7, frequency=118.2)
def offer(now, *options):
    r.menu = {i + 1: o for i, o in enumerate(options)}
    before = len(sim.sent)
    r._answer(up, now, v)
    return [n for n, _ in sim.sent[before:]]
assert offer(0.0, "[ Tune Kagoshima ATIS on 127.050 ]", "[ Tune Kagoshima Departure on 120.100 ]") == []
assert offer(5.0, "[ Tune Kagoshima ATIS on 127.050 ]", "[ Tune Kagoshima Departure on 120.100 ]") == ["ATC_MENU_2"]
assert offer(8.0, "Contact Kagoshima Departure") == ["ATC_MENU_1"]
assert offer(20.0, "Acknowledge Handoff", "Say Again") == [] and offer(24.0, "Acknowledge Handoff", "Say Again") == ["ATC_MENU_1"]
assert offer(40.0, "Request Altitude Increase", "Cancel IFR") == []
# Never back to the tower we came from, however long its offer stays in the menu.
r.behind = [120.5]
assert offer(41.0, "[ Tune San Francisco Tower on 120.500 ]") == [] and offer(49.0, "[ Tune San Francisco Tower on 120.500 ]") == []
assert offer(50.0, "[ Tune Los Angeles Tower on 128.200 ]") == [] and offer(55.0, "[ Tune Los Angeles Tower on 128.200 ]") == ["ATC_MENU_1"]
r.ifr, r.behind = False, []
assert offer(50.0, "[ Tune Kagoshima Departure on 120.100 ]") == [] and offer(60.0, "[ Tune Kagoshima Departure on 120.100 ]") == []

# Haneda: the tower said "hold short", and its menu offered nothing more. The bot must not leave for the other tower.
def tower_queue(minutes, after=("[ Tune Tokyo Ground on 121.700 ]", "[Ground Services]"), moved=None):
    sim = Sim()
    r = Radio(sim, log=lambda *_: None)
    r.departure, r.ground = [118.575, 118.725], [121.7]
    ready = type("P", (), dict(phase=None))()
    for now in range(int(minutes * 60)):
        offered = ("Request Takeoff Clearance VFR from Tokyo Tower",) if now < 12 else after
        r.menu = {i + 1: o for i, o in enumerate(offered)}
        r._answer(ready, float(now), dict(towered=1, cleared_takeoff=0, cleared_landing=0, frequency=moved if moved and now > 60 else 118.575))
    return [e for e in sim.sent if e[0] != "ATC_MENU_1"], len([e for e in sim.sent if e[0] == "ATC_MENU_1"])
assert tower_queue(4) == ([], 1), tower_queue(4)
assert set(tower_queue(2, moved=118.725)[0]) == {("COM_RADIO_SET_HZ", 118575000)}
assert tower_queue(7)[0]        # five minutes without a word: look for another
# Started again at the hold line: the tower ground names has us in its queue already, and offers nothing.
sim = Sim()
r = Radio(sim, log=lambda *_: None)
r.departure, on = [118.575, 118.725], 124.35
for now in range(200):
    r.menu = {1: "[Tune Tokyo Tower on 118.5751"} if on != 118.575 else {1: "[ Tune Tokyo Ground on 121.700 ]"}
    r._find_tower(float(now), {"frequency": on})
    on = 118.575 if sim.sent else on
assert sim.sent == [("ATC_MENU_1", 0)], sim.sent
# Ground has not let us go yet: ask for the way out we want, not for each in turn.
from atc import ASK_OUT, ASK_PATTERN
for leaving, number in ((ASK_PATTERN, "ATC_MENU_1"), (ASK_OUT, "ATC_MENU_2")):
    sim = Sim()
    r = Radio(sim, log=lambda *_: None)
    r.leaving, r.menu = leaving, {1: "Request Taxi - Remain in Pattern", 2: "Request Taxi - Depart Straight Out"}
    for now in range(20):
        r._find_tower(float(now), {"frequency": 121.7})
    assert {n for n, _ in sim.sent} == {number}, sim.sent
print("ok   waits with the tower that has us in its queue")

# In the Career we say nothing to ATC by ourselves: no choice from the menu, no tuning, no key. steps.py presses Enter.
def career(phase, menu, times, **more):
    sim = Sim()
    r = Radio(sim, log=lambda *_: None)
    r.career = r.ifr = True
    r.tower, r.other_towers = (128.2, 33.9, -118.4), [132.85]
    for key, value in more.items():
        setattr(r, key, value)
    p = type("P", (), dict(phase=phase))()
    for now in times:
        r.menu = {i + 1: o for i, o in enumerate(menu)}
        r._answer(p, now, dict(towered=1, cleared_takeoff=0, cleared_landing=0, lat=33.95, lon=-118.5, frequency=120.5))
    return [n for n, _ in sim.sent], r
near = ("[ Tune San Francisco Tower on 120.500 ]", "[ Tune Los Angeles Tower on 128.200 ]", "Request IFR Clearance", "[Ground Services]")
for phase in ("CRUISE", "CIRCUIT"):
    assert career(phase, near, range(0, 300))[0] == []
    assert career(phase, ("Acknowledge Handoff", "Say Again"), range(0, 300))[0] == []
assert career(None, ("Request Takeoff Clearance", "[Ground Services]"), range(0, 300))[0] == []
assert career("ROLLOUT", ("[ Tune Los Angeles Ground on 121.750 ]",), range(0, 90), want_taxi=ASK_TAKEOFF, ground=[121.4])[0] == []
sent, r = career("ROLLOUT", ("Request Taxi", "Acknowledge Taxi Clearance"), range(0, 90), want_taxi=ASK_TAKEOFF)
assert (sent, r.taxi_given) == ([], True)
r.menu, r._blind = None, 5.0        # ATC spoke, but the menu is not to be seen
r._answer(None, 40.0, {})
assert not r.sim.sent
for is_career, flown in ((True, []), (False, [8000.0])):       # an altitude that nobody spoke
    r, got = Radio(Sim(), log=lambda *_: None), []
    r.career = is_career
    r.poll = lambda: dict(cleared_takeoff=0, cleared_landing=0, station="RJAZ", station_type="TWR", frequency=127.3, altitude=8000.0, alt=7000.0,
                          landing_rw="", takeoff_rw="", towered=1, magvar=0.0)
    r._work_window = r._answer = lambda *_: None
    r.step(type("P", (), dict(phase="CIRCUIT", assign_altitude=lambda _, alt: got.append(alt)))(), 5.0)
    assert got == flown, (is_career, got)
print("ok   in the Career we say nothing to ATC by ourselves")

# After a skip in the Career the game placed "runway 01R" some 2 km beside the real one while we turned: keep to the route's.
for is_career, flown in ((True, []), (False, ["01R"])):
    r, got = Radio(Sim(), log=lambda *_: None), []
    r.career = is_career
    r.poll = lambda: dict(cleared_takeoff=0, cleared_landing=0, station="ZGBH", station_type="CTAF", frequency=122.9, altitude=0.0, alt=2030.0,
                          landing_rw="01R", takeoff_rw="", towered=0, magvar=0.0, selected=1.0, rw_len=3189.0, rw_hdg=11.1, rw_x=3000.0,
                          rw_y=-600.0, rw_z=2000.0, td_x=3000.0, td_y=-600.0, td_z=700.0, lat=21.55, lon=109.28)
    r._work_window = r._answer = lambda *_: None
    r.step(type("P", (), dict(phase="CIRCUIT", assign_runway=lambda _, runway, name: got.append(name)))(), 5.0)
    assert got == flown, (is_career, got)
print("ok   in the Career the route names the runway")

# After "services terminated" the game's altitude wanders (1500, 2004, 1754 ft on the way to Don Mueang): nobody ordered it.
def let_go(words):
    said = [dict(text=words, x=100, y=100, r=600, h=20)]
    r, got = Radio(Sim(), reader=type("R", (), dict(error=None, latest=(1, said, (1920, 1080))))(), log=lambda *_: None), []
    v = dict(cleared_takeoff=0, cleared_landing=0, station="VTBD", station_type="TWR", frequency=118.1, altitude=0.0, alt=2000.0,
             landing_rw="", takeoff_rw="", towered=1, magvar=0.0, callsign="ASXGS")
    r.poll = lambda: dict(v)
    r._work_window = r._answer = lambda *_: None
    p = type("P", (), dict(phase="CIRCUIT", assign_altitude=lambda _, alt: got.append(alt)))()
    for now, v["altitude"] in ((5.0, 0.0), (10.0, 1500.0), (20.0, 2004.0)):
        r.step(p, now)
    return got
assert let_go("SURVANABHUMI XGS, ATC services terminated. Good day.") == []
assert let_go("SURVANABHUMI XGS, traffic is a Boeing 737. Good day.") == [1500.0, 2004.0]
print("ok   an altitude nobody ordered after ATC has let us go")
