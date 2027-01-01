"""Getting into the cockpit, looking the aircraft over and starting a jet's engines, against small pretend games."""
import contextlib
import io
import sys
import types

import fly
import preflight

SIZE = (1920, 1080)
BUTTON = dict(text="READY TO FLY", x=1600, r=1800, y=1000, h=30)


class Game:
    """A clock, the variables the bot asks for, and the screen."""
    def __init__(self, camera=30.0, button=True, deaf=False, **values):
        self.clock, self.camera, self.button, self.deaf = 0.0, camera, button, deaf
        self.values = {**dict(fuel=600, weight=60000, most=82000, gear=1, folds=1, on_ground=1, door=0, wind=5, **{"from": 90}, sight=16000), **values}
        self.asked, self.presses, self.steps, self.latest, self.closed = [], 0, 0, None, False
        self.gone = None

    def sleep(self, seconds):
        self.clock += seconds
        if self.gone and self.clock > self.gone:
            self.button, self.gone = False, None
        self.latest = (int(self.clock / 0.6) + 1, [BUTTON] if self.button else [dict(text="ready to fly is a video", x=9, r=99, y=9, h=9)], SIZE)

    def subscribe(self, variables):
        self.asked.append(variables)
        return len(self.asked) - 1

    def poll(self): pass
    def close(self): self.closed = True

    def read(self, did):
        return self.clock, {k: self.camera if k == "camera" else self.values[k] for k in self.asked[did]}

    def click(self, x, y):
        assert self.button and x == 1700 and y == 1015
        self.presses += 1
        if not self.deaf:
            self.gone = self.clock + 2.0        # the picture still shows it for a moment
        return True

    def in_or_out(self):
        self.steps += 1
        if not self.deaf:
            self.camera = 2.0 if self.camera == 30.0 else 30.0
        return True


def get_in(game):
    preflight.time = types.SimpleNamespace(monotonic=lambda: game.clock, sleep=game.sleep)
    return preflight.get_in(game, lambda: game, game.click, game.in_or_out, log=lambda t: None)


def test_ready():
    g = Game()
    assert get_in(g) and (g.presses, g.steps, g.closed) == (1, 1, True), (g.presses, g.steps)


def test_already_inside():
    g = Game(camera=2.0)
    assert get_in(g) and (g.presses, g.steps) == (0, 0)


def test_walking_outside():
    g = Game(button=False)
    assert get_in(g) and (g.presses, g.steps) == (0, 1)


def test_deaf_game():
    g = Game(deaf=True)
    assert not get_in(g) and g.presses <= 3 and g.steps <= 2 and g.closed


def look(course=None, **values):
    g = Game(**values)
    preflight.time = types.SimpleNamespace(monotonic=lambda: g.clock, sleep=g.sleep)
    return preflight.look_over(g, log=lambda t: None, course=course)


def test_look_over():
    assert look() == []
    for word, values in {"fuel": dict(fuel=100), "heavy": dict(weight=90000, fuel=9000), "gear": dict(gear=0), "door": dict(door=1), "wind": dict(wind=40)}.items():
        found = look(**values)
        assert len(found) == 1 and word in found[0], (word, found)
    for off, wind, fine in ((0, 36, True), (30, 40, True), (0, 50, False), (90, 25, True), (90, 35, False), (180, 15, True), (180, 22, False), (-90, 35, False)):
        assert (look(course=2.0, wind=wind, **{"from": (2.0 + off) % 360}) == []) == fine, (off, wind)


class Engines:
    """Two engines and an APU. The first start request is forgotten while the APU spins up."""
    def __init__(self, stuck=False, forgets=True, dead=False):
        self.dead = dead
        self.clock, self.stuck, self.forgets = 0.0, stuck, forgets
        self.apu, self.n2, self.on, self.events, self.keys, self.quit = 0.0, [0.0, 0.0], None, [], [], False

    def event(self, name, value=0):
        self.events.append(name)
        if name == "ENGINE_AUTO_START":
            self.on = None if self.apu < 95 and self.forgets else self.clock
            self.starting = True

    def subscribe(self, variables):
        self.keys = list(variables)
        return 0

    def poll(self): pass
    def switches(self): return set()

    def set(self, var, units, value):
        """As the 737 in the game: left alone it hangs at 18%; lit by hand it runs up."""
        if var.startswith("GENERAL ENG COMBUSTION") and not self.dead:
            n = int(var[-1])
            assert f"MIXTURE{n}_SET" in self.events, "lit without fuel"
            self.n2[n - 1] = 65.0

    def sleep(self, seconds):
        self.clock += seconds
        if "ENGINE_AUTO_START" in self.events:
            self.apu = min(100.0, self.apu + seconds)
        if self.on is not None:
            n = 0 if self.n2[0] < 60 else 1
            if self.n2[n] < 60:
                self.n2[n] = min(18.0 if self.stuck else 65.0, self.n2[n] + 1.5 * seconds)

    def read(self, did):
        v = {"apu": self.apu}
        for n in (1, 2):
            v.update({f"burning{n}": float(self.n2[n - 1] > 25), f"n2{n}": self.n2[n - 1],
                      f"turning{n}": float(self.on is not None and 0 < self.n2[n - 1] < 50)})
        return self.clock, {k: v[k] for k in self.keys}


def start(sim):
    fly.time = types.SimpleNamespace(monotonic=lambda: sim.clock, sleep=sim.sleep)
    me = types.SimpleNamespace(sim=sim, engines=2, after_start=lambda: None)
    with contextlib.redirect_stdout(io.StringIO()):
        fly.Cockpit.start_jet(me)


def test_jet_starts():
    for forgets, stuck in ((True, False), (False, False), (False, True)):
        sim = Engines(forgets=forgets, stuck=stuck)
        start(sim)
        assert min(sim.n2) > 50 and sim.events.count("ENGINE_AUTO_START") == 1 + forgets, (sim.n2, sim.events)


def test_jet_hangs():
    sim = Engines(stuck=True, dead=True)
    try:
        start(sim)
    except fly.Handover as e:
        assert "runway" in str(e) and sim.clock < 300, (e, sim.clock)
    else:
        raise AssertionError("did not notice that the engine hangs")


if __name__ == "__main__":
    tests, failed = [(n, f) for n, f in list(globals().items()) if n.startswith("test_")], 0
    for name, test in tests:
        try:
            test()
            print("ok  ", name)
        except Exception as e:
            failed += 1
            print("FAIL", name, repr(e))
    print(f"{len(tests) - failed} of {len(tests)} passed")
    sys.exit(bool(failed))
