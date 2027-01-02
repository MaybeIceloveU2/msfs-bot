"""The rules for the Career, on a pretend game that shows the texts read from the real one. Needs no game."""
import types

import career
from career import Again, Round, Screen, Trouble
from inputs import SkipKey
from steps import Steps

quiet = lambda *_: None


def line(text, x, y, h=20):
    return dict(text=text, x=x, y=y, r=x + 9 * len(text), h=h)


class Clock:
    now = 100.0
    def monotonic(self): return self.now
    def sleep(self, seconds): self.now += seconds


class Game:
    """The mission's page, the aircraft's pages, and the panel with the Mission Steps. A new picture every 0.6 s."""
    error = None

    def __init__(self, clock, page="mission", engine="Good", have=416, needed=312, repairs=True, check="in 24 hr", deaf=(), frozen=False, red=False):
        self.red = red      # white on red until it is filled up, the fuel cannot be read
        self.clock, self.page, self.engine, self.have, self.needed, self.repairs, self.check, self.deaf = clock, page, engine, have, needed, repairs, check, deaf
        self.frozen = frozen        # Skip does nothing either
        self.wish, self.paid, self.steps_done, self.skipped, self.began, self.keys, self.changed = have, [], 0, [], clock.now, [], clock.now

    @property
    def latest(self):
        return int(self.clock.now / 0.6), [l for l in self.lines() if not (self.bright and l["text"] == "anage Aircraft")], (1920, 1080)

    bright = False      # a button in front of a bright window cannot be read
    blind = False       # the figures cannot be read while filling up for the first time
    orders = True       # the check-up can be ordered
    fills = career.VK_PAGE_UP       # the other one takes fuel out again, but not what was in the tank
    clipped = False     # the first letter of "Manage Fuel" is not read
    massless = False    # nor the whole weight once the fuel is paid

    def go(self, page):
        self.page, self.changed = page, self.clock.now

    def lines(self):
        if self.page == "mission":
            return [line("Cirrus", 1572, 236), line("anage Aircraft", 1588, 341), line("hange Aircraft", 1585, 373), line("511 km", 1573, 875),
                    line(f"{self.needed} kg", 1743, 875), line("Fly", 1573, 1025)]
        if self.page in ("care", "care pay", "care check"):
            rows = [line("Maintenance", 90, 187), line("Fuel and Payload", 402, 187), line("Condition", 1341, 365), line("Update check up", 96, 550),
                    line("Delegated maintenance", 383, 550), line(self.check, 301, 647), line("Engine", 694, 660), line(self.engine, 1356, 659)]
            return rows + [line("• Good", 1341, 418 + 35 * n) for n in range(7)] + ([line("Pay", 650, 608)] if "pay" in self.page else [line("Update check up?", 635, 391), line("Check up", 647, 608)] if "check" in self.page else [])
        if self.page in ("fuel", "filling", "fuel pay"):
            shown = self.have if self.page == "fuel" else self.wish
            return [line("uel and Payload", 412, 187), line("" if self.red and not self.paid and self.page == "fuel" or self.blind and self.page == "filling" and self.wish != self.have and not self.paid else f"{shown // 10} {shown % 10} kg", 410, 618), line("/ 907 kg", 417, 661), line("" if self.massless and (self.paid or self.massless == "always") else f"2,{shown - 344:03d} kg", 1289, 638),
                    line("/ 2,722 kg", 1300, 681), line(("anage Fuel" if self.clipped else "Manage Fuel") if self.page == "fuel" else "Refuel", 105, 935)] + ([line("Refuel?", 637, 391), line("Pay", 650, 608)] if "pay" in self.page else [])
        if self.page == "film":
            if self.clock.now - self.changed > 60:
                self.go("Taxi")
            return [line("Skip", 68, 1027)]
        if self.page == "ready":
            return [line("Ready to fly", 1600, 1030)]
        if self.page == "menu":
            return [line("Resume", 100, 300), line("Restart", 100, 400)]
        if self.page == "sure":
            return [line("Restart the mission?", 700, 300), line("Yes", 700, 600)]
        if self.page == "loading":
            return []
        if self.page == "done":
            return [line("Mission Performances", 39, 462), line("Next", 1583, 1026)]
        steps = {"In": ["Press to announce taxi to parking via radio"], "End of flight": ["Hold CTRL + SHIFT + E to", "complete shutdown procedure"], "Drive": ["Follow the taxi ribbon"], "Hidden": ["Press release parking brakes"], "turning": ["Wait for engine shutdown"],
                 "Preflight": ["Remove chocks", "Remove engine cover"], "Taxi": ["Press to request taxi clearance", "Press to acknowledge taxi clearance via radio", "Stop before holdshort line"],
                 "Takeoff": ["Press to request takeoff clearance via radio"]}[self.page]
        rows = [line("@ Mission Steps", 1524, 75), line({"Hidden": "Taxi", "turning": "End of flight"}.get(self.page, self.page), 1526, 112)] + [line(t, 1567, 150 + 50 * n) for n, t in enumerate(steps[self.steps_done:])]
        return rows + ([line({"Preflight": "Hold +@to skip to Taxi", "Taxi": "Hold skip to takeoff", "In": "Hold skip to shutdown"}[self.page], 1527, 80 + 50 * len(rows))] if self.page in ("Preflight", "Taxi", "In") else [])

    def click(self, x, y):
        hit = next((l["text"] for l in self.lines() if l["x"] <= x <= l["r"] and l["y"] <= y <= l["y"] + l["h"]), None)
        after = {("mission", "anage Aircraft"): "care", ("mission", "Fly"): "Preflight", ("care", "Fuel and Payload"): "fuel", ("care", "Update check up"): "care check",
                 ("care", "Delegated maintenance"): "care pay", ("fuel", "Manage Fuel"): "filling", ("fuel", "anage Fuel"): "filling", ("filling", "Refuel"): "fuel pay", ("ready", "Ready to fly"): "Preflight",
                 ("menu", "Restart"): "sure", ("sure", "Yes"): "loading"}.get((self.page, hit))
        if hit == "Pay" and self.page == "fuel pay":
            self.paid.append("fuel")
            self.have, after = self.wish, "fuel"
        elif hit == "Pay" or hit == "Check up" and self.orders:
            self.paid.append("care")
            self.engine, self.check, after = "Good" if self.repairs else self.engine, "in 25 hr", "care"
        elif hit == "Check up":
            after = "care"
        assert after, f"clicked {hit!r} on {self.page}"
        self.go(after)
        return True

    def key(self, vk):
        self.keys.append(vk)
        if vk == career.VK_ESCAPE:
            self.go("mission" if self.page in ("care", "fuel") else "menu")
        elif vk in (career.VK_PAGE_UP, career.VK_PAGE_DOWN) and self.page == "filling":
            self.wish = min(907, self.wish + 49) if vk == self.fills else max(self.have, self.wish - 49)
        elif vk == career.VK_SPACE and self.page == "film":
            self.go("Taxi")
        elif vk == career.VK_RETURN and self.page == "Taxi" and self.page not in self.deaf and self.steps_done < 2:
            self.steps_done += 1
        return True

    def skip(self):
        self.skipped.append(self.page)
        assert self.page in ("Preflight", "Taxi", "In", "Hidden"), f"skipped on {self.page}"
        if self.frozen:
            return True
        self.go({"Preflight": "film", "Taxi": "Takeoff", "In": "End of flight", "Hidden": "End of flight"}[self.page])
        self.steps_done = 0
        return True

    def poll(self): pass


