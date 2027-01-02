"""Checks for the drive to parking: the way over the map, and the driving itself. Needs no game."""
import math
import sys
from dataclasses import replace

import fly
import taxi
from pilot import State, clamp, wrap

LAT, LON = 13.9, 100.6


def airport():
    """A runway to the north, a taxiway beside it on the left, a second runway on the right, and ramps."""
    nodes, paths = [], []
    def line(points, kind=taxi.PATH):
        first = len(nodes)
        nodes.extend(points)
        paths.extend((kind, i, i + 1) for i in range(first, len(nodes) - 1))
        return list(range(first, len(nodes)))
    rw = line([(0, y) for y in range(0, 3001, 300)], taxi.RUNWAY)
    tw = line([(-150, y) for y in range(0, 3001, 150)])
    for k in (3, 6):                                                    # two exits, bending gently
        a = line([(-20, 300 * k + 60), (-60, 300 * k + 130), (-120, 300 * k + 150)])
        paths += [(taxi.PATH, rw[k], a[0]), (taxi.PATH, a[-1], tw[2 * k + 1])]
    apron = line([(-150, 900), (-230, 900), (-230, 960), (-230, 1020), (-230, 1080)])
    paths.append((taxi.PATH, tw[6], apron[0]))
    right = line([(60, 900), (150, 900), (340, 900)])                   # over the other runway: forbidden
    paths.append((taxi.PATH, rw[3], right[0]))
    spots = [taxi.Spot(-265, 960, 3, 12, 270, "A"), taxi.Spot(-265, 1020, 3, 12, 270, "B"),
             taxi.Spot(-265, 1080, 2, 5, 270, "too small"), taxi.Spot(-195, 1020, 9, 30, 90, "airline gate"),
             taxi.Spot(340, 930, 3, 12, 0, "beyond the other runway")]
    paths += [(taxi.PARKING, apron[2], 0), (taxi.PARKING, apron[3], 1), (taxi.PARKING, apron[4], 2),
              (taxi.PARKING, apron[3], 3), (taxi.PARKING, right[-1], 4)]
    return taxi.Ground(LAT, LON, nodes, paths, spots, [(0, 1500, 0.0, 3000, 50), (220, 1500, 0.0, 3000, 45)])


class Car:
    """The Caravan on the ground, as measured in the game."""
    def __init__(self, x, y, hdg, turn=5.3, creep=0.2, power=2.0, spool=1.2):
        self.x, self.y, self.hdg, self.v, self.t = x, y, hdg, 0.0, 0.0
        self.rud = self.lever = self.brake = 0.0
        self.turn, self.creep, self.power, self.spool = turn, creep, power, spool

    def step(self, c, dt):
        self.t += dt
        self.rud += (c.rudder - self.rud) * dt / 0.35
        self.lever += (c.lever - self.lever) * dt / self.spool
        self.brake += (c.brake - self.brake) * dt / 0.15
        self.v += (self.creep + 1.1 * self.lever / 30) * dt
        self.v = max(0.0, self.v - self.power * self.brake * dt)
        self.hdg += self.turn * self.rud * self.v * dt
        h = math.radians(self.hdg)
        self.x += self.v * math.sin(h) * dt
        self.y += self.v * math.cos(h) * dt

    def state(self):
        h = math.radians(self.hdg)
        return State(self.t, LAT + self.y / 111132, LON + self.x / 111320 / math.cos(math.radians(LAT)), 0, 0, 0, 0,
                     self.hdg % 360, 0, 0, 0, self.v * math.sin(h), self.v * math.cos(h), True)


def test_big():
    """The 737: weak brakes, slow engines. It must stop at the hold line: 8 m too far put its nose on the line."""
    g = taxi.Ground(LAT, LON, [], [], [], [])
    for bend in (0, 25, 90):
        a = math.radians(bend)
        points = [(0, 0), (0, 400), (45 * math.sin(a), 400 + 45 * math.cos(a))]
        for power, creep in ((0.7, 0.12), (0.55, 0.15), (1.2, 0.05)):
            car = Car(0, 0, 0, 4.7, creep, power, 3.0)
            t = taxi.Taxi(g, points, taxi.Spot(*points[-1], taxi.HOLD, 0.0, 0.0, "the hold line"), 35.9, log=lambda text: None)
            while not t.result and car.t < 600:
                c = t.update(car.state())
                for _ in range(4):
                    car.step(c, 1 / 120)
            a2 = math.radians(car.hdg)
            over = (car.x - points[-1][0]) * math.sin(a2) + (car.y - points[-1][1]) * math.cos(a2)
            print(f"  737, bend {bend}, brakes {power}: {t.result}, {over:+.1f} m from the line, {t.worst:.1f} m beside the way, {car.t:.0f} s")
            assert t.result == taxi.ARRIVED[taxi.HOLD] and -2.0 < over < 1.0 and t.worst < 5.0, (bend, power)
    # Seen at Los Angeles: idle engines did not keep it rolling. After slowing down for somebody the lever stayed
    # at 7.6%, and it crept along at 4 kt.
    points = [(0, 0), (0, 1500)]
    car, fastest = Car(0, 0, 0, 4.7, -0.277, 0.7, 3.0), 0.0
    t = taxi.Taxi(g, points, taxi.Spot(*points[-1], taxi.HOLD, 0.0, 0.0, "the hold line"), 35.9, log=lambda text: None)
    while not t.result and car.t < 1500:
        t.hold = 60 < car.t < 66
        c = t.update(car.state())
        for _ in range(4):
            car.step(c, 1 / 120)
        fastest = max(fastest, car.v)
    print(f"  737, engines weaker than thought: {t.result}, {car.y - 1500:+.1f} m from the line, {fastest:.1f} m/s, {car.t:.0f} s")
    assert t.result == taxi.ARRIVED[taxi.HOLD] and -2.0 < car.y - 1500 < 1.0 and car.t < 330 and fastest < 8.0


