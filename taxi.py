"""On the ground: find a way on the game's own taxiway map, to a free parking spot or to the runway, and drive it."""
import heapq
import itertools
import math
import re
from dataclasses import dataclass, field, replace
from functools import partial

from pilot import Controls, clamp, wrap

TAXI, RUNWAY, PARKING, PATH = 1, 2, 3, 4        # the kinds of path an aircraft may use
RAMPS = {2: "ramp", 3: "ramp", 4: "ramp"}       # parking for small, medium and large general aviation
OTHER_RAMPS = {1, 5, 6, 7}      # unsized, cargo, military cargo, military combat: if planned, or where there is nothing else
GATES = {8, 9, 10}      # at the terminal: small, medium, heavy
LETTERS = {0: "", 1: "parking", 2: "north parking", 3: "north-east parking", 4: "east parking",
           5: "south-east parking", 6: "south parking", 7: "south-west parking", 8: "west parking",
           9: "north-west parking", 10: "gate", 11: "dock"}


class NoWay(Exception):
    pass


class AtRunway(NoWay):
    """We already stand where the way out would end."""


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
    holds: list = field(default_factory=list)       # numbers of the nodes where one waits before a runway
    enough: float = 800.0                           # m of runway ahead that we want for a take-off
    no_cars: bool = False                           # service vehicles do not count: in the game they are only decoration

    def xy(self, lat, lon):
        return (lon - self.lon) * 111320.0 * math.cos(math.radians(self.lat)), (lat - self.lat) * 111132.0

    def latlon(self, p):
        return self.lat + p[1] / 111132.0, self.lon + p[0] / (111320.0 * math.cos(math.radians(self.lat)))


@dataclass
class Thing:
    """Another aircraft or a vehicle."""
    x: float
    y: float
    reach: float        # m from its middle that must stay clear
    speed: float = 0.0  # kt
    car: bool = False


def ground_from(airport, taxiways):
    """Ground out of what SimConnect.airport() and .taxiways() return."""
    g = Ground(taxiways["lat"], taxiways["lon"], taxiways["points"], taxiways["paths"],
               [Spot(x, y, kind, radius, heading, spot_name(name, number, *suffix))
                for x, y, kind, radius, heading, name, number, *suffix in taxiways["parking"]])
    g.holds = list(taxiways.get("holds", ()))
    g.runways = [(*g.xy(r["lat"], r["lon"]), r["heading"], r["length"], r["width"]) for r in airport["runways"]]
    return g


UNKNOWN = 4.0                       # m around the middle of a vehicle: the game does not tell how big it is
SMALL = {"ASO_Tug02": 3.0}          # a towing tractor, at most 5 x 2.5 m


def size(span, title=""):
    """Metres from the middle of an aircraft (its wing span in feet) or a vehicle that must stay clear."""
    if span:
        return 0.35 * span * 0.3048
    return next((m for name, m in SMALL.items() if title.startswith(name)), UNKNOWN)


TUG_TURN = 10.0     # m: how tightly the game's tug turns us (measured with the C208B)


def tug_way(x, y, hdg, ends):
    """Pushed backwards by the tug onto a point x, y m from here, to stand there at one of the headings ends, in up to
    three turns: (m it takes, m it misses, the heading to ask of the tug now)."""
    def arc(h, to):
        a, h = math.radians(wrap(to - h)), math.radians(h)
        side = math.copysign(TUG_TURN, a)
        return side * (math.cos(h + a) - math.cos(h)), -side * (math.sin(h + a) - math.sin(h)), abs(a) * TUG_TURN

    found = None
    headings = {h: (-math.sin(math.radians(h)), -math.cos(math.radians(h))) for h in range(0, 360, 15)}
    for first, u in headings.items():
        ax, ay, al = arc(hdg, first)
        for end in ends:
            bx, by, bl = arc(first, end)
            rx, ry = x - ax - bx, y - ay - by
            straight = max(0.0, rx * u[0] + ry * u[1])
            miss = math.hypot(rx - straight * u[0], ry - straight * u[1])
            found = min(found or (math.inf,), (al + bl + straight + 6.0 * miss, al + bl + straight, miss, first, straight, end))
        for second, w in headings.items():
            cross = u[0] * w[1] - u[1] * w[0]
            if abs(cross) < 0.2:
                continue
            bx, by, bl = arc(first, second)
            for end in ends:
                cx, cy, cl = arc(second, end)
                rx, ry = x - ax - bx - cx, y - ay - by - cy
                straight, then = (rx * w[1] - ry * w[0]) / cross, (u[0] * ry - u[1] * rx) / cross
                if straight >= 0.0 and then >= 0.0:
                    way = al + bl + cl + straight + then
                    found = min(found, (way, way, 0.0, first, straight, second))
    _, way, miss, first, straight, then = found
    return way, miss, first if straight > 2.0 or abs(wrap(first - hdg)) > 6.0 else then