def game(**how):
    clock = Clock()
    career.time = types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
    g = Game(clock, **how)
    return g, Screen(g, g.click, g.key, clock.sleep)


def refuses(what, *args):
    try:
        what(*args)
    except Trouble as e:
        return str(e)
    raise SystemExit("this should not have been accepted")


# Fuel and maintenance.
g, page = game()
assert career.look_after(page, quiet) and g.page == "Preflight" and g.paid == ["fuel"] and 468 <= g.have <= 520, (g.page, g.paid, g.have)
g, page = game(have=560)
assert career.look_after(page, quiet) and not g.paid                                    # full enough
g, page = game(needed=700, have=800)
assert career.look_after(page, quiet) and not g.paid                                    # no room left for the passengers' weight
g, page = game(red=True)[:2]
assert career.look_after(page, quiet) and g.page == "Preflight" and g.paid == ["fuel"] and 468 <= g.have <= 520, (g.page, g.paid, g.have)
assert "only" in refuses(career.look_after, game(needed=850)[1], quiet)
g, page = game(have=360, needed=450)
g.blind = True
assert career.look_after(page, quiet) and g.paid == ["fuel", "fuel"] and 640 <= g.have <= 710, (g.paid, g.have)       # stopped too early: once more
g, page = game(have=360, needed=450)
g.massless = True
assert career.look_after(page, quiet) and g.page == "Preflight" and g.paid == ["fuel"] and g.have >= 640, (g.page, g.paid, g.have)
for have, red, least, most in ((360, False, 540, 600), (360, True, 540, 600), (600, False, 600, 600)):      # never readable: a fifth more than needed
    g, page = game(have=have, needed=450, red=red)
    g.massless = "always"
    assert career.look_after(page, quiet) and g.page == "Preflight" and least <= g.have <= most, (have, red, g.page, g.paid, g.have)