def drive(ground, car, things=(), span=15.9, watch=None):
    s = car.state()
    way, spot = taxi.plan(ground, s.lat, s.lon, s.hdg, span, things)
    t = taxi.Taxi(ground, way, spot, span, log=lambda text: None)
    fastest, sidewise = 0.0, 0.0
    while not t.result and car.t < 1500:
        c = t.update(car.state())
        for _ in range(4):
            car.step(c, 1 / 120)
        fastest, sidewise = max(fastest, car.v), max(sidewise, car.v ** 2 * math.radians(abs(car.turn * car.rud)))
        if watch:
            watch(car, t)
    gap = math.hypot(car.x - spot.x, car.y - spot.y)
    print(f"  {len(t.way)} m to {spot.name}: {t.result}, {car.t:.0f} s, {gap:.1f} m from the middle, "
          f"at most {t.worst:.1f} m off the line, {fastest:.1f} m/s, sideways {sidewise:.1f} m/s2")
    return t, spot, gap, fastest, sidewise


def main():
    g = airport()
    for hdg, x, turn, creep in ((0, 0, 5.3, 0.2), (33, 14, 5.3, 0.2), (-20, -10, 5.3, 0.2), (0, 5, 4.5, 0.0), (0, 0, 8.0, 0.35)):
        t, spot, gap, fastest, side = drive(g, Car(x, 700, hdg, turn, creep))
        assert t.result == "parked at A" and gap < 1.5 and t.worst < 5 and 9 < fastest < 11.5 and side < 1.3, (hdg, turn)
    # The first spot is taken: take the next. All taken: say so, and never cross the other runway.
    taken = [taxi.Thing(-265, 960, 6)]
    assert drive(g, Car(0, 700, 0), taken)[1].name == "B"
    try:
        s = Car(0, 700, 0).state()
        taxi.plan(g, s.lat, s.lon, 0, 15.9, taken + [taxi.Thing(-265, 1020, 6)])
        raise SystemExit("drove to a spot that is taken, too small, a gate, or over the other runway")
    except taxi.NoWay:
        pass
    # Oita: 7 m circles, 24 m apart, are enough for our 15.9 m wings; 20 m apart, or 6 m circles, are not.
    row = lambda gap, r: taxi.Ground(LAT, LON, [], [], [taxi.Spot(0, gap * n, 2, r, 0, str(n)) for n in range(3)], [])
    for gap, r, fits in ((24, 7.0, True), (17, 7.0, False), (24, 6.0, False), (17, 8.0, True)):
        g2 = row(gap, r)
        assert taxi.roomy(g2, g2.spots[1], 7.95) == fits, (gap, r)
    # Landed long: the later exit, and back along the taxiway.
    assert drive(g, Car(0, 1500, 0))[0].result == "parked at A"

    # Somebody crosses in front: stop well clear, then go on.
    nearest = [99.0]
    def crossing(car, t):
        t.things = [taxi.Thing(-150, 1000, 6)] if car.t < 150 else []
        if t.things:
            nearest[0] = min(nearest[0], math.hypot(car.x + 150, car.y - 1000))
    t, *_ = drive(g, Car(0, 700, 0), watch=crossing)
    assert t.result.startswith("parked") and nearest[0] > 16, nearest
    def blocked(car, t):
        t.things = [taxi.Thing(-150, 1000, 6)]
    assert drive(g, Car(0, 700, 0), watch=blocked)[0].result == "something is in the way"

    # Somebody stands on the runway we have just landed on: seen in time, although we roll faster there.
    nearest[0] = 999.0
    def ahead(car, t):
        t.things = [taxi.Thing(0, 930, 6)] if car.t < 120 else []
        if t.things:
            nearest[0] = min(nearest[0], math.hypot(car.x, car.y - 930))
    t, *_ = drive(g, Car(0, 500, 0), watch=ahead)
    assert t.result.startswith("parked") and nearest[0] > 16, nearest

    # What the game tells about the traffic is a second old, and shows us where we were. That is no reason to brake.
    trail = []
    def echo(car, t):
        s = car.state()
        trail.append((s.lat, s.lon, car.v / 0.5144, 38.7))
        t.things = taxi.things_around(g, {2: [trail[max(0, len(trail) - 36)]], 5: []}, s.lat, s.lon, car.v)
    alone, seen = drive(g, Car(0, 100, 0), span=11.8)[3], drive(g, Car(0, 100, 0), span=11.8, watch=echo)[3]
    assert seen > alone - 0.3 > 9.0, (alone, seen)
    here = Car(0, 700, 0).state()
    row = [(LAT + y / 111132, LON, v, 38.7) for y, v in ((694, 12.0), (715, 12.0), (680, 0.0))]
    assert len(taxi.things_around(g, {2: row}, here.lat, here.lon, 6.0)) == 2       # only that one is us

    # A runway to cross: wait while somebody lands on it, then go.
    cross = [(150.0, 900.0), (340.0, 900.0), (340.0, 930.0)]
    def landing(car, t):
        t.things = [taxi.Thing(220, max(1500 - 40 * car.t, -900), 12, 70)] if car.t < 60 else []
        if car.t < 60:
            assert car.x < 185, "drove onto a runway in use"
    car = Car(150, 900, 90)
    t = taxi.Taxi(g, cross, g.spots[4], 15.9, log=print)
    while not t.result and car.t < 600:
        landing(car, t)
        c = t.update(car.state())
        for _ in range(4):
            car.step(c, 1 / 120)
    assert t.result == "parked at beyond the other runway" and car.t > 60, (t.result, car.t)

    # The game's own route, as it writes it down; it starts at our spot, behind our tail.
    route = "TaxiRouteAirport=TEST\nTaxiRoute.0=%d,%d,2,0,-1\nTaxiRoute.1=%d,%d,1,0,-1\nTaxiRoute.2=%d,%d,1,0,-1\nTaxiRoute.3=%d,%d,1,0,-1\nParkingIndex=1\n"
    first = next(i for i, p in enumerate(g.paths) if p[0] == taxi.PARKING)
    a, b = g.paths[first][1], g.paths[first + 1][1]
    lane = next(i for i, p in enumerate(g.paths) if p[1:] == (a, b))
    text = route % (first, len(g.nodes), lane, a, lane, b, first + 1, b)
    points, spot = taxi.game_route(text, "TEST", g)
    assert spot.name == "B" and points[0] == (-265, 960) and points[-1] == (-265, 1020), (points, spot)
    out = taxi.game_route("TaxiRouteAirport=TEST\nTaxiRoute.0=%d,%d,2,0,-1\nTaxiRoute.1=%d,%d,1,0,-1\nParkingIndex=-1\n" % (lane, b, lane, a), "TEST", g)
    assert out[1].kind == taxi.EXIT and out[0] == [g.nodes[b], g.nodes[a], g.nodes[b]] and (out[1].x, out[1].y) == g.nodes[b], out
    assert taxi.game_route(text, "ELSE", g) is None and taxi.game_route(None, "TEST", g) is None
    hook = [(-1103, -1231), (-1091, -1242), (-1085, -1249), (-1071, -1222), (-1056, -1196)]      # at Don Mueang
    assert taxi.without_hooks(hook) == hook[:2] + hook[3:]
    corner = [(0, 0), (0, 50), (50, 50), (50, 0)]
    assert taxi.without_hooks(corner) == corner
    straight = [(-265.0, 960.0), (-100.0, 960.0), (-100.0, 1100.0)]
    way = taxi.join(straight, (-265.0, 960.0), 270.0, [taxi.Thing(-265, 1000, 6)], 8.0)
    assert min(p[1] for p in way) < 940, "turned towards the aircraft next to us"
    car, t = Car(-265, 960, 270), taxi.Taxi(g, way, taxi.Spot(-100, 1100, 3, 12, 0, "C"), 15.9)
    while not t.result and car.t < 600:
        c = t.update(car.state())
        for _ in range(4):
            car.step(c, 1 / 120)
    assert t.result == "parked at C" and t.worst < 4, (t.result, t.worst)

    def held(car, t):
        t.hold = 60 < car.t < 100
        if 75 < car.t < 100:
            assert car.v < 0.05, car.v
    assert drive(g, Car(0, 700, 0), watch=held)[0].result.startswith("parked")
    print("ok   the drive to parking")