def things_around(ground, around, lat, lon, speed_now=0.0):
    """What SimConnect.look_around() found, without ourselves. speed_now: ours, m/s. The answer is a second old, and while we
    roll it shows us where we were then: the bot braked for that, and never got faster than 8 kt."""
    here, out = ground.xy(lat, lon), []
    old = [(math.dist(ground.xy(*o[:2]), here), o) for o in around.get(2, ()) if abs(o[2] * 0.5144 - speed_now) < 3.0]
    gap, us = min(old, key=lambda o: o[0], default=(0.0, None))
    for found in around.values():
        for one in found:
            a, b, speed, span, *title = one
            p = ground.xy(a, b)
            if math.dist(p, here) > 4.0 and not (one is us and gap < 4.0 + 2.0 * speed_now):
                out.append(Thing(*p, size(span, *title), speed, not span))
    return out


# Spots that are no parking spots:
EXIT = -1       # the place to stop after leaving the runway
HOLD = -2       # the place to wait before the take-off runway
LINEUP = -3     # on that runway, ready to go
ARRIVED = {EXIT: "clear of the runway", HOLD: "at the hold line", LINEUP: "lined up"}


def spot_name(name, number, suffix=0):
    """suffix: a letter after the number, given like the gates' letters before it: 12 is A."""
    text = LETTERS.get(name) or (f"gate {chr(65 + name - 12)}" if 12 <= name < 38 else "parking")
    return f"{text} {number}" + (chr(65 + suffix - 12) if 12 <= suffix < 38 else "")


def is_big(half):
    """An airliner: needs wider turns, and its nose and tail are far from the point the game calls its position."""
    return half > 12.0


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


def roomy(ground, spot, half):
    """Do our wings fit there? A little over the circle of the spot is fine where the next spot is well away."""
    return spot.radius >= half or (spot.radius >= half - 1.5 and all(
        math.dist((spot.x, spot.y), (o.x, o.y)) - o.radius > half + 3.0 for o in ground.spots if o is not spot))


SHORT = 6       # m before the point of a spot where we may stop: the tractor that will push us back waits there


def stop_at(p, spot, usable):
    """The point to stop at when we come from p: the spot's own, or a little before it if something stands ahead.
    None if we cannot get in."""
    far = math.dist(p, (spot.x, spot.y))
    for short in range(SHORT + 1):
        if short and far < short + 10.0:
            break
        k = 1.0 - short / max(far, 0.1)
        q = (p[0] + (spot.x - p[0]) * k, p[1] + (spot.y - p[1]) * k)
        if usable(p, q):
            return q
    return None


def plan(ground, lat, lon, heading, span, things=(), only=None):
    """(points, Spot): the cheapest way to a free ramp spot, without entering any other runway.
    only: the name of the one spot that will do."""
    here, half = ground.xy(lat, lon), span / 2
    ours = next((r for r in ground.runways if in_strip(here, r, 5.0)), None)
    others = [r for r in ground.runways if r is not ours]
    clear = lambda a, b: not any(off_segment((t.x, t.y), a, b) < t.reach + half + 1.0 for t in things)
    usable = lambda a, b: not any(crosses(a, b, r) for r in others) and clear(a, b)

    no_ramps = not any(s.kind in RAMPS or s.kind in GATES for s in ground.spots)
    ways, nodes, ends = {}, list(ground.nodes), {}      # ways: node -> [node or ("spot", n)]
    for kind, a, b in ground.paths:
        p = nodes[a]
        if kind == PARKING:
            s = ground.spots[b]
            if (s.kind in RAMPS or s.kind in GATES and (only or is_big(half)) or s.kind in OTHER_RAMPS and (only or no_ramps)) and only in (None, s.name) and roomy(ground, s, half):
                end = stop_at(p, s, usable)
                if end:
                    ways.setdefault(a, []).append(("spot", b))
                    ends[b] = end
        elif kind in (TAXI, RUNWAY, PATH) and usable(p, nodes[b]):
            # Long taxiways in pieces, so that we can join them anywhere.
            q, before = nodes[b], a
            pieces = 1 if kind == RUNWAY else int(math.dist(p, q) / 20.0) + 1
            for i in range(1, pieces + 1):
                if i < pieces:
                    nodes.append((p[0] + (q[0] - p[0]) * i / pieces, p[1] + (q[1] - p[1]) * i / pieces))
                here_on = b if i == pieces else len(nodes) - 1
                ways.setdefault(before, []).append(here_on)
                ways.setdefault(here_on, []).append(before)
                before = here_on
    where = lambda n: ends[n[1]] if isinstance(n, tuple) else nodes[n]

    def turn_cost(before, after):
        turn = abs(wrap(after - before))
        return None if turn > 110 else 0.6 * turn

    # The way on from here: on the runway any point of it ahead will do, elsewhere only one close by.
    queue, best, came = [], {}, {}
    ticket = itertools.count()      # so that the queue never compares nodes
    for n in ways:
        p = nodes[n]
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
            return [here] + points[::-1], replace(ground.spots[n[1]], x=points[0][0], y=points[0][1])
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