g, page = game(have=360, needed=450)
g.fills = career.VK_PAGE_DOWN
assert career.look_after(page, quiet) and g.page == "Preflight" and g.paid == ["fuel"] and 640 <= g.have <= 730, (g.page, g.paid, g.have)
g, page = game(have=360, needed=450)
g.clipped = True
assert career.look_after(page, quiet) and g.page == "Preflight" and g.paid == ["fuel"] and g.have >= 640, (g.page, g.paid, g.have)
g, page = game()
g.bright = True
assert career.look_after(page, quiet) and g.page == "Preflight" and g.paid == ["fuel"], (g.page, g.paid)
g, page = game(engine="Worn", have=560)
assert career.look_after(page, quiet) and g.paid == ["care"]
g, page = game(engine="New", have=560)
assert career.look_after(page, quiet) and not g.paid
g, page = game(check="in 50 min", have=560)
assert career.look_after(page, quiet) and g.paid == ["care"]
g, page = game(check="in 02 hr", have=560)
g.orders = False
assert "check-up" in refuses(career.look_after, page, quiet) and not g.paid
assert "worn" in refuses(career.look_after, game(engine="Worn", repairs=False)[1], quiet)
g, page = game(page="Taxi")
assert not career.look_after(page, quiet) and not g.keys                                # already under way
assert career.kilos([line("/ 2,722 kg", 0, 9), line("1 ,656 kg", 0, 1), line("511 km", 0, 5)]) == [1656, 2722]

# To the runway: everything on the ground is skipped, but not before ATC and the passengers have been told.
for start in ("Preflight", "ready", "film", "Taxi", "Takeoff"):
    g, page = game(page=start)
    assert career.to_the_runway(g, g, g.click, g.key, g.skip, quiet) and g.page == "Takeoff", start
    assert g.skipped == ([] if start == "Takeoff" else ["Taxi"] if start in ("film", "Taxi") else ["Preflight", "Taxi"]), (start, g.skipped)
    assert start == "Takeoff" or g.keys.count(career.VK_RETURN) >= 2
g, page = game(page="Taxi", deaf=("Taxi",))                                             # Enter does nothing: Skip leads past it
assert career.to_the_runway(g, g, g.click, g.key, g.skip, quiet) and g.skipped == ["Taxi"] and g.keys.count(career.VK_RETURN) >= Steps.TRIES
g, page = game(page="Taxi", deaf=("Taxi",), frozen=True)                                # nor does Skip: begin again
assert not career.to_the_runway(g, g, g.click, g.key, g.skip, quiet) and g.skipped == ["Taxi"] * 2, g.skipped
assert set(g.keys) == {career.VK_RETURN} and Steps.TRIES <= len(g.keys) <= 2 * Steps.TRIES, g.keys      # there are two such steps
career.restart(page, quiet)
assert g.page == "loading"
assert "runway" in refuses(career.to_the_runway, g, g, g.click, g.key, g.skip, quiet)

# After the landing: the step for Enter stays open there, as at Beihai, and the skip is taken all the same.
def to_the_end(page):
    g, _ = game(page=page)
    still, ends = [], []
    done = career.to_the_end(g, g, Steps(lambda: g.key(career.VK_RETURN), quiet), g.skip, lambda: ends.append(g.page) or g.go("done") or True, lambda: still.append(1), quiet)
    return done, g, ends, still