def test_military():
    """ZLUU: every stand there is of the kind "military combat", and one of them is where the game wants us."""
    g = airport()
    g.spots[:] = [replace(s, kind=7, radius=2 if s.kind in taxi.GATES else s.radius) for s in g.spots]
    way, spot = taxi.plan(g, *g.latlon((0.0, 500.0)), 0.0, 15.9)
    assert spot.name in "ABC" and taxi.plan(g, *g.latlon((0.0, 500.0)), 0.0, 15.9, only="B")[1].name == "B"
    print("ok   a military airport -> its stands will do")


def test_planned_spot():
    saved = "[Departure]\nICAO=RJFU\nGateName=PARKING\nGateNumber=2\n\n[Arrival]\nICAO=RJFS\nGateName=PARKING\nGateNumber=5\nGateSuffix=NONE\n\n[Panels]\nGateNumber=9\n"
    assert taxi.planned_spot(saved, "RJFS") == "parking 5" and taxi.planned_spot(saved, "RJFU") is None
    assert taxi.planned_spot(saved.replace("PARKING\nGateNumber=5", "GATE_C\nGateNumber=5"), "RJFS") == "gate C 5"
    assert taxi.planned_spot(saved.replace("GateNumber=5", "GateNumber=-1"), "RJFS") is None
    assert taxi.planned_spot(saved.replace("PARKING\nGateNumber=5\nGateSuffix=NONE", "GATE\nGateNumber=12\nGateSuffix=GATE_B"), "RJFS") == "gate 12B" == taxi.spot_name(10, 12, 13)
    assert taxi.planned_spot(saved.replace("NONE", "ODD"), "RJFS") is None
    assert taxi.planned_spot(None, "RJFS") is None and taxi.planned_spot("", "RJFS") is None
    g, at = airport(), (LAT + 700 / 111132, LON)
    for name in "AB":
        assert taxi.plan(g, *at, 0, 15.9, (), only=name)[1].name == name
    for name in ("too small", "beyond the other runway", "no such spot"):
        try:
            taxi.plan(g, *at, 0, 15.9, (), only=name)
            raise AssertionError(name)
        except taxi.NoWay:
            pass