def plan_behind(ground, lat, lon, heading, span, things=(), only=None, verge=False):
    """Like plan(), from a runway whose exits are all behind us: first turn round on it. Raises NoWay.
    verge: the wheels may run beside a narrow runway, as they had to at Seething (18 m wide)."""
    here, half = ground.xy(lat, lon), span / 2
    runway = next((r for r in ground.runways if in_strip(here, r, 5.0)), None)
    if not runway or is_big(half) or runway[4] < (15.0 if verge else 24.0):
        raise NoWay("no room to turn round here")
    if abs(wrap(runway[2] - heading)) > 90:
        runway = (*runway[:2], (runway[2] + 180.0) % 360, *runway[3:])
    if abs(wrap(runway[2] - heading)) > 30:
        raise NoWay("we do not stand along the runway")
    x, y, course, length, width = runway
    r, h, (start, right) = max(min(13.0, width / 2 - 3.0), 11.0 if verge else 0.0), math.radians(course), along(here, runway)
    at = lambda far, right: (x + (far - length / 2) * math.sin(h) + right * math.cos(h),
                             y + (far - length / 2) * math.cos(h) - right * math.sin(h))
    side = 1 if right > 0 else -1           # along one edge, a half circle, and back along the other
    begin = min(start + 40.0, length - r - 10.0)
    if begin < start + 20.0:
        raise NoWay("too little runway ahead to turn round")
    arc = [at(begin + r * math.sin(math.radians(a)), side * r * math.cos(math.radians(a))) for a in range(0, 181, 20)]
    arc.append(at(begin - 15.0, -side * r))
    if any(off_segment((t.x, t.y), a, b) < t.reach + half + 1.0 for t in things for a, b in zip([here] + arc, arc)):
        raise NoWay("something stands where we would turn round")
    way, spot = plan(ground, *ground.latlon(arc[-1]), (course + 180.0) % 360, span, things, only)
    return [here] + arc + way[1:], spot


def just_off(ground, lat, lon, heading, span, things=()):
    """(points, Spot): only off the runway, to a place well behind its hold line, where no stand will do for us (Knislinge has two
    of 5 m, and a parked car between them). Parked vehicles do not count here. Raises NoWay."""
    things = [t for t in things if not t.car or t.speed > 1.0]
    lines = [ground.nodes[n] for n in ground.holds]
    for tail in (35.0, 20.0, 12.0):     # how far behind the line; see off_runway()
        fine = lambda p: (not any(in_strip(p, r, 25.0) for r in ground.runways) and all(math.dist(p, q) >= tail for q in lines))
        paths, spots = [p for p in ground.paths if p[0] != PARKING], []
        ends = {n: ground.nodes[n] for kind, *two in paths if kind in (TAXI, PATH) for n in two}
        for n, p in [(a, (ground.spots[b].x, ground.spots[b].y)) for kind, a, b in ground.paths if kind == PARKING] + list(ends.items()):
            if fine(p):
                paths.append((PARKING, n, len(spots)))
                spots.append(Spot(*p, 2, 99.0, 0.0, "behind the hold line"))
        for find in (plan, plan_behind, partial(plan_behind, verge=True)):
            try:
                points, spot = find(replace(ground, paths=paths, spots=spots), lat, lon, heading, span, things)
                return points, replace(spot, kind=EXIT)
            except NoWay:
                pass
    raise NoWay("no taxiway leads off this runway")


def take_off_end(airport, ground, name=None, wind=(0.0, 0.0)):
    """(name, runway) to take off from; the runway as in Ground.runways, but with our heading.
    name: what ATC says ("01", "20R"); without it, the best one for the wind (degrees true it comes from, kt)."""
    choices = []
    for r, (x, y, heading, length, width) in zip(airport["runways"], ground.runways):
        for i, (number, letter) in enumerate(r.get("ends", ())):
            called = f"{number:02d}" + ("", "L", "R", "C")[letter if letter < 4 else 0]
            course = (heading + 180.0 * i) % 360
            against = wind[1] * math.cos(math.radians(wind[0] - course))
            choices.append((called, (x, y, course, length, width), against))
    asked = (name or "").strip().upper().zfill(3 if (name or " ").strip()[-1:].isalpha() else 2)
    for called, runway, _ in choices:
        if called == asked:
            return called, runway
    choices = [c for c in choices if c[1][3] >= ground.enough and c[2] > -5.0]
    if not choices:
        raise NoWay("no runway here is long enough" + (f" (ATC said {name})" if name else ""))
    called, runway, _ = max(choices, key=lambda c: min(c[2], 15.0) * 100 + c[1][3])
    return called, runway