done, g, ends, still = to_the_end("In")
assert done and g.skipped == ["In"] and ends == ["End of flight"] and still and 1 <= g.keys.count(career.VK_RETURN) <= 2, (done, g.skipped, ends, g.keys)
done, g, ends, still = to_the_end("Drive")          # nothing offered: we drive to the stand ourselves
assert not done and not g.skipped and not ends
done, g, ends, still = to_the_end("Hidden")         # the window with the radio covers the offer, as at Matsumoto
assert done and g.skipped == ["Hidden"] and ends == ["End of flight"], (done, g.skipped, ends)

for windy in (False, True):                          # the wind keeps the propeller turning, as at Miyakejima
    g, _ = game(page="In")
    calmed, said = [], []
    if not windy:
        poll, g.poll = g.poll, lambda: g.go("done") if g.page == "turning" and g.clock.now - g.changed > 20 else None
    assert career.to_the_end(g, g, Steps(lambda: g.key(career.VK_RETURN), quiet), g.skip, lambda: g.go("turning") or True, lambda: None, said.append,
                             calm=lambda: calmed.append(g.clock.now - g.changed) or g.go("done"))
    assert len(calmed) == windy and g.page == "done" and said[-1] == "the mission is complete", (windy, calmed, g.page, said)

# When is a step stuck?
def read(steps, texts, times, start=0.0, phase="Climb"):
    found = []
    for n in range(times):
        steps.step([line("@ Mission Steps", 1524, 75), line(phase, 1526, 112)] + [dict(line(t.rstrip("*"), 1567, 150 + 50 * k), green=t.endswith("*")) for k, t in enumerate(texts)], start + n)
        found.append(steps.stuck(start + n))
    return found
ask = "Press to accept instructions via radio"
s = Steps(lambda: True, quiet)
assert not any(read(s, [ask], 40)) and any(read(s, [ask], 40, 40.0))
assert not any(read(s, [ask + "*"], 20, 90.0)) and not any(read(Steps(lambda: True, quiet), [ask + "*"], 200))
s = Steps(lambda: True, quiet)
assert not any(read(s, [ask], 20) + read(s, ["Climb to 6km"], 100, 20.0))               # it went away
assert not any(read(Steps(lambda: True, quiet), ["Fly to KLAX"], 300))
for text, where in (("Hold + to skip to descent", "descent"), ("HOId@+Cltoskipt0descent", "descent"), ("Skip to descent", "descent"), ("Hold + C] to skip to takeoff", "takeoff"),
                    ("Hold +@to skip to Taxi", "taxi"), ("Hold A", None), ("Fly to KLAX", None)):
    s = Steps(lambda: True, quiet)
    read(s, ["Fly to MAIKO", text], 1)
    assert s.skip is None                                                               # one reading may be wrong
    read(s, ["Fly to MAIKO", text], 2)
    assert s.skip == where, (text, s.skip)

for phase, landed, where in (("Taxi", True, "shutdown"), ("Taxi", False, "takeoff"), ("Preflight", False, "taxi"), ("Approach", False, None)):
    s = Steps(lambda: True, quiet)
    s.landed = landed
    read(s, ["Stop at parking stand", "Hold ALT"], 3, phase=phase)                      # white on blue: the rest was not read
    assert s.skip == where, (phase, landed, s.skip)

s = Steps(lambda: True, quiet)                                                           # ATC is still to answer: no skip yet
read(s, ["Press to request taxi clearance via radio", "Hold skip to takeoff"], 3, phase="Taxi")
assert s.half_said(10.0) and s.half_said(120.0) and not s.half_said(160.0)
read(s, ["Press to acknowledge taxi clearance via radio", "Hold skip to takeoff"], 3, 20.0, phase="Taxi")
assert s.half_said(24.0) and not s.half_said(30.0)

# Skip in the air: only once the climb is over, well above the ground and at speed; and then the game moves us.
state = lambda **k: types.SimpleNamespace(**{**dict(t=500.0, lat=19.0, lon=105.6, alt=20000.0, agl=20000.0, ias=160.0, bank=0.0, on_ground=False), **k})
pilot = lambda phase="CIRCUIT": types.SimpleNamespace(phase=phase, ac=types.SimpleNamespace(approach=80.0))
offered = types.SimpleNamespace(skip="descent", waiting=lambda now: False)
def tries(steps=offered, phase="CIRCUIT", **k):
    pressed, r = [], Round()
    for now in (1000.0, 1015.0, 1030.0):
        r.watch(state(**k), pilot(phase), steps, lambda: pressed.append(1) or True, now, quiet)
    return len(pressed)