def test_lines():
    """Before the take-off the nose stays behind the painted line, after the landing the tail does."""
    roads = dict(lat=33.0, lon=130.0, points=[(0, 0), (0, -80), (0, -160), (300, -160), (0, -95)], paths=[], parking=[], holds=[1])
    g = taxi.ground_from(dict(lat=33.0, lon=130.0, runways=[]), roads)
    runway = (0.0, 0.0, 90.0, 2600.0, 45.0)
    inward, outward = [(300, -160), (0, -160), (0, 0)], [(-300, 0), (0, 0), (0, -160), (300, -160)]
    before = {name: taxi.until_hold(g, way, runway)[-1] for name, way in
              (("into the runway", inward), ("up to the line", inward[:2] + [(0, -80)]))}
    first, rest = taxi.off_runway(g, outward, runway)
    ok = all(-90.0 <= y <= -87.0 for _, y in before.values()) and -117.0 <= first[-1][1] <= -114.0 and rest[0] == first[-1]
    ok = ok and math.dist(rest[-1], (300, -160)) < 1.0
    short = taxi.off_runway(g, [(-300, 0), (0, 0), (0, -110)], runway)[0]        # no room for more: as near as before
    ok = ok and -94.0 <= short[-1][1] <= -91.0
    g.holds = [1, 4]            # two lines, 15 m apart: both count
    ok = ok and taxi.until_hold(g, inward, runway)[-1][1] <= -102.0 and taxi.off_runway(g, outward, runway)[0][-1][1] <= -106.0
    # A line 260 m along a slanted exit counts, and one before the next runway does not.
    far = dict(roads, points=[(0, 0), (225, -130), (260, -300)], holds=[1, 2])
    g2 = taxi.ground_from(dict(lat=33.0, lon=130.0, runways=[]), far)
    end = taxi.off_runway(g2, [(-300, 0), (0, 0), (225, -130), (260, -300), (260, -500)], runway)[0][-1]
    ok = ok and -170.0 <= end[1] <= -158.0
    for way in (outward[:2], [(-300, 0), (0, 0), (0, -85)]):        # stays on it; ends too close behind it
        try:
            taxi.off_runway(g, way, runway)
            ok = False
        except taxi.NoWay:
            pass
    print("ok  " if ok else "FAIL", f"hold lines at 80 m: before the take-off {before}, after the landing {first[-1]}")
    return ok


def test_stands_at_the_line():
    """Changnyeong: the only exit is behind us, and the stands are right behind its hold line. The bot stayed on the runway."""
    import fly
    points = [(219, 1161), (-188, -1004), (-201, -1067), (-190, -1005), (-195, -1026), (-201, -1035), (-215, -1035),
              (-233, -1033), (-228, -1004), (-224, -985), (-235, -1042)]
    joined = [(0, 1), (1, 2), (1, 3), (3, 4), (4, 5), (5, 6), (6, 7), (7, 8), (8, 9), (7, 10)]
    paths = [(taxi.RUNWAY if k < 2 else taxi.TAXI, a, b) for k, (a, b) in enumerate(joined)] + [(taxi.PARKING, 9, 0), (taxi.PARKING, 8, 1)]
    spots = [taxi.Spot(-239, -982, 2, 7.0, 280.0, "parking 1"), taxi.Spot(-242, -1000, 2, 7.0, 280.0, "parking 2")]
    g = taxi.Ground(LAT, LON, points, paths, spots, [(0.5, 5.0, 10.57, 2382.6, 30.7)], [6])
    spot, way, onward = fly.way_off_runway(g, "", "RKCH", *g.latlon((-59, -328)), 8.0, 11.8, [])
    line = taxi.smooth(way)
    at = min(range(len(line)), key=lambda i: math.dist(line[i], points[6]))
    ok = spot.name.startswith("parking") and onward is None and math.dist(line[at], points[6]) < 3.0 and len(line) - at > 35
    print("ok  " if ok else "FAIL", f"stands right behind the hold line: turned round, to {spot.name}, {len(line) - 1 - at} m past the line")
    return ok