def turning_width(half):
    """How wide a runway must be to turn round on it. The Vision Jet and the Cessna 172 turn in a circle of 5 m radius
    (measured: 12 degrees per metre at full rudder), a Caravan needs 11 m: on a narrow strip its wheels run on the very edge."""
    return 24.0 if half < 6.5 else 20.0


def along(p, runway):
    """(metres from the start of the runway, metres right of its centreline)"""
    x, y, heading, length, _ = runway
    h, e, n = math.radians(heading), p[0] - x, p[1] - y
    return length / 2 + e * math.sin(h) + n * math.cos(h), e * math.cos(h) - n * math.sin(h)


def back_to_the_start(p, before, runway, half):
    """From p, where a taxiway from `before` meets the middle of the runway: back along one side of it, a half
    circle at its start, and onto its middle pointing down it."""
    x, y, heading, length, width = runway
    lane = min(13.0, width / 2 - 4.0)
    r, h, (start, _) = lane if half < 6.5 else max(lane, 11.0), math.radians(heading), along(p, runway)
    side, middle = 1 if along(before, runway)[1] > 0 else -1, r + 10.0
    at = lambda far, right: (x + (far - length / 2) * math.sin(h) + right * math.cos(h),
                             y + (far - length / 2) * math.cos(h) - right * math.sin(h))
    arc = [at(middle - r * math.sin(math.radians(a)), side * r * math.cos(math.radians(a))) for a in range(0, 181, 20)]
    return [at(start, side * lane)] + ([at(middle + 20.0, side * lane)] if lane < r and start > middle + 30.0 else []) + arc + [at(middle + d, 0.0) for d in (35.0, 60.0)]


def way_out(ground, here, heading, span, runway, things=(), anywhere=True):
    """The way from here to a stand on the runway, pointing down it: [(x, y)]. Raises NoWay.
    Enters no other runway, and prefers to have all of this one ahead. If too little of it is ahead wherever
    a taxiway leads to it, the way goes back along it and turns round at its start.
    anywhere: may also turn round where the map shows no taxiway or parking spot."""
    half = span / 2
    # A crossing runway that we already stand on is our taxiway: at Sywell the hold line of 21R lies on 13/31.
    under = [r for r in ground.runways if math.dist(r[:2], runway[:2]) > 1.0 and in_strip(here, r, 0.0) and not in_strip(here, runway, 0.0)]
    others = [r for r in ground.runways if math.dist(r[:2], runway[:2]) > 1.0 and r not in under]
    clear = lambda a, b: not any(off_segment((t.x, t.y), a, b) < t.reach + half + 1.0 for t in things)
    # A car beside our tail is no hindrance when we drive away from it (at Tournon one stood 10 m behind the wing).
    leaves = lambda a, b: not any(off_segment((t.x, t.y), a, b) < t.reach + half + 1.0
                                  and (t.x - a[0]) * (b[0] - a[0]) + (t.y - a[1]) * (b[1] - a[1]) > 0.0 for t in things)
    usable = lambda a, b: not any(crosses(a, b, r) for r in others) and clear(a, b)
    ways, goals = {}, {}
    nodes = list(ground.nodes)
    for kind, a, b in ground.paths:
        if (kind in (TAXI, PATH) or kind == RUNWAY and any(in_strip(nodes[a], r, 0.0) and in_strip(nodes[b], r, 0.0) for r in under)) \
                and usable(nodes[a], nodes[b]):
            # Long ones in pieces, so that we can join them anywhere.
            (ax, ay), (bx, by) = nodes[a], nodes[b]
            n, before = int(math.dist(nodes[a], nodes[b]) / 20.0) + 1, a
            for i in range(1, n + 1):
                if i < n:
                    nodes.append((ax + (bx - ax) * i / n, ay + (by - ay) * i / n))
                here_on = b if i == n else len(nodes) - 1
                ways.setdefault(before, []).append(here_on)
                ways.setdefault(here_on, []).append(before)
                before = here_on
    for n, p in enumerate(ground.nodes):
        start, right = along(p, runway)
        if n in ways and abs(right) < 5.0 and -30.0 < start <= runway[3] - ground.enough:
            goals[n] = max(0.0, start)
    back = not goals and not is_big(half) and runway[4] >= turning_width(half) and runway[3] - 85.0 >= ground.enough
    if back:
        for n, p in enumerate(ground.nodes):
            start, right = along(p, runway)
            if n in ways and abs(right) < 5.0 and 60.0 < start < runway[3]:
                goals[n] = start
    if not goals:
        raise NoWay("no taxiway leads to a good part of that runway")

    def turn_cost(before, after):
        turn = abs(wrap(after - before))
        return None if turn > 110 else 0.6 * turn

    queue, best, came = [], set(), {}
    ticket = itertools.count()
    # Straight on; or first turn round on the side where there is room.
    starts = [(here, heading, [here], 0.0)]
    for arc, room in turns(here, heading, things, half, None if anywhere else ground):
        if room > 2.0:
            starts.append((arc[-1], heading + 180.0, [here] + arc, 150.0 + 5.0 * max(0.0, 10.0 - room)))
    for k, (p, course, _, cost) in enumerate(starts):
        for n in ways:
            q = nodes[n]
            far, way = math.dist(p, q), bearing(p, q)
            if 5 < far < 80 and abs(wrap(way - course)) < 60 and (leaves if p == here else clear)(p, q):
                heapq.heappush(queue, (cost + 1.5 * far + turn_cost(course, way), next(ticket), n, -1 - k, way))
    while queue:
        cost, _, n, before, way = heapq.heappop(queue)
        if n == "there":
            step, points = before, []
            while step[1] >= 0:
                points.append(nodes[step[0]])
                step = came[step]
            points.append(nodes[step[0]])
            points = starts[-1 - step[1]][2] + points[::-1]
            if back:
                return points[:-1] + back_to_the_start(points[-1], points[-2], runway, half)
            h, (start, right) = math.radians(runway[2]), along(points[-1], runway)
            middle = points[-1][0] - right * math.cos(h), points[-1][1] + right * math.sin(h)
            return points + [(middle[0] + d * math.sin(h), middle[1] + d * math.cos(h)) for d in (15.0, 50.0)]
        if (n, before) in best:
            continue
        best.add((n, before))
        if n in goals:
            extra = turn_cost(way, runway[2] + (180.0 if back else 0.0))
            if extra is not None:
                heapq.heappush(queue, (cost + extra + 1.5 * goals[n], next(ticket), "there", (n, before), way))
            continue            # never along the runway
        for m in ways.get(n, ()):
            if m == before or (m, n) in best:
                continue
            p, q = nodes[n], nodes[m]
            on = way if math.dist(p, q) < 0.5 else bearing(p, q)
            extra = turn_cost(way, on)
            if extra is not None:
                total = cost + math.dist(p, q) + extra
                if total < came.get(("cost", m, n), 1e18):
                    came["cost", m, n], came[m, n] = total, (n, before)
                    heapq.heappush(queue, (total, next(ticket), m, n, on))
    raise NoWay("no way to the runway from here")