assert tries() == 1 and tries(on_ground=True) == tries(agl=800.0) == tries(ias=60.0) == tries(bank=25.0) == tries(phase="FINAL") == 0
assert tries(types.SimpleNamespace(skip=None, waiting=lambda now: False)) == tries(types.SimpleNamespace(skip="takeoff", waiting=lambda now: False)) == 0
assert tries(types.SimpleNamespace(skip="descent", waiting=lambda now: True)) == 0       # first tell the passengers
r, pressed = Round(), []
for n in range(200):
    r.watch(state(t=500.0 + n, lat=19.0 + 0.001 * n), pilot(), offered, lambda: pressed.append(n) or True, 1000.0 + n, quiet)
assert pressed == [20, 60, 100]                                                         # not for ever
class Hidden:                                                                            # Task Manager lay over the game: that is no try
    kept_out, pressed = False, []
    def __call__(self):
        self.pressed.append(n)
        self.kept_out = n < 300
        return True
r, hidden = Round(), Hidden()
for n in range(600):
    r.watch(state(t=500.0 + n, lat=19.0 + 0.001 * n), pilot(), offered, hidden, 1000.0 + n, quiet)
assert hidden.pressed == [20 + 40 * k for k in range(10)], hidden.pressed
try:
    r.watch(state(t=702.0, lat=20.9), pilot(), offered, lambda: 1 / 0, 1202.0, quiet)
    raise SystemExit("did not notice that the game had moved us")
except Again:
    assert r.skipped
r.watch(state(t=703.0, lat=20.9), pilot(), offered, lambda: 1 / 0, 1303.0, quiet)       # skipped once, never again
Round().watch(state(lat=30.0), pilot("FINAL"), offered, lambda: 1 / 0, 1.0, quiet)

# ATC comes in with a clearance while the skip is offered: answer first, then 20 quiet seconds.
r, pressed = Round(), []
for n in range(60):
    asks = types.SimpleNamespace(skip="descent", waiting=lambda now: 15 <= n < 25)
    r.watch(state(), pilot(), asks, lambda: pressed.append(n) or True, 1000.0 + n, quiet)
assert pressed == [45], pressed

# "Climb to 4550m" while the game's plan says 14,000 ft: up to 15,000, asked for once.
steps, orders, r = Steps(lambda: True, quiet), [], Round()
for n in range(3):
    steps.step([line("@ Mission Steps", 1524, 75), line("Climb", 1526, 112), line("Climb to 4550m", 1567, 150), line("Fly to URDET", 1567, 200)], n)
climber = pilot("CIRCUIT")
climber.pattern_alt, climber.assign_altitude = 14000.0, orders.append
for n in range(3):
    r.watch(state(), climber, steps, lambda: 1 / 0, n, quiet)
assert orders == [15000.0] and round(steps.climb) == 14928, (orders, steps.climb)
# Level, and the step is still open: higher, but not without end, and not while we are still climbing.
climber.pattern_alt = 15000.0
for n in range(30, 80):
    r.watch(state(alt=12000.0), climber, steps, lambda: 1 / 0, n, quiet)
assert orders == [15000.0]
def higher(alt):
    orders.append(alt)
    climber.pattern_alt = alt
climber.assign_altitude = higher
for n in range(100, 900):
    r.watch(state(alt=climber.pattern_alt), climber, steps, lambda: 1 / 0, n, quiet)
assert orders == [15000.0 + 500.0 * k for k in range(6)], orders
climber.assign_altitude = orders.append
orders[1:] = []
climber.pattern_alt, r = 16000.0, Round()
r.watch(state(), climber, steps, lambda: 1 / 0, 9.0, quiet)
assert orders == [15000.0]