def test_push():
    """Nose in at a building, neighbours' spots beside us: pushed back, but not into anything."""
    roads = dict(lat=33.0, lon=130.0, points=[(0, 0), (0, 40), (400, 40), (400, 160), (400, 200), (-900, 200), (900, 200)],
                 paths=[(1, 0, 1), (1, 1, 2), (1, 2, 3), (1, 3, 4), (2, 5, 4), (2, 4, 6)],
                 parking=[(x, 0, 3, 15.0, 180.0, 1, i + 1) for i, x in enumerate((0, -30, 30))], holds=[3])
    g = taxi.ground_from(dict(lat=33.0, lon=130.0, runways=[]), roads)
    runway = (0.0, 200.0, 270.0, 2600.0, 45.0)
    g.runways = [runway]
    cars = [taxi.Thing(-6, -10, 4.0), taxi.Thing(6, -11, 4.0)]
    free = taxi.push_distance(g, (0, 0), 0.0, 15.9, runway)
    back = taxi.push_distance(g, (0, 0), 180.0, 15.9, runway, cars)
    blocked = taxi.push_distance(g, (0, 0), 180.0, 15.9, runway, cars + [taxi.Thing(0, 14, 4.0)])
    ok = free == 0 and back and 12 <= back <= 60 and blocked is None
    print("ok  " if ok else "FAIL", f"push back: nose out {free}, nose in {back} m, something behind {blocked}")
    return ok


def test_tug():
    """The wind turns the stopped propeller: the tug takes us round and back onto the spot, and we stand across the wind."""
    ok, worst, widest, longest = True, 0.0, 0.0, 0.0
    for off in range(0, 360, 15):
        wind, x, y, rate, speed, t, gone, near = 275.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 99.0
        hdg, ends = wind + off, [(wind + side + more) % 360 for side in (90, -90) for more in (-20, -10, 0, 10, 20)]
        while t < 120.0:
            if round(t * 10) % 10 == 0:
                aim = taxi.tug_way(-x, -y, hdg, ends)[2]
            speed = min(1.2, speed + 0.05)
            most = math.degrees(speed / taxi.TUG_TURN)
            rate += (clamp(0.8 * wrap(aim - hdg), -most, most) - rate) * 0.15
            hdg += rate * 0.1
            x, y = x - speed * 0.1 * math.sin(math.radians(hdg)), y - speed * 0.1 * math.cos(math.radians(hdg))
            t, gone, here = t + 0.1, gone + speed * 0.1, math.hypot(x, y)
            widest = max(widest, here)
            if gone > 10.0 and min(abs(wrap(hdg - h)) for h in ends) < 15.0:
                if here < 1.5 or here < 5.0 and here > near + 0.3:
                    break
                near = min(near, here)
        worst, longest = max(worst, here), max(longest, t)
        ok = ok and here < 3.0 and t < 110.0 and widest < 40.0
    print("ok  " if ok else "FAIL", f"round with the tug from 24 headings: at most {worst:.1f} m off the spot, {widest:.0f} m away on the way, {longest:.0f} s")
    return ok


def test_sizes():
    """A tractor we know needs less room than a vehicle nobody told us about; an aircraft goes by its wing span."""
    g = taxi.ground_from(dict(lat=33.0, lon=130.0, runways=[]), dict(lat=33.0, lon=130.0, points=[], paths=[], parking=[], holds=[]))
    around = {2: [(33.001, 130.0, 0.0, 117.0, "B737")], 5: [(33.002, 130.0, 0.0, 0.0, "ASO_Tug02_White"),
                                                            (33.003, 130.0, 0.0, 0.0, "ASO_Truck"), (33.004, 130.0, 0.0, 0.0)]}
    reach = [round(t.reach, 1) for t in taxi.things_around(g, around, 33.0, 130.0)]
    ok = reach == [12.5, 3.0, 4.0, 4.0]
    print("ok  " if ok else "FAIL", f"room kept around others: {reach} m")
    return ok


def test_tractor():
    """The tractor that waits in front of our nose: stop a little short of it. Closer than that: another way or none."""
    roads = dict(lat=33.0, lon=130.0, points=[(0, 0), (300, 0)], paths=[(1, 0, 1), (3, 1, 0)],
                 parking=[(300, 80, 8, 18.0, 0.0, 10, 12)], holds=[])
    g = taxi.ground_from(dict(lat=33.0, lon=130.0, runways=[]), roads)
    g.paths = [(1, 0, 1), (taxi.PARKING, 1, 0)]
    lat, lon = g.latlon((-10.0, 0.0))
    name, stops = g.spots[0].name, []
    for ahead in (None, 19.5, 12.0):
        things = [taxi.Thing(297.0, 80.0 + ahead, 4.0)] if ahead else []
        try:
            way, spot = taxi.plan(g, lat, lon, 90.0, 35.9, things, only=name)
            stops.append(round(way[-1][1]))
            assert (spot.x, spot.y) == way[-1] and spot.name == name
        except taxi.NoWay:
            stops.append(None)
    ok = stops == [80, 76, None]
    print("ok  " if ok else "FAIL", f"gate with a tractor waiting ahead: stops at {stops}, the gate is at 80 m")
    return ok


