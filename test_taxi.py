"""Checks for the drive to parking: the way over the map, and the driving itself. Needs no game."""
import math
import sys

import taxi
from pilot import State, clamp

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
    def __init__(self, x, y, hdg, turn=5.3, creep=0.2):
        self.x, self.y, self.hdg, self.v, self.t = x, y, hdg, 0.0, 0.0
        self.rud = self.lever = self.brake = 0.0
        self.turn, self.creep = turn, creep

    def step(self, c, dt):
        self.t += dt
        self.rud += (c.rudder - self.rud) * dt / 0.35
        self.lever += (c.lever - self.lever) * dt / 1.2
        self.brake += (c.brake - self.brake) * dt / 0.15
        self.v += (self.creep + 1.1 * self.lever / 30) * dt
        self.v = max(0.0, self.v - 2.0 * self.brake * dt)
        self.hdg += self.turn * self.rud * self.v * dt
        h = math.radians(self.hdg)
        self.x += self.v * math.sin(h) * dt
        self.y += self.v * math.cos(h) * dt

    def state(self):
        h = math.radians(self.hdg)
        return State(self.t, LAT + self.y / 111132, LON + self.x / 111320 / math.cos(math.radians(LAT)), 0, 0, 0, 0,
                     self.hdg % 360, 0, 0, 0, self.v * math.sin(h), self.v * math.cos(h), True)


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
        assert t.result == "parked at A" and gap < 1.5 and t.worst < 5 and fastest < 7 and side < 1.3, (hdg, turn)
    # The first spot is taken: take the next. All taken: say so, and never cross the other runway.
    taken = [taxi.Thing(-265, 960, 6)]
    assert drive(g, Car(0, 700, 0), taken)[1].name == "B"
    try:
        s = Car(0, 700, 0).state()
        taxi.plan(g, s.lat, s.lon, 0, 15.9, taken + [taxi.Thing(-265, 1020, 6)])
        raise SystemExit("drove to a spot that is taken, too small, a gate, or over the other runway")
    except taxi.NoWay:
        pass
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


if __name__ == "__main__":
    sys.exit(main())
