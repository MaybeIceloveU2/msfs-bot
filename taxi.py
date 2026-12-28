"""After landing: find a free parking spot and a way to it on the game's own taxiway map, and drive there."""
import heapq
import itertools
import math
import re
from dataclasses import dataclass, field

from pilot import Controls, clamp, wrap

TAXI, RUNWAY, PARKING, PATH = 1, 2, 3, 4        # the kinds of path an aircraft may use
RAMPS = {2: "ramp", 3: "ramp", 4: "ramp"}       # parking for small, medium and large general aviation
LETTERS = {0: "", 1: "parking", 2: "north parking", 3: "north-east parking", 4: "east parking",
           5: "south-east parking", 6: "south parking", 7: "south-west parking", 8: "west parking",
           9: "north-west parking", 10: "gate", 11: "dock"}


class NoWay(Exception):
    pass


@dataclass
class Spot:
    x: float            # m east of the airport's reference point
    y: float            # m north of it
    kind: int
    radius: float
    heading: float
    name: str


@dataclass
class Ground:
    """An airport's map, in metres east and north of its reference point."""
    lat: float
    lon: float
    nodes: list                                     # [(x, y)]
    paths: list                                     # [(kind, a, b)]; b is a parking index if kind is PARKING
    spots: list
    runways: list = field(default_factory=list)     # [(x, y, heading, length, width)], x and y of the middle

    def xy(self, lat, lon):
        return (lon - self.lon) * 111320.0 * math.cos(math.radians(self.lat)), (lat - self.lat) * 111132.0


@dataclass
class Thing:
    """Another aircraft or a vehicle."""
    x: float
    y: float
    reach: float        # m from its middle that must stay clear
    speed: float = 0.0  # kt


def ground_from(airport, taxiways):
    """Ground out of what SimConnect.airport() and .taxiways() return."""
    g = Ground(taxiways["lat"], taxiways["lon"], taxiways["points"], taxiways["paths"],
               [Spot(x, y, kind, radius, heading, spot_name(name, number))
                for x, y, kind, radius, heading, name, number in taxiways["parking"]])
    g.runways = [(*g.xy(r["lat"], r["lon"]), r["heading"], r["length"], r["width"]) for r in airport["runways"]]
    return g


def things_around(ground, around, lat, lon):
    """What SimConnect.look_around() found, without ourselves."""
    here, out = ground.xy(lat, lon), []
    for found in around.values():
        for a, b, speed, span in found:
            p = ground.xy(a, b)
            if math.dist(p, here) > 4.0:
                out.append(Thing(*p, 0.35 * span * 0.3048 if span else 4.0, speed))
    return out


def spot_name(name, number):
    text = LETTERS.get(name) or (f"gate {chr(65 + name - 12)}" if 12 <= name < 38 else "parking")
    return f"{text} {number}"