class LightCar(Car):
    """A light piston aircraft: up to 19% of the lever is idling, and it takes a good push to break away."""
    def __init__(self, stuck, rolling, *a, **k):
        super().__init__(*a, **k)
        self.stuck, self.rolling = stuck, rolling

    def step(self, c, dt):
        pull = max(0.0, self.lever - 15.0) * 0.06
        holds = self.stuck if self.v < 0.05 else self.rolling
        self.creep = pull - holds - 1.1 * self.lever / 30 if pull > holds or self.v > 0 else -1.1 * self.lever / 30
        super().step(c, dt)


def test_light():
    """Seen at Kasaoka: the Cessna 172 stood still for minutes with 18.9% of the lever."""
    g = taxi.Ground(LAT, LON, [], [], [], [])
    points = [(0, 0), (-9, 24), (-16, 27), (-25, 31), (-46, 41), (-52, 49), (-54, 55), (-54, 150)]
    for stuck, rolling in ((0.4, 0.2), (0.8, 0.3), (1.2, 0.5), (0.1, 0.05)):
        car, fastest = LightCar(stuck, rolling, 0, 0, 0), 0.0
        t = taxi.Taxi(g, points, taxi.Spot(*points[-1], taxi.HOLD, 0.0, 0.0, "the hold line"), 11.0, log=lambda text: None)
        while not t.result and car.t < 400:
            c = t.update(car.state())
            for _ in range(4):
                car.step(c, 1 / 120)
            fastest = max(fastest, car.v)
        over = car.y - points[-1][1]
        print(f"  light, sticks {stuck}: {t.result}, {over:+.1f} m from the line, {t.worst:.1f} m beside the way, {fastest:.1f} m/s, {car.t:.0f} s")
        assert t.result == taxi.ARRIVED[taxi.HOLD] and -2.0 < over < 1.0 and t.worst < 3.5 and fastest < 7.5, stuck


def test_kasaoka():
    """The only taxiway meets the 799 m runway 183 m from its start: enough for a Cessna 172, not for a Caravan."""
    points = [(-13.3, -211.5), (-33.3, -201.4), (-40.4, -198.0), (-49.4, -194.2), (-57.9, -190.6), (-70.3, -183.7),
              (-75.7, -176.3), (-77.9, -170.0), (-77.4, -165.4), (-77.7, -162.6)]
    paths = [(4, i, i + 1) for i in range(len(points) - 1)]
    g = taxi.Ground(34.476, 133.489, points, paths, [], [(0.0, 0.0, 26.16, 799.24, 23.8)], [2])
    found = []
    for g.enough in (800.0, 550.0):
        try:
            way = taxi.way_out(g, (-23.4, -229.4), 30.4, 11.0, g.runways[0], anywhere=False)
            found.append(round(taxi.along(way[-1], g.runways[0])[0]))
        except taxi.NoWay:
            found.append(None)
    ok = found[0] is None and found[1] and 250 < found[1] < 280
    print("ok  " if ok else "FAIL", f"a taxiway into the middle of the runway: lined up {found} m along")
    return ok


def test_pho_chau():
    """The only taxiway meets the 1029 m runway 326 m from its start: back along it, and turn round there."""
    nodes = [(59.3, 510.1), (22.4, 183.9), (-57.8, -510.3), (49.5, 180.8), (91.4, 170.9), (91.4, 154.6), (86.9, 133.1)]
    paths = [(4, 3, 1), (4, 4, 3), (4, 5, 4), (4, 6, 5), (2, 1, 0), (2, 2, 1)]
    runway = (0.0, 0.0, 186.58, 1028.75, 28.57)
    ok = True
    for turn, span, width in ((15.0, 11.7, 28.57), (5.3, 11.7, 28.57), (5.3, 15.9, 28.57), (12.0, 11.8, 24.7), (5.3, 15.9, 21.5)):     # the last: Sado, Arezzo
        runway = (*runway[:4], width)
        g = taxi.Ground(LAT, LON, nodes, paths, [], [runway], [3])
        car, widest = Car(55.4, 180.0, 283.5, turn), 0.0
        way = taxi.way_out(g, (car.x, car.y), car.hdg, span, runway)
        t = taxi.Taxi(g, way, taxi.Spot(*way[-1], taxi.LINEUP, 0.0, 0.0, "the runway"), span, log=lambda text: None)
        while not t.result and car.t < 400:
            c = t.update(car.state())
            for _ in range(4):
                car.step(c, 1 / 120)
            far, right = taxi.along((car.x, car.y), runway)
            widest = max(widest, abs(right) if far < 300 else 0.0, -far)
        far, right = taxi.along((car.x, car.y), runway)
        aside = (car.hdg - runway[2] + 180) % 360 - 180
        good = t.result == taxi.ARRIVED[taxi.LINEUP] and far < 100 and abs(right) < 1.5 and abs(aside) < 3 and widest < (9.5 if 24.0 < width < 28.0 else 12.3)
        ok = ok and good
        print("ok  " if good else "FAIL", f"back along the runway, {width:.0f} m wide, {turn} degrees/m: {t.result}, {far:.0f} m along, {right:+.1f} m beside the middle, "
              f"{aside:+.1f} degrees, at most {widest:.1f} m from the middle on the way, {car.t:.0f} s")
    return ok