def push_distance(ground, here, heading, span, runway, things=()):
    """How far a tug must push us straight back before we can drive to the runway: 0 if we can go now,
    None if that does not help. The map knows no buildings, so only ground near its taxiways and spots will do."""
    h, half = math.radians(heading), span / 2
    behind = lambda d: (here[0] - d * math.sin(h), here[1] - d * math.cos(h))

    def works(d):
        p = behind(d)
        if off_the_map(ground, p) > 10.0 and (d or not any(in_strip(here, r, 0.0) for r in ground.runways)) or any(
                off_segment((t.x, t.y), behind(5.0), behind(d + 8.0)) < t.reach + half + 2.0 for t in things if d):
            return False
        try:
            way_out(ground, p, heading, span, runway, things, anywhere=False)
            return True
        except NoWay:
            return False

    if works(0):
        return 0
    sure = lambda d: all(works(x) for x in (d, d - 2, d + 2))       # the tug does not stop to the metre
    d = next((d for d in range(10, 85, 2) if sure(d)), None)
    return d + 5 if d and sure(d + 5) else d        # a little more room, if there is


def until_hold(ground, points, runway, nose=8.0, span=0.0):
    """The part of a way that ends before the runway: at the painted line if the map has it, else well clear."""
    nose = 22.0 if is_big(span / 2) else nose
    line = smooth(points)
    enters = next((i for i, p in enumerate(line) if in_strip(p, runway, 2.0)), None)
    if enters is None:      # the game's route ends on the line itself, but our nose must stay behind it
        stop, enters = len(line) - 1, len(line)
    else:
        stop = next((i for i, p in enumerate(line) if in_strip(p, runway, 25.0)), enters)
    for n in ground.holds:
        i = min(range(enters), key=lambda i: math.dist(line[i], ground.nodes[n]), default=None)
        if i is not None and math.dist(line[i], ground.nodes[n]) < 3.0 and enters - i < 200:
            stop = min(stop, i)         # of two lines, the first one we come to
    stop = int(stop - nose)
    if stop < 3:
        raise AtRunway("we already stand at the runway")
    return line[:stop + 1]


