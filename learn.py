"""Learning an aircraft from flying it.

A small model of the aircraft is trained on what really happened: it "flies" pieces of a few seconds with
the recorded control positions, and its numbers are adjusted until it does what the aircraft did. Nothing
is told about the type; the numbers come from the flight alone, so it works for aircraft never seen before.
"""
import json
import math
import os
import re
import threading

from pilot import KT, FT, clamp

SPEED = 100.0           # kt; the numbers are for this airspeed, forces grow with its square
STEP, LENGTH = 0.05, 80     # s between samples; samples in a piece


class Recorder:
    """Collects pieces of flight, evenly spaced in time: rows of (r, elevator, aileron, trim, power, path, pitch, bank)."""

    def __init__(self):
        self.pieces, self._rows, self._last, self._next = [], [], None, None

    def add(self, t, pitch, bank, ias, vs, elevator, aileron, trim, power, ground):
        path = math.degrees(math.asin(clamp(vs / 60 * FT / max(ias * KT, 1.0), -0.5, 0.5)))
        row = ((ias / SPEED) ** 2, elevator, aileron, trim, power, path, pitch, bank)
        last, self._last = self._last, (t, row)
        if ground or ias < 40 or last is None or not 0.0 < t - last[0] < 0.2 or abs(bank - last[1][7]) > 90:
            self._rows, self._next = [], None
            return
        if self._next is None:
            self._next = t
        while self._next <= t:
            k = clamp((self._next - last[0]) / (t - last[0]), 0.0, 1.0)
            self._rows.append(tuple(a + (b - a) * k for a, b in zip(last[1], row)))
            self._next += STEP
        if len(self._rows) >= LENGTH:
            self.pieces.append(self._rows[:LENGTH])
            self._rows = self._rows[LENGTH:]

    def gap(self):
        """What comes next does not follow on what came before."""
        self._rows, self._last, self._next = [], None, None


def _slope(rows, i):
    return sum((k - 1.5) * rows[k][i] for k in range(4)) / (5.0 * STEP)


def fly_pitch(w, rows):
    """The pitch the model expects over a piece, from its start and the controls alone."""
    elev, stiff, trim, power, bias, damp = w
    pitch, q, out = rows[0][6], _slope(rows, 6), []
    for r, el, _, tr, pw, path, _, _ in rows:
        out.append(pitch)
        root = math.sqrt(r)
        push = r * (elev * el - stiff * (pitch - path) + trim * tr + power * pw + bias)
        q = (q + push * STEP) / (1.0 + max(0.0, damp) * root * STEP)
        pitch = clamp(pitch + q * STEP, -90.0, 90.0)
    return out


def fly_roll(w, rows):
    ail, damp, bias = w
    bank, p, out = rows[0][7], _slope(rows, 7), []
    for r, _, al, _, _, _, _, _ in rows:
        out.append(bank)
        p = (p + r * (ail * al + bias) * STEP) / (1.0 + max(0.0, damp) * math.sqrt(r) * STEP)
        bank = clamp(bank + p * STEP, -180.0, 180.0)
    return out


def solve(A, b):
    n = len(b)
    M = [row[:] + [v] for row, v in zip(A, b)]
    for i in range(n):
        top = max(range(i, n), key=lambda k: abs(M[k][i]))
        M[i], M[top] = M[top], M[i]
        if abs(M[i][i]) < 1e-12:
            return None
        for k in range(n):
            if k != i:
                f = M[k][i] / M[i][i]
                M[k] = [a - f * c for a, c in zip(M[k], M[i])]
    return [M[i][n] / M[i][i] for i in range(n)]


def _errors(model, w, pieces, column):
    out = []
    for rows in pieces:
        for guess, row in zip(model(w, rows)[4::4], rows[4::4]):
            e = guess - row[column]
            out.append(math.copysign(math.sqrt(2 * abs(e) - 1), e) if abs(e) > 1 else e)    # outliers count less
    return out