def test_sywell():
    """The hold line of 21R lies on the crossing runway 13/31: on along that one, and not take off from it."""
    nodes = [(-266.0, -564.1), (-203.2, -421.8), (84.5, 206.4), (203.3, 468.2), (252.1, 574.8), (47.4, 241.0), (100.1, 191.9), (114.4, 177.3), (123.0, 169.6), (141.9, 152.1)]
    paths = [(2, 1, 0), (2, 2, 1), (2, 3, 2), (2, 4, 3), (2, 2, 5), (2, 6, 2), (2, 7, 6), (2, 8, 7), (2, 9, 8)]
    runway = (-7.5, 4.9, 204.47, 1252.4, 28.8)
    g = taxi.Ground(LAT, LON, nodes, paths, [], [(-7.5, 4.9, 24.47, 1252.4, 28.8), (143.35, 149.3, 133.71, 800.4, 17.23)], [6])
    fine = True
    for wind, most in (((204.0, 10.0), 550), ((29.0, 16.0), 100)):      # with 16 kt from behind it needs more than is left from there
        g.enough = 650.0
        fly.with_tailwind(g, runway, wind)
        car = Car(105.2, 186.0, 315.2, 12.0)
        push = taxi.push_distance(g, (car.x, car.y), car.hdg, 16.3, runway)
        way = taxi.way_out(g, (car.x, car.y), car.hdg, 16.3, runway)
        t = taxi.Taxi(g, way, taxi.Spot(*way[-1], taxi.LINEUP, 0.0, 0.0, "the runway"), 16.3, log=lambda text: None)
        while not t.result and car.t < 400:
            c = t.update(car.state())
            for _ in range(4):
                car.step(c, 1 / 120)
        far, right = taxi.along((car.x, car.y), runway)
        aside = (car.hdg - runway[2] + 180) % 360 - 180
        ok = push == 0 and t.result == taxi.ARRIVED[taxi.LINEUP] and far < most and abs(right) < 1.5 and abs(aside) < 3
        fine = fine and ok
        print("ok  " if ok else "FAIL", f"hold line on a crossing runway, {g.enough:.0f} m wanted: {t.result}, {far:.0f} m along, "
              f"{right:+.1f} m beside the middle, {aside:+.1f} degrees, {car.t:.0f} s")
    return fine


def test_knislinge():
    """The only exit is 570 m behind us, the two stands are too small and a parked car is between them: only off the runway."""
    nodes = [(548, -815), (-481, 712), (-549, 811), (-453, 729), (-437, 741), (-429, 739)]
    paths = [(4, 3, 1), (4, 4, 3), (4, 5, 4), (3, 4, 1), (3, 5, 0), (2, 1, 0), (2, 2, 1)]
    spots = [taxi.Spot(-418, 747, 2, 5.0, 0.0, "parking 1"), taxi.Spot(-434, 751, 12, 5.0, 0.0, "parking 2")]
    g = taxi.Ground(LAT, LON, nodes, paths, spots, [(-1.2, -1.6, 146.0, 1961.6, 25.0)], [3])
    things = [taxi.Thing(-433.5, 749.9, 4.0, 0.0, True)]
    fine = True
    for turn in (8.0, 12.0):        # the PC-12 showed 12
        car = Car(-161.0, 235.0, 146.1, turn)
        lat, lon = g.latlon((car.x, car.y))
        spot, way, _ = fly.way_off_runway(g, "", "ESFI", lat, lon, car.hdg, 16.3, things)
        t = taxi.Taxi(g, way, spot, 16.3, log=lambda text: None)
        while not t.result and car.t < 400:
            c = t.update(car.state())
            for _ in range(4):
                car.step(c, 1 / 120)
        line = math.dist((car.x, car.y), nodes[3])
        ok = t.result == taxi.ARRIVED[taxi.EXIT] and line > 34 and t.worst < 3.0 and g.no_cars
        fine = fine and ok
        print("ok  " if ok else "FAIL", f"no stand will do, {turn} degrees/m: {t.result}, {line:.0f} m behind the line, at most {t.worst:.1f} m off the way, {car.t:.0f} s")
    return fine


