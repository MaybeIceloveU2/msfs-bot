"""Does learning help with aircraft the bot has never seen? Flies made-up ones, with and without it.

    python test_learn.py [how many [the first one]]
"""
import os
import random
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor

import test_jet
import test_pilot
from flight_model import Plane
from jet import Jet, JetPilot
from learn import PITCH, ROLL, Learner, Recorder, fly_pitch, fly_roll, train
from pilot import KT, Aircraft, Mission, Pilot

QUIET = lambda text: None


def stranger(seed):
    """An aircraft nobody has seen: (how to build it, its Pilot)."""
    r = random.Random(seed)
    lazy = r.choice((0.3, 0.4, 0.55, 0.8, 1.2, 1.8, 2.5, 3.0))
    wind = test_pilot.wind(r.uniform(0, 360), r.uniform(0, 8))
    if seed % 3 == 0:
        mass = r.uniform(45000, 72000)
        build = dict(mass=mass, response=lazy, wind=wind, trim_step=r.uniform(0.06, 0.25))
        return test_jet.JetPlane, build, lambda: JetPilot(Jet(**{**test_jet.GAME_737, "weight": mass}),
                                                          Mission(pattern_height=3000.0, aim=400.0), log=QUIET)
    vs1, load = r.uniform(45, 75), r.uniform(600, 1200)
    mass = r.uniform(900, 5000)
    build = dict(vs1=vs1, vs0=vs1 * r.uniform(0.75, 0.9), mass=mass, area=mass * 9.81 / load, power=mass * r.uniform(110, 170),
                 thrust=mass * r.uniform(2.6, 3.4), notches=r.choice((2, 3, 4)), lag=r.uniform(0.6, 2.0), response=lazy,
                 wind=wind, trim_step=r.uniform(0.04, 0.15))
    return Plane, build, lambda: Pilot(Aircraft(build["vs0"], vs1, flap_notches=build["notches"]), Mission(), log=QUIET)


def fly(seed, folder):
    """One circuit. Returns (landed well, what happened, restlessness of the pitch in level flight)."""
    make, build, new_pilot = stranger(seed)
    plane, pilot = make(**build), new_pilot()
    learner = Learner(f"stranger {seed}", pilot, folder, log=QUIET, background=False) if folder else None
    controls, moves, last = pilot.update(plane.state()), [], None
    while plane.t < 2000 and not pilot.result:
        for _ in range(2):
            plane.step(controls, 1 / 60)
            controls.trim = 0
        s = plane.state()
        if learner:
            power = plane.n1 / 100 if make is test_jet.JetPlane else plane.eng
            learner.watch(s, controls.elevator, controls.aileron, getattr(plane, "stab", 0.0) or plane.trim, power)
        controls = pilot.update(s)
        if pilot.phase == "CIRCUIT" and last is not None:
            moves.append(abs(s.pitch - last))
        last = s.pitch
        if plane.ground and pilot.phase in ("CLIMB", "CIRCUIT", "FINAL"):
            break
    down = getattr(pilot, "touchdown", None)
    if learner:
        learner.finish(down)
    good = bool(pilot.result == "landed and stopped" and down[0] > -350 and abs(down[2]) < 8 and plane.max_bank < 35
                and plane.min_ratio > 1.05 and getattr(plane, "tail", 0) < 10 and not getattr(plane, "nose_first", False))
    return good, (f"{down[0]:.0f} ft/min, {down[1]:.0f} m" if down else pilot.result or "crashed"), 30 * sum(moves) / max(1, len(moves))


def case(seed):
    folder = tempfile.mkdtemp()
    try:
        return seed, stranger(seed)[1]["response"], fly(seed, None), [fly(seed, folder) for _ in range(3)]
    finally:
        shutil.rmtree(folder)


def test_model():
    """Training finds the numbers of an aircraft that flies exactly like the model."""
    r, true_pitch, true_roll = random.Random(3), [90.0, 7.0, 4.0, -5.0, 20.0, 1.2], [150.0, 5.0, 2.0]
    pieces = []
    for _ in range(16):
        el, al, rows = 0.0, 0.0, []
        for i in range(80):
            if i % 12 == 0:
                el, al = r.uniform(-0.15, 0.1), r.uniform(-0.2, 0.2)
            rows.append([1.2, el, al, r.uniform(-1, 1) if i == 0 else rows[0][3], 0.5, 1.0, 0.0, 0.0])
        for w, model, column in ((true_pitch, fly_pitch, 6), (true_roll, fly_roll, 7)):
            for row, v in zip(rows, model(w, rows)):
                row[column] = v
        pieces.append([tuple(x) for x in rows])
    pitch, roll = train(pieces=pieces, **PITCH)[0], train(pieces=pieces, **ROLL)[0]
    assert abs(pitch[0] / pitch[1] - 90 / 7) < 1.0, pitch
    assert abs(roll[0] / roll[1] - 30) < 2.0, roll
    recorder = Recorder()
    for i in range(1000):
        recorder.add(i / 60, 2.0, 0.0, 100, 0, 0, 0, 0, 0.5, i < 300)
    assert len(recorder.pieces) == 2, len(recorder.pieces)
    print("ok   training finds the numbers of a known aircraft")


def main():
    test_model()
    count, start = [int(a) for a in sys.argv[1:3]] + [24, 0][len(sys.argv[1:3]):]
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        results = list(pool.map(case, range(start, start + count)))
    for seed, lazy, without, flights in results:
        print(f"{'jet ' if seed % 3 == 0 else 'prop'} {seed:3} controls x{lazy:<4} without: {'ok  ' if without[0] else 'FAIL'} {without[1]:22} {without[2]:4.2f}   "
              + "   ".join(f"{'ok  ' if f[0] else 'FAIL'} {f[1]:20} {f[2]:4.2f}" for f in flights))
    without, *learnt = [sum(c[0] for c in column) for column in zip(*([w, *f] for _, _, w, f in results))]
    print(f"landed well: {without} of {count} without learning; {', '.join(map(str, learnt))} on the first, second and third flight with it")
    return 0 if learnt[-1] >= max(without, 0.9 * count) else 1


if __name__ == "__main__":
    sys.exit(main())