def off_runway(ground, points, runway, tail=35.0, least=12.0):
    """A way from the runway to parking in two parts: until the whole aircraft is behind the painted line,
    and the rest. tail: that much further (at Dalian the Career did not count a stop 12 m behind the line), or `least` where
    there is no room. Raises NoWay if it does not leave the runway or there is no room to stop behind the line."""
    line = smooth(points)
    leaves = max((i for i, p in enumerate(line) if in_strip(p, runway, 2.0)), default=-1) + 1
    stop = next((i for i in range(leaves, len(line)) if not in_strip(line[i], runway, 25.0)), None)
    if stop is None:
        raise NoWay("that way does not leave the runway")
    lines = []
    for n in ground.holds:
        # At Gimpo the line of a slanted exit is 215 m along it: with 200 m the bot stopped in front of that line.
        i = min(range(leaves, min(len(line), leaves + 350)), key=lambda i: math.dist(line[i], ground.nodes[n]))
        if math.dist(line[i], ground.nodes[n]) < 3.0:
            lines.append(i)
    lines.sort()
    for n, i in enumerate(lines):
        if n and i - lines[n - 1] > 30:     # that one belongs to the next runway
            break
        stop = max(stop, i)
    stop = int(stop + (tail if stop + tail <= len(line) - 15 else least))
    if stop > len(line) - 15:
        raise NoWay("no room to stop between the runway and the parking spot")
    return line[:stop + 1], line[stop:]


def game_way_out(text, icao, ground):
    """The points of the game's own route to the take-off runway, or None."""
    value = lambda key: (re.findall(rf"^{key}=(.*?)\s*$", text or "", re.M) or [""])[0]
    steps = [tuple(map(int, s.split(",")[:2])) for s in re.findall(r"^TaxiRoute\.\d+=([-\d, ]+)", text or "", re.M)]
    if value("TaxiRouteAirport") != icao or len(steps) < 2:
        return None
    try:
        points = [(ground.spots[b].x, ground.spots[b].y) if kind == PARKING and node != a else ground.nodes[node]
                  for (kind, a, b), node in ((ground.paths[p], n) for p, n in steps)]
        kind, a, b = ground.paths[steps[-1][0]]
        if kind == PARKING:         # that one leads to parking
            return None
        return points + [ground.nodes[a if steps[-1][1] == b else b]]
    except IndexError:
        return None


def planned_runway(text, icao):
    """Name of the runway that was chosen for the departure ("07L"), out of SimConnect.saved_state(); or None."""
    part = re.search(r"^\[Departure\]\s*$(.*?)(?=^\[|\Z)", text or "", re.M | re.S)
    value = lambda key: (re.findall(rf"^{key}=(.*?)\s*$", part[1], re.M) or [""])[0]
    if not part or value("ICAO") != icao or not value("RunwayNumber").isdigit() or not 1 <= int(value("RunwayNumber")) <= 36:
        return None
    letter = value("RunwayDesignator")
    return f"{int(value('RunwayNumber')):02d}" + (letter[0] if letter[:1] in tuple("LRC") else "")


def planned_spot(text, icao):
    """Name of the parking spot that was chosen for the arrival, out of SimConnect.saved_state(); or None."""
    part = re.search(r"^\[Arrival\]\s*$(.*?)(?=^\[|\Z)", text or "", re.M | re.S)
    value = lambda key: (re.findall(rf"^{key}=(.*?)\s*$", part[1], re.M) or [""])[0]
    if not part or value("ICAO") != icao or not value("GateNumber").isdigit():
        return None
    named = {"PARKING": 1, "N_PARKING": 2, "NE_PARKING": 3, "E_PARKING": 4, "SE_PARKING": 5, "S_PARKING": 6,
             "SW_PARKING": 7, "W_PARKING": 8, "NW_PARKING": 9, "GATE": 10, "DOCK": 11,
             **{f"GATE_{chr(65 + i)}": 12 + i for i in range(26)}}.get(value("GateName"))
    letter = re.fullmatch(r"GATE_([A-Z])", value("GateSuffix"))
    if not named or not letter and value("GateSuffix") not in ("", "NONE"):
        return None
    return spot_name(named, int(value("GateNumber")), 12 + ord(letter[1]) - 65 if letter else 0)


def game_route(text, icao, ground):
    """(points, Spot) of the way the game shows with blue arrows, out of SimConnect.saved_state(); or None."""
    value = lambda key: (re.findall(rf"^{key}=(.*?)\s*$", text or "", re.M) or [""])[0]
    steps = [tuple(map(int, s.split(",")[:2])) for s in re.findall(r"^TaxiRoute\.\d+=([-\d, ]+)", text or "", re.M)]
    if value("TaxiRouteAirport") != icao or len(steps) < 2 or not re.fullmatch(r"-?\d+", value("ParkingIndex")):
        return None
    index, points = int(value("ParkingIndex")), []
    try:
        for path, node in steps:
            kind, a, b = ground.paths[path]
            if kind == PARKING and node != a:       # a parking spot at the start: numbered on after the points
                points.append((ground.spots[b].x, ground.spots[b].y))
            else:
                points.append(ground.nodes[node])
        if index < 0:       # just landed: this only leads off the runway, to the far end of the last path
            _, a, b = ground.paths[steps[-1][0]]
            points.append(ground.nodes[a if steps[-1][1] == b else b])
            return points, Spot(*points[-1], EXIT, 0.0, 0.0, "the first taxiway")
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