def test_seething():
    """18 m wide, and the Caravan stood 140 m behind the exit: it has to turn with its wheels beside the runway."""
    at = {0: (1, 1), 1: (800, 1), 2: (591, 1), 3: (-21, 1), 12: (576, -8), 13: (563, -20), 14: (464, -139), 15: (556, -4), 16: (547, 1),
          17: (562, -12), 18: (503, -93), 19: (484, -116), 20: (539, -49), 21: (521, -71), 34: (548, -38)}
    names = list(at)
    paths = [(2, 1, 2), (2, 2, 16), (2, 16, 0), (4, 12, 2), (4, 13, 12), (4, 17, 13), (4, 34, 13), (4, 16, 15), (4, 15, 17), (4, 19, 18),
             (4, 14, 19), (4, 21, 20), (4, 18, 21), (4, 20, 34), (3, 20, 0), (3, 21, 1)]
    paths = [(k, names.index(a), names.index(b) if k != 3 else b) for k, a, b in paths]
    nodes = [(right, far - 400.0) for far, right in at.values()]
    spots = [taxi.Spot(-45, 134, 2, 7.0, 0.0, "parking 19"), taxi.Spot(-66, 115, 2, 7.0, 0.0, "parking 20")]
    g = taxi.Ground(LAT, LON, nodes, paths, spots, [(0.0, 0.0, 0.0, 799.4, 18.0)], [names.index(34)])
    car = Car(0.0, 331.0, 0.0, 8.0)
    lat, lon = g.latlon((car.x, car.y))
    found = fly.way_off_runway(g, "", "EGSJ", lat, lon, car.hdg, 15.9, [])
    if not found:
        print("FAIL turning round on 18 m: no way found")
        return False
    spot, way, _ = found
    t, wide = taxi.Taxi(g, way, spot, 15.9, log=lambda text: None), 0.0
    while not t.result and car.t < 400:
        c = t.update(car.state())
        for _ in range(4):
            car.step(c, 1 / 120)
        wide = max(wide, abs(car.x)) if car.y > 250 else wide
    ok = t.result == taxi.ARRIVED[taxi.EXIT] and car.x < -38 and wide < 17 and t.worst < 4.0
    print("ok  " if ok else "FAIL", f"turning round on a runway of 18 m: {t.result}, at most {wide:.0f} m beside its middle, {t.worst:.1f} m off the way, {car.t:.0f} s")
    return ok


def test_wrong_way_round():
    """ZJIH: the game gives 291 degrees for a runway whose first end is "12"."""
    from simconnect import first_heading
    good = ([first_heading(h, n) for h, n in ((291.0, 12), (111.0, 12), (175.0, 18), (355.0, 36), (4.0, 36), (20.0, 36), (330.0, 1), (190.0, 36))]
            == [111.0, 111.0, 175.0, 355.0, 4.0, 20.0, 330.0, 10.0]) and first_heading(90.0, 37) == 90.0
    print(f"{'ok  ' if good else 'FAIL'} a runway given the wrong way round")
    return good


def test_exits_behind():
    """Tajima: stopped in the middle of the 1298 m runway, every taxiway behind us: turn round on it."""
    nodes = [(39, 664), (29, 479), (21, 305), (-33, -635), (23, 308), (26, 380), (30, 390), (38, 398), (51, 403), (86, 401),
             (108, 405), (120, 419), (123, 438), (129, 447)]
    paths = [(2, 1, 0), (2, 2, 1), (2, 3, 2)] + [(4, i, i + 1) for i in range(4, 13)] + [(4, 2, 4), (3, 13, 0)]
    runway = (3.85, 14.08, 183.1, 1298.05, 27.68)
    g, ok = taxi.Ground(LAT, LON, nodes, paths, [taxi.Spot(126, 463, 2, 6.0, 315, "parking 0")], [runway], [9]), True
    for turn, x, y in ((15.0, -8.9, -226.0), (5.3, -8.9, -226.0), (5.3, -13.0, -226.0), (5.3, -28.0, -560.0), (5.3, -31.0, -605.0)):
        car, widest = Car(x, y, 183.0, turn), 0.0
        lat, lon = g.latlon((x, y))
        try:
            taxi.plan(g, lat, lon, car.hdg, 11.8)
            ok = False
        except taxi.NoWay:
            pass
        try:
            way, spot = taxi.plan_behind(g, lat, lon, car.hdg, 11.8)
        except taxi.NoWay as e:
            print("ok  " if y < -600 else "FAIL", f"exits behind, {y + 635:.0f} m from the end: {e}")
            ok = ok and y < -600
            continue
        first, _ = taxi.off_runway(g, way, runway)
        t = taxi.Taxi(g, first, taxi.Spot(*first[-1], taxi.EXIT, 0.0, 0.0, "behind the hold line"), 11.8, log=lambda text: None)
        while not t.result and car.t < 600:
            c = t.update(car.state())
            for _ in range(4):
                car.step(c, 1 / 120)
            if car.y < 200:
                widest = max(widest, abs(taxi.along((car.x, car.y), runway)[1]))
        good = t.result == taxi.ARRIVED[taxi.EXIT] and math.dist((car.x, car.y), first[-1]) < 4 and widest < 13.0 and y > -600
        ok = ok and good
        print("ok  " if good else "FAIL", f"exits behind, {turn} degrees/m: {t.result}, at most {widest:.1f} m from the middle, {car.t:.0f} s")
    return ok


if __name__ == "__main__":
    if not test_exits_behind():
        sys.exit(1)
    test_military()
    if not test_wrong_way_round():
        sys.exit(1)
    if not test_pho_chau():
        sys.exit(1)
    if not test_seething() or not test_knislinge():
        sys.exit(1)
    if not test_sywell():
        sys.exit(1)
    if not test_kasaoka():
        sys.exit(1)
    if not test_tractor():
        sys.exit(1)
    if not test_sizes():
        sys.exit(1)
    test_planned_spot()
    test_light()
    test_big()
    sys.exit(not test_lines() or not test_stands_at_the_line() or not test_push() or not test_tug() or main())