def train(model, column, start, scale, pieces, known=None, trust=0.05, rounds=25):
    """Adjusts the numbers of the model (Levenberg-Marquardt). `known`: what earlier flights taught, held on to
    with the weight `trust` per sample where this data says little."""
    known, w, damping = known or start, list(known or start), 1e-2
    n, m = len(w), len(pieces) * (LENGTH // 4 - 1)
    if not m:
        return list(w), 0.0
    hold = [trust * trust * m * 0.01 / (s * s) for s in scale]
    cost = lambda e, w: sum(x * x for x in e) + sum(h * (a - b) ** 2 for h, a, b in zip(hold, w, known))
    e = _errors(model, w, pieces, column)
    now = cost(e, w)
    for _ in range(rounds):
        J = []
        for i in range(n):
            d = 1e-3 * scale[i]
            moved = _errors(model, [v + d * (k == i) for k, v in enumerate(w)], pieces, column)
            J.append([(b - a) / d for a, b in zip(e, moved)])
        A = [[sum(a * b for a, b in zip(J[i], J[k])) for k in range(n)] for i in range(n)]
        g = [-sum(a * b for a, b in zip(J[i], e)) - hold[i] * (w[i] - known[i]) for i in range(n)]
        for i in range(n):
            A[i][i] += hold[i]
        better = False
        for _ in range(8):
            step = solve([[A[i][k] + (damping * (A[i][i] + 1e-9) if i == k else 0.0) for k in range(n)] for i in range(n)], g)
            if step:
                new = [a + b for a, b in zip(w, step)]
                errors = _errors(model, new, pieces, column)
                c = cost(errors, new)
                if c < now:
                    better = c < 0.999 * now
                    w, e, now, damping = new, errors, c, damping / 4
                    break
            damping *= 5
        if not better:
            break
    return w, math.sqrt(sum(x * x for x in e) / m)


PITCH = dict(model=fly_pitch, column=6, start=[60.0, 8.0, 5.0, 0.0, 0.0, 1.5], scale=[60.0, 8.0, 8.0, 10.0, 10.0, 2.0])
ROLL = dict(model=fly_roll, column=7, start=[100.0, 4.0, 0.0], scale=[100.0, 4.0, 5.0])


def lively(pieces, most=60):
    """The pieces with the most movement in them; quiet cruise teaches nothing."""
    def move(rows):
        spread = lambda i: max(r[i] for r in rows) - min(r[i] for r in rows)
        return spread(6) + 0.5 * spread(7) + 20 * spread(1) + 10 * spread(2)
    return sorted(pieces, key=move, reverse=True)[:most]


def skill(part, w, pieces):
    """1: the model knows exactly what the aircraft will do in the next seconds; 0: no better than
    "it goes on turning as it does now"; below 0: worse than that."""
    ours = base = 0.0
    for rows in pieces:
        i = part["column"]
        rate = _slope(rows, i)
        for k, guess in enumerate(part["model"](w, rows)):
            ours += (guess - rows[k][i]) ** 2
            base += (rows[0][i] + rate * k * STEP - rows[k][i]) ** 2
    return 1.0 - ours / max(base, 1e-9)


class Learner:
    """Watches one flight, trains the model now and then, and sets how firmly the pilot moves the controls.
    What it learnt is kept in `folder`, one file per aircraft type, and is where the next flight starts."""
    EVERY, PIECES = 6, 30           # train again after so many new pieces (of 4 s), on at most so many
    USUAL = 1.6                     # answers up to so many times stronger or weaker need no other hand
    STIFF = 0.2                     # an aircraft that does not turn back into the wind by itself is none: in smooth air a model
                                    # without it foretells the flight as well, but the bot then pulled only a third as hard
    LEAST = 0.4                     # skill on pieces it was not trained on, below which nothing is changed

    def __init__(self, title, pilot, folder="learned", log=print, background=True):
        self.pilot, self.log, self.background = pilot, log, background
        self.path = os.path.join(folder, re.sub(r"[^\w-]+", "_", title).strip("_")[:80] + ".json") if folder else None
        self.recorder, self.trained, self._busy, self._told, self.kept = Recorder(), 0, None, None, False
        self.known = {"flights": 0, "landings": []}
        try:
            with open(self.path, encoding="utf-8") as f:
                self.known.update(json.load(f))
        except (OSError, ValueError, TypeError):
            pass
        self.first = pilot.ac.pitch_gain, pilot.ac.roll_gain        # what the user asked for on top
        self.flare = clamp(self.known.get("flare", 1.0), 0.75, 1.35)
        pilot.FLARE_TIME = pilot.FLARE_TIME * self.flare
        if self.known["flights"] or "pitch" in self.known or "roll" in self.known:
            log(f"this aircraft is known from {max(1, self.known['flights'])} flight(s)")
        self._use(1.0)

    def watch(self, s, elevator, aileron, trim, power, by_hand=True):
        if not by_hand:         # the autopilot moves the aircraft without showing it on the controls: that would teach nonsense
            self.recorder.gap()
            return
        before = len(self.recorder.pieces)
        self.recorder.add(s.t, s.pitch, s.bank, s.ias, s.vs, elevator, aileron, trim, power, s.on_ground)
        pieces = self.recorder.pieces
        if len(pieces) == before or len(pieces) < self.trained + self.EVERY or self._busy and self._busy.is_alive():
            return
        self.trained = len(pieces)
        if len(pieces) > 200:       # keep the lively ones of a long flight
            self.recorder.pieces = pieces = lively(pieces, 60)
            self.trained = len(pieces)
        if self.background:
            self._busy = threading.Thread(target=self._train, args=(list(pieces),), daemon=True)
            self._busy.start()
        else:
            self._train(list(pieces))

    def _train(self, pieces):
        test = pieces[2::4]                 # never trained on: they tell whether the model is any good
        rest = [p for i, p in enumerate(pieces) if i % 4 != 2]
        for name, part in (("pitch", PITCH), ("roll", ROLL)):
            old = self.known.get(name)
            old = old if old and old[1] > self.STIFF else None
            w, _ = train(pieces=lively(rest, self.PIECES), known=old, rounds=12, **part)
            good = skill(part, w, test)
            if old and good < skill(part, old, test):       # the old numbers still do better
                continue
            if good > self.LEAST and w[1] > self.STIFF:
                self.known[name], self.known[name + "_skill"] = w, round(good, 3)
        self._use(0.5)
        self._save()            # a flight that is broken off has taught something too

    def answer(self):
        """(degrees of pitch per full elevator, degrees/s of roll per full aileron) at circuit speed, None if not known."""
        v = self.pilot.ac.usual / SPEED
        pitch, roll = self.known.get("pitch"), self.known.get("roll")
        pitch = pitch[0] / pitch[1] if pitch and pitch[0] > 0 and pitch[1] > self.STIFF and pitch[1] > 0.02 * pitch[0] else None
        roll = v * roll[0] / roll[1] if roll and roll[0] > 0 and roll[1] > 0.2 else None
        return pitch, roll

    def _use(self, share):
        """Move the controls of a lazy aircraft further and those of a nervous one less, to get the same answer."""
        ac, now = self.pilot.ac, self.answer()
        for name, first, normal, measured in zip(("pitch_gain", "roll_gain"), self.first, self.pilot.ANSWER, now):
            if measured:
                ratio = normal / measured       # near the usual there is nothing to gain, so leave it alone
                ratio = ratio / self.USUAL if ratio > self.USUAL else min(1.0, ratio * self.USUAL)
                ratio, calm = clamp(ratio, 0.35, 2.8), getattr(ac, "calm", 1.0)
                if name == "pitch_gain" and calm < 1.0:     # a light hand was only a guess at the same thing: take the
                    ratio = min(ratio, calm) / calm         # gentler of the two, not both
                old, goal = getattr(ac, name), first * ratio
                setattr(ac, name, old + share * (goal - old))
        if any(now):
            told = tuple(round(g, 1) for g in (ac.pitch_gain, ac.roll_gain))
            if told != self._told:
                self._told = told
                self.log(f"  learnt: moves the elevator x{ac.pitch_gain:.2f}, the ailerons x{ac.roll_gain:.2f}")

    def finish(self, touchdown=None):
        """After the flight: learn from the landing, and keep it all for the next time."""
        if self._busy:
            self._busy.join(5)
        if touchdown:
            vs, along, _ = touchdown
            late = along - self.pilot.aim
            if vs < -250 and along > self.pilot.aim:        # hard, though not short: begin to flare earlier
                self.flare *= clamp(-vs / 200.0, 1.0, 1.15)
            elif late > 500:                # floated: later
                self.flare *= 0.92
            self.known["flare"] = round(clamp(self.flare, 0.75, 1.35), 3)
            self.known["landings"] = (self.known["landings"] + [[round(v, 1) for v in touchdown]])[-20:]
        self.known["flights"] += 1
        self.kept = True
        self._save()

    def _save(self):
        if self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".new", "w", encoding="utf-8") as f:
                json.dump(self.known, f, indent=1)
            os.replace(self.path + ".new", self.path)