def off_the_map(ground, p):
    """Metres from p to the nearest taxiway or parking spot."""
    ways = [(ground.nodes[a], ground.nodes[b]) for kind, a, b in ground.paths if kind in (TAXI, PATH)]
    return min([off_segment(p, a, b) for a, b in ways] + [max(0.0, math.dist(p, (s.x, s.y)) - s.radius) for s in ground.spots] or [0.0])


def turns(here, heading, things, half, ground=None):
    """Two half circles to turn round in, left and right: [(points, metres of room beside our wings)].
    With `ground`, leaving its taxiways and spots by 10 m counts as no room."""
    out = []
    for side in (-1, 1):
        r, h = 22.0 if is_big(half) else 13.0, math.radians(heading)
        middle = here[0] + side * r * math.cos(h), here[1] - side * r * math.sin(h)
        arc = []
        for step in range(1, 10):
            a = h - side * math.pi / 2 + side * math.radians(20 * step)
            arc.append((middle[0] + r * math.sin(a), middle[1] + r * math.cos(a)))
        out.append((arc, min([math.dist(p, (t.x, t.y)) - t.reach - half for p in arc for t in things] or [99.0])))
        if ground and max(off_the_map(ground, p) for p in arc) > 10.0:
            out[-1] = arc, 0.0
    return out