def off_segment(p, a, b):
    """Distance from p to the piece of line from a to b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    along = clamp(((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / max(dx * dx + dy * dy, 1e-9), 0.0, 1.0)
    return math.hypot(p[0] - a[0] - along * dx, p[1] - a[1] - along * dy)


def in_strip(p, runway, margin):
    x, y, heading, length, width = runway
    h, e, n = math.radians(heading), p[0] - x, p[1] - y
    return (abs(e * math.sin(h) + n * math.cos(h)) < length / 2 + margin
            and abs(e * math.cos(h) - n * math.sin(h)) < width / 2 + margin)


def crosses(a, b, runway, margin=15.0):
    steps = max(1, int(math.dist(a, b) / 8))
    return any(in_strip((a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps), runway, margin)
               for i in range(steps + 1))


def bearing(a, b):
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1]))


def plan(ground, lat, lon, heading, span, things=()):
    """(points, Spot): the cheapest way to a free ramp spot, without entering any other runway."""
    here, half = ground.xy(lat, lon), span / 2
    ours = next((r for r in ground.runways if in_strip(here, r, 5.0)), None)
    others = [r for r in ground.runways if r is not ours]
    clear = lambda a, b: not any(off_segment((t.x, t.y), a, b) < t.reach + half + 1.0 for t in things)
    usable = lambda a, b: not any(crosses(a, b, r) for r in others) and clear(a, b)

    ways = {}           # node -> [(node or ("spot", n), length)]
    for kind, a, b in ground.paths:
        p = ground.nodes[a]
        if kind == PARKING:
            s = ground.spots[b]
            if s.kind in RAMPS and s.radius >= half and usable(p, (s.x, s.y)):
                ways.setdefault(a, []).append(("spot", b))
        elif kind in (TAXI, RUNWAY, PATH) and usable(p, ground.nodes[b]):
            ways.setdefault(a, []).append(b)
            ways.setdefault(b, []).append(a)
    where = lambda n: (ground.spots[n[1]].x, ground.spots[n[1]].y) if isinstance(n, tuple) else ground.nodes[n]

    def turn_cost(before, after):
        turn = abs(wrap(after - before))
        return None if turn > 110 else 0.6 * turn

    # The way on from here: on the runway any point of it ahead will do, elsewhere only one close by.
    queue, best, came = [], {}, {}
    ticket = itertools.count()      # so that the queue never compares nodes
    for n in ways:
        p = ground.nodes[n]
        far, way = math.dist(here, p), bearing(here, p)
        if ours:
            fits = in_strip(p, ours, 0.0) and 25 < far < 1500 and abs(wrap(way - heading)) < 50
        else:
            fits = 5 < far < 80 and abs(wrap(way - heading)) < 60
        if fits and clear(here, p):
            queue.append((far + turn_cost(heading, way), next(ticket), n, None, way))
    heapq.heapify(queue)
    while queue:
        cost, _, n, before, way = heapq.heappop(queue)
        if (n, before) in best:
            continue
        best[n, before] = cost
        if isinstance(n, tuple):
            points, step = [], (n, before)
            while step:
                points.append(where(step[0]))
                step = came.get(step)
            return [here] + points[::-1], ground.spots[n[1]]
        for m in ways.get(n, ()):
            if (m, n) in best or m == before:
                continue
            p, q = where(n), where(m)
            if math.dist(p, q) < 0.5:
                extra, on = 0.0, way
            else:
                on = bearing(p, q)
                extra = turn_cost(way, on)
            if extra is not None:
                total = cost + math.dist(p, q) + extra
                if total < came.get(("cost", m, n), 1e18):
                    came["cost", m, n] = total
                    came[m, n] = (n, before)
                    heapq.heappush(queue, (total, next(ticket), m, n, on))
    raise NoWay("no free parking spot can be reached without crossing another runway")


def game_route(text, icao, ground):
    """(points, Spot) of the way the game shows with blue arrows, out of SimConnect.saved_state(); or None."""
    value = lambda key: (re.findall(rf"^{key}=(.*?)\s*$", text or "", re.M) or [""])[0]
    steps = [tuple(map(int, s.split(",")[:2])) for s in re.findall(r"^TaxiRoute\.\d+=([-\d, ]+)", text or "", re.M)]
    if value("TaxiRouteAirport") != icao or len(steps) < 2 or not value("ParkingIndex").isdigit():
        return None
    index, points = int(value("ParkingIndex")), []
    try:
        for path, node in steps:
            kind, a, b = ground.paths[path]
            if kind == PARKING and node != a:       # a parking spot at the start: numbered on after the points
                points.append((ground.spots[b].x, ground.spots[b].y))
            else:
                points.append(ground.nodes[node])
        spot, (kind, _, last) = ground.spots[index], ground.paths[steps[-1][0]]
    except IndexError:
        return None
    if kind != PARKING or last != index:
        return None
    if math.dist(points[-1], (spot.x, spot.y)) > 0.5:
        points.append((spot.x, spot.y))
    return points, spot


def without_hooks(points):
    """Without the little hooks some maps have: a stub of a few metres, then a turn too sharp to drive."""
    points = list(points)
    i = 1
    while i < len(points) - 1:
        a, b, c = points[i - 1:i + 2]
        if (abs(wrap(bearing(b, c) - bearing(a, b))) > 95 and min(math.dist(a, b), math.dist(b, c)) < 15
                and off_segment(b, a, c) < 10):
            del points[i]
            i = max(1, i - 1)
        else:
            i += 1
    return points


def join(points, here, heading, things, half, runways=()):
    """The way from where we stand into a route that is already given. Raises NoWay if it is not near."""
    points = without_hooks(points)
    line = [points[0]]
    for a, b in zip(points, points[1:]):
        n = max(1, round(math.dist(a, b) / 5.0))
        line += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(1, n + 1)]
    near = min(range(len(line)), key=lambda i: math.dist(here, line[i]))
    together = any(in_strip(here, r, 5.0) and in_strip(line[near], r, 5.0) for r in runways)    # just landed
    if math.dist(here, line[near]) > 60.0 and not together:
        raise NoWay("the game's route does not pass here")
    for i in range(near, min(len(line) - 1, near + 40)):        # ahead of the nose, and going our way there
        way = bearing(here, line[i])
        if (math.dist(here, line[i]) > 12 and abs(wrap(way - heading)) < 50
                and abs(wrap(bearing(line[i], line[i + 1]) - way)) < 60):
            return [here] + line[i:]
    # It begins behind us: turn round on the side with more room.
    best = None
    for side in (-1, 1):
        r, h = 13.0, math.radians(heading)
        middle = here[0] + side * r * math.cos(h), here[1] - side * r * math.sin(h)
        arc = []
        for step in range(1, 10):
            a = h - side * math.pi / 2 + side * math.radians(20 * step)
            arc.append((middle[0] + r * math.sin(a), middle[1] + r * math.cos(a)))
        for i in range(near, min(len(line) - 1, near + 40)):
            way = bearing(arc[-1], line[i])
            if (math.dist(arc[-1], line[i]) > 25 and abs(wrap(way - heading - 180)) < 50
                    and abs(wrap(bearing(line[i], line[i + 1]) - way)) < 60):
                room = min([math.dist(p, (t.x, t.y)) - t.reach - half for p in arc for t in things] or [99.0])
                if room > 2.0 and (best is None or room > best[0] + 5.0):
                    best = room, [here] + arc + line[i:]
                break
    if best is None:
        raise NoWay("no room to turn round to the game's route")
    return best[1]


def smooth(points, step=1.0, reach=7):
    """The same way in steps of a metre, with the corners rounded."""
    line = [points[0]]
    for a, b in zip(points, points[1:]):
        n = max(1, round(math.dist(a, b) / step))
        line += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(1, n + 1)]
    out = []
    for i in range(len(line)):
        r = min(reach, i, len(line) - 1 - i)
        near = line[i - r:i + r + 1]
        out.append((sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near)))
    return out


class Taxi:
    """Drives along a way from plan(). Used like a Pilot: update(state) gives Controls until result is set."""
    FAST, SLOW = 6.0, 1.5           # m/s
    SIDEWAYS, STOPPING = 0.6, 0.35  # m/s^2: in the bends, and when slowing down
    CREEP = 0.2                     # m/s^2 the propeller gives with the lever at the bottom

    def __init__(self, ground, points, spot, span, log=print):
        self.ground, self.spot, self.half, self.log = ground, spot, span / 2, log
        self.way = smooth(points)
        self.phase, self.result, self.on_autopilot = "TAXI", None, False
        self.hold = False               # ATC says stop
        self.things = []
        self.out = Controls(ground_idle=True, lever=0.0, brake=0.3)
        self.i = 0                      # how far along the way we are
        self.turn = 5.3                 # degrees of turn per metre rolled at full rudder (measured in the Caravan)
        self._rudder = self._push = self._waited = 0.0
        self._last = self._yaw = None
        self.off = 0.0                  # metres beside the way now
        self.worst = 0.0                # furthest from the way, m
        self._speeds = self._speed_limits()

    def _speed_limits(self):
        w, n = self.way, len(self.way)
        v = [self.FAST] * n
        for i in range(4, n - 4):
            bend = math.radians(abs(wrap(bearing(w[i], w[i + 4]) - bearing(w[i - 4], w[i])))) / 4.0
            v[i] = clamp(math.sqrt(self.SIDEWAYS / max(bend, 1e-4)), self.SLOW, self.FAST)
        v[-1] = 0.0
        for i in range(n - 2, -1, -1):
            v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2 * self.STOPPING * math.dist(w[i], w[i + 1])))
        return v

    def _room(self):
        """Metres along the way that are free of others, up to 60."""
        for i in range(self.i, min(len(self.way), self.i + 60), 2):
            if any(math.dist(self.way[i], (t.x, t.y)) < t.reach + self.half - 1.5 for t in self.things):
                return i - self.i
        return 60.0

    def _runway_busy(self, here):
        """Metres to a runway we are about to enter while something moves fast on it or towards it."""
        fast = [t for t in self.things if t.speed > 25]
        if not fast:
            return 60.0
        for x, y, heading, length, width in self.ground.runways:
            if in_strip(here, (x, y, heading, length, width), 5.0):
                continue
            if any(in_strip((t.x, t.y), (x, y, heading, length + 8000, 150), 0.0) for t in fast):
                for i in range(self.i, min(len(self.way), self.i + 60), 2):
                    if in_strip(self.way[i], (x, y, heading, length, width), 25.0):
                        return i - self.i
        return 60.0

    def update(self, s):
        if self._last is None:
            self._last, self._yaw = s, 0.0
            return self.out
        dt = s.t - self._last.t
        if dt <= 0.0 or self.result:
            return self.out
        dt = min(dt, 0.25)
        self._yaw += (wrap(s.hdg - self._last.hdg) / dt - self._yaw) * dt / (dt + 0.15)
        self._last = s
        here, h = self.ground.xy(s.lat, s.lon), math.radians(s.hdg)
        v = s.ve * math.sin(h) + s.vn * math.cos(h)
        ahead = range(self.i, min(len(self.way), self.i + 15))
        self.i = min(ahead, key=lambda i: math.dist(here, self.way[i]))
        off, last = math.dist(here, self.way[self.i]), len(self.way) - 1
        self.off = off
        left = last - self.i + 0.0
        if left < 1:        # the last metre: how far is it still in the direction of the nose?
            left = (self.way[-1][0] - here[0]) * math.sin(h) + (self.way[-1][1] - here[1]) * math.cos(h)
        else:
            self.worst = max(self.worst, off)

        # Steer for a point a little ahead: that needs a bend of 2 sin(angle) / distance.
        reach = 6.0 + 0.8 * max(v, 0.0)
        aim = self.way[min(last, self.i + int(reach))]
        if left < reach:    # beyond the end, straight on
            a, b = self.way[max(0, last - 5)], self.way[-1]
            k = (reach - left) / max(math.dist(a, b), 0.1)
            aim = (b[0] + (b[0] - a[0]) * k, b[1] + (b[1] - a[1]) * k)
        angle = clamp(wrap(bearing(here, aim) - s.hdg), -90.0, 90.0)
        bend = math.degrees(2.0 * math.sin(math.radians(angle)) / max(math.dist(here, aim), 4.0))   # degrees per metre
        self._rudder += (self.out.rudder - self._rudder) * dt / (dt + 0.35)
        if v > 1.5 and abs(self._rudder) > 0.15:        # learn how well this aircraft steers
            seen = clamp(self._yaw / v / self._rudder, 1.5, 12.0)
            self.turn += (seen - self.turn) * dt / 4.0
        wrong = bend - self._yaw / max(v, 1.0)
        want = clamp((bend + 0.4 * wrong) / self.turn, -1.0, 1.0) if v > 0.3 else 0.0
        self.out.rudder += clamp(want - self.out.rudder, -3.0 * dt, 3.0 * dt)

        # Speed: the lever pushes, the brakes hold back; the propeller alone already pulls a little.
        room = min(self._room(), self._runway_busy(here) + 6.0)
        goal = max(self._speeds[self.i], 0.5) if left > 0.3 else 0.0
        if room < 60:
            goal = min(goal, math.sqrt(2 * self.STOPPING * max(0.0, room - 12.0)))
        if self.hold:
            goal = 0.0
        if goal == 0.0:
            self._push = 0.0
            push = -1.0
        else:
            gain = clamp(0.8 * (goal - v), -0.8, 0.4)
            if abs(goal - v) < 1.5 or v < 0.5:      # near the speed, or not rolling yet
                self._push = clamp(self._push + 0.15 * (goal - v) * dt, -0.3, 0.5)
            push = gain - self.CREEP + self._push       # m/s^2 to add
        lever = clamp(27.0 * push, 0.0, 30.0)
        self.out.lever += clamp(lever - self.out.lever, -30.0 * dt, 12.0 * dt)
        self.out.brake += clamp(clamp(-0.5 * push, 0.0, 0.8) - self.out.brake, -1.5 * dt, 1.0 * dt)

        self._waited = self._waited + dt if goal == 0.0 or v < 0.1 else 0.0
        if left <= 0.3 and abs(v) < 0.1:
            self._finish(f"parked at {self.spot.name}")
        elif off > 8.0 and self.i > 20:
            self._finish("left the taxiway line")
        elif self._waited > (300.0 if self.hold else 180.0):
            self._finish("ATC told us to hold" if self.hold else "something is in the way")
        return self.out

    def _finish(self, text):
        self.out.lever, self.out.brake, self.out.rudder = 0.0, 1.0, 0.0
        self.result = text