# The next mission: only those with the VIP sign, the best paid one first, if our aircraft can do it and the move is cheap.
class Menu:
    """The pages from the end of a mission to the hangar of the next, with the texts as they were read in the game."""
    error = None
    rows = [("Commodity transport for Yen Bai", 264840, "VVAA", 0), ("VIP taxi flight #TAH1710- Hanoi - LAST CA", 181320, "VVPO", 7170),
            ("Private Charter #TAH8010- Nanning - CHECK-IN", 190390, "SHRT", 0), ("Private Charter #TAH2410- Guangzhou - FLIGHT", 195000, "VVFA", 91260)]

    def __init__(self, clock, here=True, moves="Cirrus Vision Jet G2"):
        self.clock, self.page, self.open, self.wide, self.nexts, self.moves, self.done = clock, "after", False, here, 3, moves, []
        self.only = self.kinds = self.free = False

    @property
    def latest(self):
        return int(self.clock.now / 0.6), self.lines(), (1920, 1080)

    def airport(self, code):
        return None if code == "VVGI" else dict(alt=500.0, runways=[dict(length=700.0 if code == "SHRT" else 1998.0 if code == "VVGL" else 1029.0)])

    def lines(self):
        top = [line("Pilot#1234 179,905 cr.", 1385, 32)]
        if self.page == "after":
            return [line("Mission Payout", 590, 286), line("Total income 134,940 Cr.", 1374, 421), line("Next", 1613, 1026)]
        if self.page == "hq":
            return top + [line("Missions", 1314, 722), line("Certification", 63, 725), line("Companies", 719, 728), line("-60,078 Cr.", 718, 935)]
        if self.page == "filters":
            return top + [line("Filters (1)" if self.only else "Filters", 33, 293), line("Specializations", 69, 443)] + (
                [line("Cargo Transport - Medium", 69, 618), line("Charter Service - Private", 69, 661)] if self.kinds else [])
        if self.page == "map":
            found = [line("Missions", 27, 248)] + top
            if self.open:
                found.append(line("Filters (1)" if self.only else "Iters", 48, 293))
                for n, (title, pay, _, _) in enumerate([r for r in self.rows if "#" in r[0] or not self.only] if self.wide else self.rows[:1]):
                    found += [line(title, 65, 338 + 76 * n), line("@ 45min", 66, 369 + 76 * n), line(f"{pay:,}Cr.", 241, 370 + 76 * n)]
            return found
        if isinstance(self.page, tuple):
            _, _, code, cost = self.page
            return top + [line(code + " o", 32, 688), line("o VVGI", 442, 694), line("Runway 36 @", 33, 722), line("Accept Mission", 1572, 1026),
                          line(f"Min transfer cost: {cost:,} Cr." if cost else "1 aircraft available", 1616, 829)]
        if self.page == "move":
            return top + [line("Z Transfer Closest Aircraft", 215, 324), line("..•g--— " + self.moves, 6, 591), line("7,170 cr.", 621, 830), line("Purchase aircraft", 1229, 325)]
        return top + [line("Cirrus", 1572, 236), line("Vision Jet G2", 1572, 264), line("Fly", 1573, 1025)]

    def click(self, x, y):
        hit = next((l["text"] for l in self.lines() if l["x"] <= x <= l["r"] and l["y"] <= y <= l["y"] + l["h"]), None)
        self.done.append(hit)
        if self.page == "after":
            assert hit == "Next"
            self.nexts -= 1
            self.page = "after" if self.nexts else "hq"
        elif self.page == "hq":
            assert hit == "Missions"
            self.page = "map"
        elif self.page == "map":
            if (round(x), round(y)) == (338, 208):
                self.free = True
            elif hit is None:
                assert abs(x - 449) < 5 and abs(y - 258) < 5, (x, y)
                self.open = not self.open
            elif hit == "Iters":
                self.page = "filters"
            else:
                assert self.free, "the tab for employees"
                self.page = next(r for r in self.rows if r[0] == hit)
        elif self.page == "filters":
            if abs(y - 300) < 12:
                self.page = "map"
            elif hit == "Specializations":
                self.kinds = True
            else:
                assert hit is None and self.kinds and abs(x - 435) < 5 and abs(y - 670) < 15, (hit, x, y)
                self.only = True
        elif isinstance(self.page, tuple):
            assert hit == "Accept Mission"
            self.page = "move" if self.page[3] else "hangar"
        elif self.page == "move":
            assert hit == "7,170 cr.", hit
            self.page = "hangar"
        return True

    def key(self, vk):
        if vk == career.VK_ESCAPE:
            self.page, self.open, self.wide = "map", False, False
        elif vk == career.VK_MINUS:
            self.wide = True
        return True

def menu(**how):
    clock = Clock()
    career.time = types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
    g = Menu(clock, **how)
    return g, Screen(g, g.click, g.key, clock.sleep)