def join(points, here, heading, things, half, runways=(), ground=None):
    """The way from where we stand into a route that is already given. Raises NoWay if it is not near.
    ground: see turns()."""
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
    for arc, room in turns(here, heading, things, half, ground):
        for i in range(near, min(len(line) - 1, near + 40)):
            way = bearing(arc[-1], line[i])
            if (math.dist(arc[-1], line[i]) > 25 and abs(wrap(way - heading - 180)) < 50
                    and abs(wrap(bearing(line[i], line[i + 1]) - way)) < 60):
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
    RUNWAY = 10.0                   # the same along a runway: at Dalian the next taxiway was 1.4 km away
    SIDEWAYS, STOPPING = 0.6, 0.35  # m/s^2: in the bends, and when slowing down
    CREEP = 0.2                     # m/s^2 the propeller gives with the lever at the bottom
    TOP = 30.0                      # the most lever, percent
    PEDAL = 0.5                     # brake pedal for 1 m/s^2

    def __init__(self, ground, points, spot, span, log=print):
        self.ground, self.spot, self.half, self.log = ground, spot, span / 2, log
        self.big = is_big(self.half)
        if self.big:
            # Measured in the 737: with 46% of the brakes it slows by only 0.2 m/s^2 against the idling engines.
            self.CREEP, self.TOP, self.FAST, self.PEDAL, self.STOPPING = 0.12, 32.0, 7.0, 1.4, 0.22
        self.light = self.half < 6.5
        if self.light:          # a Cessna 172 stood still with 19% of the lever: that is no more than idling
            self.TOP = 50.0
        self.way = smooth(points, reach=16 if self.big else 7)
        self.phase, self.result, self.on_autopilot = "TAXI", None, False
        self.hold = False               # ATC says stop
        self.things = []
        self.out = Controls(ground_idle=True, lever=0.0, brake=0.3)
        self.i = 0                      # how far along the way we are
        self.turn = 4.7 if self.big else 5.3    # degrees of turn per metre rolled at full rudder (measured: 737, Caravan)
        self._rudder = self._push = self._waited = 0.0
        self._last = self._yaw = None
        self._v = self._gain = 0.0      # speed, and how fast it grows, smoothed
        self.off = 0.0                  # metres beside the way now
        self.worst = 0.0                # furthest from the way, m
        self._speeds = self._speed_limits()
        self.far = 60.0                 # m to look ahead: enough to stop in
        if not self.big and max(self._speeds) > self.FAST:
            self.far = 20.0 + self.RUNWAY ** 2 / (2 * self.STOPPING)

    def _speed_limits(self):
        w, n = self.way, len(self.way)
        fast = self.FAST if self.big else self.RUNWAY
        v = [fast if any(in_strip(p, r, 0.0) for r in self.ground.runways) else self.FAST for p in w]
        for i in range(4, n - 4):
            bend = math.radians(abs(wrap(bearing(w[i], w[i + 4]) - bearing(w[i - 4], w[i])))) / 4.0
            v[i] = clamp(math.sqrt(self.SIDEWAYS / max(bend, 1e-4)), self.SLOW, v[i])
        v[-1] = 0.0
        for i in range(n - 2, -1, -1):
            v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2 * self.STOPPING * math.dist(w[i], w[i + 1])))
        return v

    def _room(self):
        """Metres along the way that are free of others, up to self.far."""
        for i in range(self.i, min(len(self.way), self.i + int(self.far)), 2):
            on = self.way[min(i + 3, len(self.way) - 1)]        # what the way leads away from is behind us
            if any(math.dist(self.way[i], (t.x, t.y)) < t.reach + self.half - 1.5
                   and math.dist(on, (t.x, t.y)) <= math.dist(self.way[i], (t.x, t.y)) for t in self.things):
                return i - self.i
        return self.far

    def _runway_busy(self, here):
        """Metres to a runway we are about to enter while something moves fast on it or towards it."""
        fast = [t for t in self.things if t.speed > 25]
        if not fast:
            return self.far
        for x, y, heading, length, width in self.ground.runways:
            if in_strip(here, (x, y, heading, length, width), 5.0):
                continue
            if any(in_strip((t.x, t.y), (x, y, heading, length + 8000, 150), 0.0) for t in fast):
                for i in range(self.i, min(len(self.way), self.i + int(self.far)), 2):
                    if in_strip(self.way[i], (x, y, heading, length, width), 25.0):
                        return i - self.i
        return self.far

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
        self._gain += ((v - self._v) / dt - self._gain) * dt / (dt + 1.0)
        self._v = v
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
        reach = (11.0 if self.big else 6.0) + 0.8 * max(v, 0.0)
        aim = self.way[min(last, self.i + int(reach))]
        if left < reach:    # beyond the end, straight on
            a, b = self.way[max(0, last - 5)], self.way[-1]
            k = (reach - left) / max(math.dist(a, b), 0.1)
            aim = (b[0] + (b[0] - a[0]) * k, b[1] + (b[1] - a[1]) * k)
        angle = clamp(wrap(bearing(here, aim) - s.hdg), -90.0, 90.0)
        bend = math.degrees(2.0 * math.sin(math.radians(angle)) / max(math.dist(here, aim), 4.0))   # degrees per metre
        self._rudder += (self.out.rudder - self._rudder) * dt / (dt + 0.35)
        if v > 1.5 and abs(self._rudder) > 0.15:        # learn how well this aircraft steers
            seen = clamp(self._yaw / v / self._rudder, 0.4 if self.big else 1.5, 12.0)
            self.turn += (seen - self.turn) * dt / 4.0
        wrong = bend - self._yaw / max(v, 1.0)
        want = clamp((bend + 0.4 * wrong) / self.turn, -1.0, 1.0) if v > 0.3 else 0.0
        self.out.rudder += clamp(want - self.out.rudder, -3.0 * dt, 3.0 * dt)

        # Speed: the lever pushes, the brakes hold back; the propeller alone already pulls a little.
        room = min(self._room(), self._runway_busy(here) + 6.0)
        goal = max(self._speeds[self.i], 0.5) if left > 0.3 else 0.0
        if room < self.far:
            goal = min(goal, math.sqrt(2 * self.STOPPING * max(0.0, room - 12.0)))
        if self.hold:
            goal = 0.0
        if goal == 0.0:
            self._push = 0.0
            push = -1.0
        else:
            gain = clamp(0.8 * (goal - v), -0.8, 0.4)
            # near the speed, not rolling yet, or the engines give less than we think and we do not get faster
            if abs(goal - v) < 1.5 or v < 0.5 or goal > v and self._gain < 0.08:
                self._push = clamp(self._push + 0.15 * (goal - v) * dt, -0.3, (1.5 if v < 0.5 else 0.9) if self.light else 0.5)
            if self.light and v > goal:     # what got it rolling is too much now
                self._push = max(-0.3, self._push - 0.6 * dt)
            if not self.big and v > goal + 1.0 and self._gain > -0.3:      # the PC-12 idles so hard that it missed the turn at 27 kt
                self._push = max(-1.5, self._push - 0.8 * dt)
            push = gain - self.CREEP + self._push       # m/s^2 to add
        lever = clamp(27.0 * push, 0.0, self.TOP)
        self.out.lever += clamp(lever - self.out.lever, -30.0 * dt, 12.0 * dt)
        self.out.brake += clamp(clamp(-self.PEDAL * push, 0.0, 1.0 if self.big else 0.8) - self.out.brake, -1.5 * dt, 1.0 * dt)

        self._waited = self._waited + dt if goal == 0.0 or v < 0.1 else 0.0
        if left <= 0.3 and abs(v) < 0.1:
            self._finish(ARRIVED.get(self.spot.kind) or f"parked at {self.spot.name}")
        elif off > 8.0 and self.i > 20:
            self._finish("left the taxiway line")
        elif self._waited > (300.0 if self.hold else 180.0):
            self._finish("ATC told us to hold" if self.hold else "something is in the way")
        return self.out

    def _finish(self, text):
        self.out.lever, self.out.brake, self.out.rudder = 0.0, 1.0, 0.0
        self.result = text