for here in (True, False):
    g, page = menu(here=here)
    assert career.headquarters(page, quiet) == 179905 and g.page == "hq"
    assert career.next_mission(page, g.airport, log=quiet) and g.page == "hangar" and "7,170 cr." in g.done
    assert not any("Commodity" in (d or "") for d in g.done) and g.only, g.done         # no cargo
assert career.airports("ZI-JAS") == ["ZUAS"] and career.airports("Zppp") == ["ZPPP"] and career.airports("O") == []
# The reader cut the words short at the headquarters after Kunming, and the bot never saw that it was there.
for words, there in ((("Missions", "Certificatio"), True), (("Missions", "Specializatio"), True), (("Missions", "Companies"), False), (("Certification",), False)):
    page = Screen(None, None, None)
    page.lines, page.look = [line(w, 63, 725) for w in words], lambda: None
    assert career.at_headquarters(page) == there, words
g, page = menu()
g.rows = [("VIP Charter #TAH1111 - Far", 236000, "VVFA", 40000), ("VIP Charter #TAH2222 - Near", 225000, "VVPO", 7170), ("VIP Charter #TAH3333 - Low", 100000, "VVPO", 0)]
career.headquarters(page, quiet)
assert career.next_mission(page, g.airport, log=quiet) and [d for d in g.done if "TAH" in (d or "")] == [g.rows[0][0], g.rows[1][0]], g.done     # what is left counts
g, page = menu(moves="Cessna 208B Grand Caravan")
career.headquarters(page, quiet)
assert "another aircraft" in refuses(career.next_mission, page, g.airport, "vision jet", quiet) and "7,170 cr." not in g.done
for scale, key, steps in (("6.67 km", career.VK_MINUS, 9), ("33.76 km", career.VK_MINUS, 0), ("234.96 km", career.VK_PLUS, 10), ("", career.VK_MINUS, 9)):
    assert career.zooming(types.SimpleNamespace(between=lambda *a: [line(scale, 1822, 1022)])) == [key] * steps, scale
assert career.credits("@ 181,320Cr.") == 181320 and career.credits("in 24 hr") is None
assert career.balance("SomePilot#3856 1 024 806 cr.") == 1024806 == career.balance("SomePilot#3856 1 024806 cr") == career.balance("SomePilot#3856 1,024,806 cr.") and career.balance("Pilot#38 732,876 cr.") == 732876
assert career.balance("SomePilot#3856 cr.") is None
assert SkipKey.HOLD > 3
page = [line("Mission Failed", 120, 120), line("You crashed your aircraft.", 120, 295), line("Next", 132, 665)]
assert career.failed((1, page, (1920, 1080))) == "You crashed your aircraft." and not career.failed(None) and not career.failed((1, page[1:], (1920, 1080)))
for text, codes in (("RJSC o", ["RJSC"]), ("o RJAF", ["RJAF"]), ("RJSC o o RJAF", ["RJSC", "RJAF"]), ("Z NAA o", ["ZNAA"]), ("o Z YUH", ["ZYUH"]), ("Z NAA O", ["ZNAA"]), ("zswz", ["ZSWZ"]), ("o zSWZ", ["ZSWZ"]), ("RCYU o", ["RCYU"]), ("O", []), ("Runway03 @", []), ("Departure", []),
                    ("Mission Schedule", []), ("Runway 21 @", []), ("4 Runway 03R Z", []), ("Runway 03R 4", []), ("Runway 03R", []), ("KX2 o", []), ("", [])):
    assert career.airports(text) == codes, (text, career.airports(text))

# After a crash: wait until the game has put the aircraft back.
import fly


class Wreck:
    def __init__(self, back, anew=False):
        self.raw, self.n, self.back, self.anew = dict(crashed=1.0), 0, back, anew

    def sample(self, timeout):
        self.n += 1
        fly.time.now += timeout
        if self.n == self.back and self.anew:
            raise fly.Restarted("the flight was restarted")
        self.raw = dict(crashed=float(not self.back or self.n < self.back))
        return True


fly.time = types.SimpleNamespace(now=0.0, monotonic=lambda: fly.time.now)
assert fly.put_back(Wreck(20)) and fly.put_back(Wreck(20, anew=True)) and not fly.put_back(Wreck(0))

print("career: all passed")
