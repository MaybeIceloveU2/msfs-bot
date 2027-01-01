"""Fly the jet pilot in a stand-in airliner, without the game.

    python test_jet.py              all cases
    python test_jet.py calm -v      one case, with the bot's own log
"""
import contextlib
import copy
import io
import math
import os
import sys
import tempfile
import types
from concurrent.futures import ProcessPoolExecutor

import atc
import fly as fly_py
from flight_model import RHO, Plane
from jet import Jet, JetPilot, SmallJet, SmallJetPilot
from learn import Learner
from pilot import FT, G, KT, Mission, clamp
from test_fly import FakeSim, at
from test_pilot import wind

# Read from the game's 737 Max 8 BBJ; the rest of the model is textbook values for that size.
GAME_737 = dict(vs0=121.0, vs1=179.0, weight=55432.0, max_weight=82418.0, flap_notches=8)
# Read from the game's Vision Jet; its steering and engine were tried on the runway, the rest is a guess for that size.
GAME_VISION = dict(vs0=67.0, vs1=86.0, weight=2087.0, max_weight=2740.0, flap_notches=2)
NO_LIFT = (0.0, 0.18, 0.24, 0.36, 0.42, 0.52, 0.64, 0.75, 0.88)     # lift added by each flap position
FLAP_DRAG = (0.0, 0.006, 0.009, 0.014, 0.018, 0.028, 0.042, 0.058, 0.085)


class JetPlane(Plane):
    """Two engines that need seconds to answer, much inertia, a tail that can strike."""
    GAME, AREA, THRUST, BACK, KICK = Jet(**GAME_737), 127.3, 250e3, 60e3, 2.2
    NO_LIFT, FLAP_DRAG = NO_LIFT, FLAP_DRAG
    DRAG = 0.022
    REF, QUICK, STEER, SLOW = 210.0, 1.0, (1.8, 10.0), 0.5      # kt; how much quicker than a 737; deg/s per m/s and at most; s

    def __init__(self, mass=55432.0, notches=8, response=1.0, **more):
        ac = type(self.GAME)(**{**(GAME_737 if notches == 8 else GAME_VISION), "weight": mass})
        super().__init__(vs0=ac.vs0, vs1=ac.vs1, mass=mass, area=self.AREA, notches=notches, response=response, **more)
        self.n1 = 20.0 + 60.0 * (more.get("airborne") is not None)
        self.stab, self.gear, self.lifted, self.tail = 0.0, 0.0 if more.get("airborne") else 1.0, 0.0, 0.0
        self.pitch = 0.0 if self.ground else 4.0
        self.nose_first = False

    def state(self):
        s = super().state()
        s.n1 = self.n1
        return s

    def step(self, c, dt):
        self.t += dt
        goal = 20.0 + 80.0 * c.throttle
        self.n1 += clamp((goal - self.n1) / 1.5, -12.0, 2.0 + 0.18 * (self.n1 - 20.0)) * dt        # slow from idle
        self.flap += clamp(c.flaps - self.flap, -0.25 * dt, 0.25 * dt)
        self.gear += clamp(float(c.gear_down) - self.gear, -0.12 * dt, 0.12 * dt)
        out = c.spoilers == "out" or (c.spoilers == "armed" and self.ground)
        self.lifted += clamp((0.25 if c.spoilers == "half" else float(out)) - self.lifted, -dt, dt)
        self.stab = clamp(self.stab + self.trim_step * c.trim, -8, 8)
        i = min(int(self.flap), self.notches - 1)
        part = lambda table: table[i] + (table[i + 1] - table[i]) * (self.flap - i)
        for name in ("ge", "gn"):
            old = getattr(self, name)
            setattr(self, name, old - old / 3.0 * dt + self.gust * math.sqrt(2 * dt / 3.0) * self.rng.gauss(0, 1))
        alpha = self.pitch - self.gamma if not self.ground else self.pitch
        q, r2 = 0.5 * RHO * self.v ** 2 * self.area, (self.v / (self.REF * KT)) ** 2
        share = math.sqrt(clamp(self.flap / self.notches, 0, 1))
        clmax = self.clmax + share * (self.clmax_full - self.clmax)
        cl = 0.20 + part(self.NO_LIFT) + 0.096 * alpha
        if cl > clmax:
            cl = max(0.4, clmax - 0.15 * (cl - clmax))
        cl *= 1.0 - 0.7 * self.lifted
        cd = self.DRAG + 0.045 * cl ** 2 + part(self.FLAP_DRAG) + 0.018 * self.gear + 0.08 * self.lifted
        if not self.ground and self.h < 25:
            cd -= 0.010 * cl ** 2
        lift, drag = q * cl, q * cd
        fan = clamp((self.n1 - 15.0) / 85.0, 0, 1) ** 1.8
        thrust = self.THRUST * fan * (1.0 - self.v / 430.0) - (self.BACK * c.reverse if self.ground else 0.0)

        # pitch: short period about 1.5 rad/s at 210 kt; the engines hang low and lift the nose
        want = 4.2 + self.stab - 0.35 * self.flap + 13.0 * self.resp * c.elevator
        qdot = r2 * 2.3 * (want - alpha) * self.QUICK ** 2 - 1.7 * self.QUICK * math.sqrt(r2) * self.q + self.KICK * (fan - 0.25)
        if self.ground:
            self.q = max(0.0, self.q + (qdot - 1.5) * dt) if self.pitch <= 0 else self.q + (qdot - 1.5) * dt
            self.pitch = max(0.0, self.pitch + self.q * dt)
            self.q = 0.0 if self.pitch == 0.0 else self.q
            self.tail = max(self.tail, self.pitch)
        else:
            self.q += qdot * dt
            self.pitch += self.q * dt
        self.p += (r2 ** 0.5 * 2.0 * self.QUICK * (30.0 * self.resp * c.aileron + 0.6 + 3.0 * self.gust * self.rng.gauss(0, 1) - self.p)) * dt
        if self.ground:
            self.p = self.bank = 0.0
        self.bank += self.p * dt

        a = math.radians(self.hdg)
        if self.ground:
            along = self.ve * math.sin(a) + self.vn * math.cos(a)
            cross = self.we * math.cos(a) - self.wn * math.sin(a)
            steer = min(self.STEER[0] * along, self.STEER[1])
            self.r += (steer * c.rudder - 0.05 * cross * min(along, 40) / 10 + 0.15 - self.r) * dt / self.SLOW
            self.hdg += self.r * dt
            force = thrust - drag - (0.015 + 0.38 * c.brake) * max(0.0, self.m * G - lift)
            along = max(0.0, along + force / self.m * dt)
            a = math.radians(self.hdg)
            self.ve, self.vn = along * math.sin(a), along * math.cos(a)
            self.v = max(0.0, along + self._headwind())
            if lift > self.m * G * 1.01:
                self.ground, self.gamma, self.h = False, 0.0, 0.05
        else:
            g, b = math.radians(self.gamma), math.radians(self.bank)
            self.v = max(20.0, self.v + ((thrust - drag) / self.m - G * math.sin(g)) * dt)
            self.gamma += math.degrees((lift * math.cos(b) - self.m * G * math.cos(g)) / (self.m * self.v)) * dt
            self.hdg += (math.degrees(lift * math.sin(b) / (self.m * self.v * math.cos(g))) + 1.5 * c.rudder) * dt
            level = self.v * math.cos(g)
            self.ve, self.vn = level * math.sin(a) + self.we + self.ge, level * math.cos(a) + self.wn + self.gn
            self.h += self.v * math.sin(g) * dt
            self.max_bank = max(self.max_bank, abs(self.bank))
            stall = self.vs1 + share * (self.vs0 - self.vs1)
            if self.h > 15:
                self.min_ratio = min(self.min_ratio, self.v / KT / stall)
            if self.h <= 0.0:
                self.h, self.ground = 0.0, True
                self.nose_first = self.nose_first or self.pitch < 0.3
                self.pitch = max(0.0, self.pitch)
                self.tail = max(self.tail, self.pitch)
        self.lat += self.vn * dt / 111132.0
        self.lon += self.ve * dt / (111320.0 * math.cos(math.radians(self.lat)))


class SmallJetPlane(JetPlane):
    """One engine on top of the body, which pushes the nose down; quick to answer, no reverse, no spoilers."""
    GAME, AREA, THRUST, BACK, KICK = SmallJet(**GAME_VISION), 18.18, 8200.0, 0.0, -4.0
    NO_LIFT, FLAP_DRAG = (0.0, 0.35, 0.70), (0.0, 0.020, 0.060)
    REF, QUICK, STEER, SLOW = 120.0, 2.0, (6.8, 40.0), 0.2

    def __init__(self, mass=2087.0, **more):
        super().__init__(mass=mass, notches=2, **more)

    def step(self, c, dt):
        assert not c.reverse or self.ground
        c = copy.copy(c)
        c.reverse, c.spoilers = 0.0, "in"
        if self.guard:          # as the real one did at Gimpo: too slow above some 250 ft, and it takes the engine until it is fast again
            self.pushing = self.h / FT > 250 and self.v / KT < (106.0 if self.pushing else self.guard)
            self.lever += clamp((0.89 if self.pushing else c.throttle) - self.lever, -0.5 * dt, 0.12 * dt if self.pushing else dt)
            c.throttle, self.pushes = self.lever, self.pushes + (self.pushing and not self.pushed)
            self.pushed = self.pushing
        super().step(c, dt)

    guard, pushing, pushed, pushes, lever = 0.0, False, False, 0, 0.0

    def state(self):
        s = super().state()
        s.lever = self.lever if self.guard else None
        return s


def small(name):
    """A circuit with a small jet."""
    extra, notes = {**CASES, "very quick": (dict(response=3.0), {}), "elsewhere": ({}, dict(destination=True)), "much drag": ({}, dict(drag=True)),
                    "takes the engine": ({}, dict(guard=True))}[name]
    plane, log = SmallJetPlane(**{k: v for k, v in extra.items() if k != "mass"}), []
    if notes.get("drag"):       # as slow to answer, and as much held back by full flaps, as the real one at Beihai
        plane.FLAP_DRAG, plane.QUICK = (0.0, 0.020, 0.100), 1.0
    if notes.get("guard"):
        plane.guard = SmallJet(**GAME_VISION).approach - 2.0
    mission = Mission(pattern_height=1500.0, aim=200.0, runway=atc.Runway(13.9, 100.6, 70.0, 304.0, 3000.0, 200.0))
    if notes.get("destination"):
        mission.destination = atc.Runway(14.1, 100.75, 40.0, 304.0, 3000.0, 200.0)
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), mission, log=log.append)
    controls, step, slow, limit, late = pilot.update(plane.state()), 0, 9.0, -99.0, 0.0
    while plane.t < 1800 and not pilot.result and not (plane.ground and pilot.phase in ("CLIMB", "CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 120)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            controls = pilot.update(plane.state())
        if plane.h > 15:
            slow = min(slow, plane.v / KT / pilot.ac.stall(plane.flap))
            if pilot.phase == "FINAL" or pilot.phase == "CIRCUIT" and len(pilot._legs) == 1:
                late = max(late, pilot.ac.approach - plane.v / KT)
            limit = max(limit, plane.v / KT - (250, 190, 150)[math.ceil(plane.flap - 0.05)])
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = (pilot.result == "landed and stopped" and vs > -300 and 50 < x < 800 and abs(y) < 6 and not pilot.go_arounds and not plane.nose_first
          and plane.tail < 11 and slow > 1.08 and limit < 0 and plane.max_bank < 32)
    if notes.get("drag"):       # only the speed on the way down counts here
        ok = pilot.result == "landed and stopped" and late < 4.5
    if notes.get("guard"):
        ok = pilot.result == "landed and stopped" and not pilot.go_arounds and 1 <= plane.pushes <= 2 and vs > -300
        log.append(f"took the engine {plane.pushes} times")
    return (f"small jet, {name}", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, {y:+.1f} m off, {pilot.go_arounds} go-arounds, tail {plane.tail:.1f}, "
            f"bank {plane.max_bank:.0f}, slowest {slow:.2f} x stall, {late:.0f} kt too slow at most, flaps {-limit:.0f} kt below their limit, {plane.t / 60:.0f} min", log)


SMALL_CASES = "calm", "crosswind left 15", "gusty", "sluggish controls", "very quick", "slow frame rate", "elsewhere", "much drag", "takes the engine"


# The runway heading is 070, 3000 m long, in every case.
CASES = {
    "calm": ({}, {}),
    "headwind 20": (dict(wind=wind(70, 20)), {}),
    "tailwind 8": (dict(wind=wind(250, 8)), {}),
    "crosswind left 15": (dict(wind=wind(340, 15)), {}),
    "crosswind right 15": (dict(wind=wind(160, 15)), {}),
    "gusty": (dict(wind=wind(40, 15), gust=0.8), {}),
    "right pattern": ({}, dict(right_pattern=True)),
    "light": (dict(mass=48000.0), {}),
    "heavy": (dict(mass=66000.0), {}),
    "sluggish controls": (dict(response=0.7), {}),
    "sensitive controls": (dict(response=1.5), {}),
    "fast trim": (dict(trim_step=0.3), {}),
    "waypoint": ({}, dict(waypoints=[(14.05, 100.95)], cruise_alt=6000.0)),
    "slow frame rate": (dict(wind=wind(110, 8)), {}),
}


def fly(name, verbose=False):
    extra, mission = CASES[name]
    plane = JetPlane(**extra)
    log, worst = [], {"fast": 0.0, "slow": 9.0, "flaps": -999.0}
    pilot = JetPilot(Jet(**{**GAME_737, "weight": plane.m}), Mission(**{"pattern_height": 3000.0, "aim": 400.0, **mission}),
                     log=print if verbose else log.append)
    every, step, shown = 6 if name == "slow frame rate" else 2, 0, 0
    controls = pilot.update(plane.state())
    while plane.t < 2400 and not pilot.result:
        plane.step(controls, 1 / 120)
        controls.trim = 0
        step += 1
        if step % every == 0:
            controls = pilot.update(plane.state())
        if plane.ground and pilot.phase in ("CLIMB", "CIRCUIT", "FINAL"):
            return name, False, f"hit the ground in {pilot.phase}", log
        if not plane.ground:
            kt = plane.v / KT
            worst["fast"] = max(worst["fast"], kt)
            worst["slow"] = min(worst["slow"], kt / pilot.ac.stall(plane.flap)) if plane.h > 15 else worst["slow"]
            limit = (999, 250, 250, 230, 210, 200, 190, 175, 162)[math.ceil(plane.flap - 0.05)]
            worst["flaps"] = max(worst["flaps"], kt - limit)
        if verbose and plane.t - shown > 10:
            shown, s = plane.t, plane.state()
            print(f"   {s.t:5.0f} alt {s.alt - 300:6.0f}  {s.ias:4.0f} kt  vs {s.vs:+6.0f}  pitch {s.pitch:+5.1f}  bank {s.bank:+4.0f}  "
                  f"N1 {plane.n1:3.0f}  flaps {plane.flap:.0f}  gear {plane.gear:.0f}  el {controls.elevator:+.2f} stab {plane.stab:+.1f}")
    if pilot.result != "landed and stopped":
        return name, False, f"ended in {pilot.phase}: {pilot.result}", log
    vs, x, y = pilot.touchdown
    stop_x, stop_y = pilot._to_xy(plane.lat, plane.lon)
    ok = (vs > -350 and abs(y) < 8 and abs(stop_y) < 8 and 200 < x < 950 and stop_x < 2700 and not plane.nose_first
          and plane.tail < 10.0 and plane.max_bank < 32 and worst["slow"] > 1.08 and worst["fast"] < 250 and worst["flaps"] < 0
          and pilot.go_arounds == 0)
    return name, ok, (f"touchdown {vs:4.0f} ft/min, {x:3.0f} m along, {y:+.1f} m off, stopped at {stop_x:.0f} m, "
                      f"tail {plane.tail:.1f} deg, bank {plane.max_bank:.0f}, slowest {worst['slow']:.2f} x stall, "
                      f"fastest {worst['fast']:.0f} kt, flaps {-worst['flaps']:.0f} kt below their limit, "
                      f"nose first {plane.nose_first}, {pilot.go_arounds} go-arounds, {plane.t / 60:.0f} min"), log


class JetSim(FakeSim):
    """The pretend simulator with the 737 in it: thrust levers with reverse, spoilers, gear, eight flap positions."""

    def __init__(self, **more):
        super().__init__(**more)
        lat, lon = at(22, 2.4)
        self.plane = JetPlane(lat=lat, lon=lon, hdg=70.4)
        self.lever, self.handle, self.reversed = 0.0, "in", 0.0
        self.robot = JetPilot(Jet(**GAME_737), log=lambda text: None)
        self.ice = {"ANTI_ICE_ENG_1": 1.0, "ANTI_ICE_ENG_2": 1.0, "ANTI_ICE_WING": 1.0}     # 1 is off
        self.windows = {2: 10000.0, 3: 10000.0}     # the panel goes by these, not by what the events set

    def fly_itself(self, dt):
        events_say, self.panel["ap_alt"] = self.panel["ap_alt"], self.windows[3]
        super().fly_itself(dt)
        self.panel["ap_alt"] = events_say

    def read(self, which):
        if "window3" in self.wanted[which]:
            return 0.0, {f"window{n}": alt for n, alt in self.windows.items()}
        t, v = super().read(which)
        if "n1" in v:
            v.update(n1=self.plane.n1, gear=float(self.c.gear_down), temp=11.0 - 0.002 * self.plane.state().alt)
        return t, v

    def set(self, var, units, value):
        if var.startswith("AUTOPILOT ALTITUDE LOCK VAR:"):
            self.windows[int(var[-1])] = value
            return
        if var.startswith("GENERAL ENG THROTTLE") and not self.plane.ground:
            raise AssertionError("the 737 writes its own lever over this variable: half of the thrust was missing in the air")
        if not var.startswith("GENERAL ENG THROTTLE"):
            return super().set(var, units, value)
        assert value >= 0 or self.plane.ground, "reverse thrust in the air"
        self.lever, self.c.throttle, self.c.reverse = value, max(0.0, value / 100), max(0.0, -value / 20)
        self.reversed = max(self.reversed, self.c.reverse)

    def switches(self):
        return set(super().switches()) | {"ENGINE_THROTTLE_REVERSER_1", "ENGINE_THROTTLE_REVERSER_2", "FWD_PDSTL_AUTOBRAKE", *self.ice}

    def set_switch(self, name, value):
        if name.startswith("ENGINE_THROTTLE_REVERSER"):
            assert not value or self.plane.ground, "reversers open in the air"
            self.c.reverse = value
            self.reversed = max(self.reversed, value)
        elif name == "FWD_PDSTL_AUTOBRAKE":
            self.autobrake = value
        elif name in self.ice:
            self.warmed = getattr(self, "warmed", 0) + (value == 0.0)
            self.ice[name] = value
        else:
            super().set_switch(name, value)

    def event(self, name, value=0):
        if name.startswith("THROTTLE") and name.endswith("_AXIS_SET_EX1"):
            self.c.throttle = self.lever = (value + 16383) / 32766
        elif name.startswith("FLAPS"):
            self.events.append(name)
            self.c.flaps = max(0, min(8, self.c.flaps + (1 if name == "FLAPS_INCR" else -1)))
        elif name in ("GEAR_UP", "GEAR_DOWN"):
            assert name == "GEAR_DOWN" or not self.plane.ground, "gear up on the ground"
            self.c.gear_down = name == "GEAR_DOWN"
        elif name == "SPOILERS_SET":
            assert not self.plane.ground and value == 8191
            self.c.spoilers = "half"
        elif name in ("SPOILERS_ON", "SPOILERS_OFF") or (name, value) == ("SPOILERS_ARM_SET", 1):
            assert name != "SPOILERS_ON" or self.plane.ground, "spoilers out in the air"
            self.c.spoilers = {"SPOILERS_ON": "out", "SPOILERS_OFF": "in"}.get(name, "armed")
        else:
            super().event(name, value)


def in_the_cockpit(autopilot):
    """The whole of fly.py with the 737, against the pretend simulator."""
    sim, log = JetSim(), io.StringIO()
    fly_py.time = types.SimpleNamespace(monotonic=lambda: sim.clock, sleep=sim.tick, strftime=lambda f: "flight-test.csv")
    info = dict(title="737", engines=2, engine_type=fly_py.JET, retractable=1, vs1=179, span=35.7, running=1.0, on_runway=1.0)
    cockpit = fly_py.Cockpit(sim, info, locked=True, autopilot=autopilot)
    pilot = JetPilot(Jet(**GAME_737), Mission(pattern_height=3000.0, aim=400.0), log=print)
    os.chdir(tempfile.mkdtemp())
    with contextlib.redirect_stdout(log):
        try:
            learner = Learner("737", pilot, folder=None, background=False)
            fly_py.fly(sim, cockpit, pilot, atc.Radio(sim, sim, sim.open_radio, print), learner=learner)
            assert learner.known["flights"] == 1 and "pitch" in learner.known, "nothing learnt"
        except (fly_py.Handover, AssertionError) as e:
            print("stopped:", repr(e))
    text, down = log.getvalue(), getattr(pilot, "touchdown", (-9999, 0, 0))
    ok = ("landed and stopped" in text and down[0] > -350 and abs(down[2]) < 8 and sim.reversed > 0.9 and sim.plane.tail < 10
          and not sim.plane.nose_first and sim.c.spoilers == "in" and getattr(sim, "autobrake", 0) == 5.0
          and getattr(sim, "warmed", 0) == 3 and set(sim.ice.values()) == {1.0} and (sim.ap_time > 120) == autopilot)
    return (f"in the cockpit, {'autopilot' if autopilot else 'by hand'}", ok,
            f"touchdown {down[0]:.0f} ft/min, {down[1]:.0f} m along, {down[2]:+.1f} m off, autopilot {sim.ap_time:.0f} s", text.splitlines())


class VisionSim(JetSim):
    """The Vision Jet in the pretend simulator. As in the game it hears no event for flaps, gear and parking brake, only its
    own levers, and its thrust lever springs back unless it is moved by the axis."""
    def __init__(self):
        super().__init__()
        self.plane = SmallJetPlane(lat=self.plane.lat, lon=self.plane.lon, hdg=70.4)
        self.robot = SmallJetPilot(SmallJet(**GAME_VISION), log=lambda text: None)
        self.c.flaps, self.c.gear_down = 1, True
        self.levers = {fly_py.PARKING_LEVER: 1.0, fly_py.FLAP_LEVER: 1.0, fly_py.GEAR_LEVER: 1.0}
        self.moved = {name: set() for name in self.levers}

    def switches(self):
        return set(FakeSim.switches(self)) | set(self.levers)

    def set_switch(self, name, value):
        if name not in self.levers:
            return
        assert name != fly_py.GEAR_LEVER or value or not self.plane.ground, "gear up on the ground"
        self.levers[name] = value
        self.moved[name].add(value)
        self.c.flaps, self.c.gear_down = int(self.levers[fly_py.FLAP_LEVER]), self.levers[fly_py.GEAR_LEVER] > 0.5
        self.parking = self.levers[fly_py.PARKING_LEVER]

    def set(self, var, units, value):
        assert not var.startswith("GENERAL ENG THROTTLE"), "its lever springs back"
        super().set(var, units, value)

    def event(self, name, value=0):
        if not name.startswith(("FLAPS", "GEAR", "PARKING", "SPOILERS")):
            super().event(name, value)


class LazySim(VisionSim):
    """Its autopilot banks slowly and too far, as the real one did in the wind at Shenyang."""
    weaves, side, slew = 0, 0, 0.0

    def __init__(self):
        super().__init__()
        self.plane.we, self.plane.wn = wind(200.0, 25.0)
        bank = self.robot._hold_bank

        def slowly(s, dt, target):
            self.slew += clamp(clamp(2.0 * target, -28.0, 28.0) - self.slew, -4.0 * dt, 4.0 * dt)
            bank(s, dt, self.slew)
        self.robot._hold_bank = slowly

    def fly_itself(self, dt):
        super().fly_itself(dt)
        b = self.plane.state().bank
        now = (b > 12) - (b < -12) if self.panel["ap_master"] else 0
        if now and now != self.side:
            self.weaves, self.side = self.weaves + 1, now


def in_the_small_cockpit(near, windy=False):
    """The whole of fly.py with the Vision Jet."""
    sim, log = LazySim() if windy else VisionSim(), io.StringIO()
    fly_py.time = types.SimpleNamespace(monotonic=lambda: sim.clock, sleep=sim.tick, strftime=lambda f: "flight-test.csv")
    info = dict(title="Vision Jet", engines=1, engine_type=fly_py.JET, retractable=1, vs1=86, span=11.7, running=1.0, on_runway=1.0, max_weight=2740.0)
    cockpit = fly_py.Cockpit(sim, info, locked=True)
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=1500.0, aim=200.0, near=near), log=print)
    os.chdir(tempfile.mkdtemp())
    with contextlib.redirect_stdout(log):
        try:
            fly_py.fly(sim, cockpit, pilot, atc.Radio(sim, sim, sim.open_radio, print))
        except (fly_py.Handover, AssertionError) as e:
            print("stopped:", repr(e))
    text, down = log.getvalue(), getattr(pilot, "touchdown", (-9999, 0, 0))
    ok = ("landed and stopped" in text and down[0] > -300 and abs(down[2]) < 6 and not sim.plane.nose_first and pilot.go_arounds == 0
          and sim.ap_time > 60 and sim.moved[fly_py.FLAP_LEVER] >= {0.0, 1.0, 2.0} and sim.moved[fly_py.GEAR_LEVER] == {0.0, 1.0}
          and sim.levers[fly_py.GEAR_LEVER] == 1.0 and sim.plane.flap > 1.9)
    if windy:
        ok = "landed and stopped" in text and pilot.go_arounds == 0 and sim.weaves <= 7        # 13 before
    return (f"in the small cockpit{', near' if near else ', windy' if windy else ''}", ok, f"touchdown {down[0]:.0f} ft/min, {down[1]:.0f} m along, {down[2]:+.1f} m off, "
            f"autopilot {sim.ap_time:.0f} s, {f"{sim.weaves} weaves, " if windy else ""}{sim.plane.t / 60:.0f} min, levers {[sorted(v) for v in sim.moved.values()]}", text.splitlines())


class HillPlane(JetPlane):
    """Sedona: a short runway that climbs 94 ft on top of a table mountain. Weak brakes, no reverse."""
    LAT, LON, COURSE, LENGTH = 34.84369, -111.79456, 45.746, 1558.5

    def ground_here(self):
        n, e, a = (self.lat - self.LAT) * 111132, (self.lon - self.LON) * 111320 * math.cos(math.radians(self.LAT)), math.radians(self.COURSE)
        x, y = n * math.cos(a) + e * math.sin(a), e * math.cos(a) - n * math.sin(a)
        if -60 < x < 1650 and abs(y) < 180:
            return 4736.0 + 94.0 * clamp(x / self.LENGTH, 0, 1)
        return 4250.0 if math.hypot(x, y) < 9000 else 3600.0

    def step(self, c, dt):
        weak, before = copy.copy(c), self.ground_here()
        weak.brake, weak.reverse = 0.5 * c.brake ** 2, 0.0
        super().step(weak, dt)
        if not self.ground:
            self.h -= (self.ground_here() - before) * FT

    def state(self):
        s = super().state()
        s.alt += self.ground_here() - self.field
        return s


def on_the_hill(survey, behind=False):
    """The heights the game gives are wrong by 100 ft: only measuring them first finds the runway and not the cliff."""
    plane = HillPlane(**(dict(lat=34.875, lon=-111.735, hdg=190.0) if behind else dict(lat=34.75, lon=-112.20, hdg=70.0)),
                      mass=52000.0, airborne=(8400.0, 230.0))
    log = []
    there = atc.Runway(plane.LAT, plane.LON, plane.COURSE, 4814.0 if survey else 4646.0, plane.LENGTH, 330.0)
    pilot = JetPilot(Jet(**{**GAME_737, "weight": plane.m}), Mission(pattern_height=4500.0, cruise_alt=12000.0, right_pattern=True,
                     firm_circuit=True, any_length=True, destination=there, land=True, survey=survey), log=log.append)
    pilot.take_over(0.5)
    controls, step = pilot.update(plane.state()), 0
    hung, sent_down, lowest = controls.gear_down, False, 99999.0
    while plane.t < 2400 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            controls = pilot.update(plane.state())
            if pilot._descended and not sent_down:      # ATC sends us below the mountain tops around
                sent_down = True
                pilot.assign_altitude(6146.0)
            if pilot.phase == "CIRCUIT":
                lowest = min(lowest, plane.state().alt)
    assert not hung, "started in the air with the gear out"
    assert sent_down and lowest > 8900, f"down to {lowest:.0f} ft between mountains of 7800 ft"
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    stop = pilot._to_xy(plane.lat, plane.lon)[0]
    good = pilot.result == "landed and stopped" and 150 < x < 450 and vs > -260 and abs(y) < 5 and stop < 1350 and plane.tail < 10 and not plane.nose_first
    return (f"on the hill, {'measured' if survey else 'believed'}{', from behind' if behind else ''}", good if survey else x < 100,
            f"touchdown {vs:.0f} ft/min, {x:.0f} m along, stopped at {stop:.0f} of 1558 m, tail {plane.tail:.1f} deg"
            + ("" if survey else " (this one must fail: it shows the danger)"), log)


def from_high(height=37000.0):
    """Los Angeles on 2026-12-29: ATC's way led past the airport and sharply back, too high for idle engines alone."""
    there = atc.Runway(33.93555, -118.42209, 82.961, 300.0, 3939.0, 200.0)
    points = [(33.9027, -118.1876), (33.9151, -118.0621), (33.9132, -118.6386)]
    plane = JetPlane(lat=34.0296, lon=-118.6637, hdg=105.0, mass=55000.0, airborne=(height, 250.0))
    log = []
    pilot = JetPilot(Jet(**{**GAME_737, "weight": plane.m}), Mission(pattern_height=3000.0, cruise_alt=height, destination=there,
                     land=True, ifr=True, waypoints=points), log=log.append)
    pilot.take_over(0.5)
    controls, step, half, near, base = pilot.update(plane.state()), 0, 0.0, [9e9] * 3, None
    where = [pilot._to_xy(*p) for p in points]
    while plane.t < 2400 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            controls = pilot.update(plane.state())
            here = pilot._to_xy(plane.lat, plane.lon)
            near = [min(n, math.dist(here, w)) for n, w in zip(near, where)]
            half += (controls.spoilers == "half") / 30
            assert controls.spoilers != "half" or not (controls.flaps or controls.gear_down), "speedbrake with flaps or gear"
            if base is None and pilot.phase == "CIRCUIT" and len(pilot._legs) == 1:
                base = plane.state().alt
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = (pilot.result == "landed and stopped" and vs > -350 and 200 < x < 950 and abs(y) < 8 and not pilot.go_arounds
          and near[1] < 1500 and base and base < 3400)
    return ("from high, sharply back", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, speedbrake {half:.0f} s, "
            f"{base or 0:.0f} ft before the last turn, passed the points at {', '.join(f'{n:.0f}' for n in near)} m", log)


def small_from_high():
    """Haikou on 2026-12-31: Career's "skip to the descent" put us at 14,400 ft, 59 km before the last turn, pointing sideways."""
    there = atc.Runway(33.93555, -118.42209, 82.961, 300.0, 3600.0, 60.0)
    points = [(33.855, -119.13), (33.872, -118.97), (33.893, -118.79), (33.910, -118.64)]
    plane, log = SmallJetPlane(lat=33.835, lon=-119.22, hdg=0.0, airborne=(14400.0, 170.0)), []
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=1500.0, cruise_alt=14400.0, destination=there, land=True, ifr=True,
                          waypoints=points), log=log.append)
    plane.DRAG = 0.0145     # what the game showed there: at idle 800 ft/min at 124 kt, 1750 at 150 kt with the gear down
    pilot.take_over(0.5)
    controls, step, final, fastest = pilot.update(plane.state()), 0, None, 0.0
    while plane.t < 3000 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            s = plane.state()
            controls = pilot.update(s)
            if pilot.phase == "FINAL":
                final = final or s.alt
                if s.agl < 1000.0:
                    fastest = max(fastest, s.ias)
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = pilot.result == "landed and stopped" and vs > -350 and 50 < x < 950 and abs(y) < 8 and not pilot.go_arounds and fastest < 115
    return ("small jet, from high", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, {pilot.go_arounds} go-arounds, final begun at {final or 0:.0f} ft, "
            f"at most {fastest:.0f} kt below 1000 ft, after {plane.t:.0f} s", log)


def small_long_way():
    """Tianjin on 2027-01-01: 77 km at 108 kt before the last turn took 23 minutes. Fast while there is room, slow for the final."""
    there = atc.Runway(33.93555, -118.42209, 82.961, 300.0, 3600.0, 60.0)
    points = [(33.72, -119.30), (33.80, -119.05), (33.893, -118.79), (33.910, -118.64)]
    plane, log = SmallJetPlane(lat=33.70, lon=-119.55, hdg=80.0, airborne=(5200.0, 124.0)), []
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=1500.0, cruise_alt=5200.0, destination=there, land=True, ifr=True,
                          waypoints=points), log=log.append)
    pilot.take_over(0.5)
    controls, step, final, fastest = pilot.update(plane.state()), 0, None, 0.0
    while plane.t < 3000 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            s = plane.state()
            controls = pilot.update(s)
            fastest = max(fastest, s.ias)
            if pilot.phase == "FINAL":
                final = final or s.ias
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = pilot.result == "landed and stopped" and vs > -350 and 50 < x < 950 and abs(y) < 8 and not pilot.go_arounds and 143 < fastest < 165 and final < 125
    return ("small jet, a long way", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, {pilot.go_arounds} go-arounds, at most {fastest:.0f} kt, "
            f"final begun at {final or 0:.0f} kt, after {plane.t:.0f} s", log)


def small_side_wind():
    """ZJIH on 2027-01-01: 31 kt from behind and the left, on a runway 31 m wide. It went 15 m beside the middle."""
    worst = {}
    for side in (240, 120):
        plane, log = SmallJetPlane(wind=wind((70 + side) % 360, 31)), []
        pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=1500.0), log=log.append)
        first = plane.state()
        controls, h, step, worst[side] = pilot.update(first), math.radians(first.hdg), 0, 0.0
        while plane.t < 60 and (plane.t < 5 or plane.ground):
            plane.step(controls, 1 / 60)
            controls.trim, step = 0, step + 1
            if step % 2 == 0:
                s = plane.state()
                controls = pilot.update(s)
                north, east = (s.lat - first.lat) * 111132, (s.lon - first.lon) * 111320 * math.cos(math.radians(s.lat))
                worst[side] = max(worst[side], abs(east * math.cos(h) - north * math.sin(h)))
        worst[side] += 99.0 * plane.ground
    return "small jet, take-off in a strong side wind", max(worst.values()) < 4.0, f"at most {worst[240]:.1f} and {worst[120]:.1f} m beside the middle", log


def small_fast_final():
    """Tajima on 2027-01-01: the skip put us 20 km before the runway, high, fast and nearly in line with it."""
    there = atc.Runway(33.93555, -118.42209, 82.961, 300.0, 3600.0, 60.0)
    a = math.radians(82.961)
    lat, lon = there.lat + (-19000.0 * math.cos(a) + 400.0 * math.sin(a)) / 111132, there.lon + (-19000.0 * math.sin(a) - 400.0 * math.cos(a)) / 92200
    plane, log = SmallJetPlane(lat=lat, lon=lon, hdg=83.0, airborne=(4740.0, 175.0)), []
    plane.DRAG = 0.0145
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=2000.0, cruise_alt=4700.0, destination=there, land=True), log=log.append)
    pilot.take_over(0.5)
    controls, step, fast, limit = pilot.update(plane.state()), 0, None, 0.0
    while plane.t < 3000 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        before = controls.flaps
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            s = plane.state()
            controls = pilot.update(s)
            limit = max(limit, s.ias if controls.flaps > before else 0.0)
            if fast is None and pilot.phase == "FINAL" and s.agl < 700.0:
                fast = s.ias
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = (pilot.result == "landed and stopped" and vs > -350 and 50 < x < 950 and abs(y) < 8 and not pilot.go_arounds and fast and fast < 100
          and limit < 155)
    return ("small jet, fast onto the final", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, {pilot.go_arounds} go-arounds, {fast or 0:.0f} kt at 700 ft, "
            f"flaps never moved out above {limit:.0f} kt, after {plane.t:.0f} s", log)


class MountainPlane(SmallJetPlane):
    """Changnyeong on 2026-12-31: foothills of 1100 ft east of the field, a mountain of 2480 ft as steep as a roof behind them."""
    LAT, LON, COURSE = 35.42926, 128.6, 11.0

    def ground_here(self):
        n, e, a = (self.lat - self.LAT) * 111132, (self.lon - self.LON) * 111320 * math.cos(math.radians(self.LAT)), math.radians(self.COURSE)
        x, y = n * math.cos(a) + e * math.sin(a), e * math.cos(a) - n * math.sin(a)
        if y < 3000.0:
            return 28.0
        foot = 28.0 + 1100.0 * clamp((y - 3000.0) / 3000.0, 0.0, 1.0) * clamp((x + 4000.0) / 3000.0, 0.0, 1.0)
        return max(foot, 2480.0 - 0.67 / FT * max(0.0, math.hypot(x - 7600.0, (y - 5300.0) / 3.0) - 200.0))

    def step(self, c, dt):
        before = self.ground_here()
        super().step(c, dt)
        if not self.ground:
            self.h -= (self.ground_here() - before) * FT

    def state(self):
        s = super().state()
        s.alt += self.ground_here() - self.field
        return s


def in_the_hills():
    """The skip put us 2 km from the field at 1540 ft; the circuit led to the north, over the mountain."""
    runway = atc.Runway(MountainPlane.LAT, MountainPlane.LON, 191.0, 28.0, 2383.0, 45.0)
    a = math.radians(11.0)
    at = lambda x, y: (runway.lat + (x * math.cos(a) - y * math.sin(a)) / 111132,
                       runway.lon + (x * math.sin(a) + y * math.cos(a)) / 111320 / math.cos(math.radians(runway.lat)))
    lat, lon = at(-3500.0, 1000.0)
    plane, log = MountainPlane(lat=lat, lon=lon, hdg=84.0, airborne=(1540.0, 125.0)), []
    plane.field = 28.0
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=1500.0, cruise_alt=1530.0, destination=runway, land=True), log=log.append)
    pilot.take_over(0.5)
    controls, step, lowest = pilot.update(plane.state()), 0, 9999.0
    while plane.t < 3000 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            s = plane.state()
            controls = pilot.update(s)
            if pilot.phase == "CIRCUIT":
                lowest = min(lowest, s.agl)
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = pilot.result == "landed and stopped" and vs > -350 and abs(y) < 8 and lowest > 300.0
    return ("small jet, mountain on the circuit", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, {pilot.go_arounds} go-arounds, "
            f"never lower than {lowest:.0f} ft above the ground before the final, after {plane.t:.0f} s", log)


class BayPlane(MountainPlane):
    """Matsuyama on 2026-12-31: a hill 20 km north of the field, and mountains from 17 km before the runway on."""
    LAT, LON, COURSE = 33.8272, 132.6997, 311.0

    def ground_here(self):
        n, e, a = (self.lat - self.LAT) * 111132, (self.lon - self.LON) * 111320 * math.cos(math.radians(self.LAT)), math.radians(self.COURSE)
        x, y = n * math.cos(a) + e * math.sin(a), e * math.cos(a) - n * math.sin(a)
        hill = 712.0 * clamp(1.0 - abs(y - 21000.0) / 9000.0, 0.0, 1.0)
        far = [(0.0, 20.0), (11000.0, 180.0), (15000.0, 310.0), (17000.0, 700.0), (18500.0, 1150.0), (20000.0, 2000.0), (22500.0, 3790.0), (26000.0, 2100.0)]
        back = next((g + (k - g) * (-x - d) / (c - d) for (d, g), (c, k) in zip(far, far[1:]) if d <= -x < c), 20.0 if x > 0 else 2100.0)
        return max(20.0, hill, back)


def hills_behind(height=1500.0):
    """Each hill made the circuit higher, so longer, so that it reached the next higher hill: four times round, 55 minutes."""
    runway = atc.Runway(BayPlane.LAT, BayPlane.LON, 311.0, 20.0, 2500.0, 45.0)
    a = math.radians(311.0)
    x, y = 2400.0, 22900.0
    plane, log = BayPlane(lat=runway.lat + (x * math.cos(a) - y * math.sin(a)) / 111132,
                          lon=runway.lon + (x * math.sin(a) + y * math.cos(a)) / 111320 / math.cos(math.radians(runway.lat)),
                          hdg=178.0, airborne=(6007.0, 177.0)), []
    plane.field = 20.0
    pilot = SmallJetPilot(SmallJet(**GAME_VISION), Mission(pattern_height=height, cruise_alt=6000.0, destination=runway, land=True), log=log.append)
    pilot.take_over(0.5)
    controls, step, lowest = pilot.update(plane.state()), 0, 9999.0
    while plane.t < 5000 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            s = plane.state()
            controls = pilot.update(s)
            if pilot.phase == "CIRCUIT":
                lowest = min(lowest, s.agl)
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = pilot.result == "landed and stopped" and vs > -350 and abs(y) < 8 and lowest > 900.0 and plane.t < 1500
    return (f"small jet, hills behind the field, circuit at {height:.0f} ft", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, {pilot.go_arounds} go-arounds, "
            f"never lower than {lowest:.0f} ft above the ground before the final, after {plane.t:.0f} s", log)


def by_the_route():
    """San Francisco to Los Angeles as the game planned it, from just before the descent: the altitudes of the arrival."""
    way = [(35.28886, -119.82424, 0, 0), (34.91510, -119.47618, 26000, 29000), (34.74990, -119.32840, 23000, 27000), (34.65174, -119.24260, 20000, 24000),
           (34.56405, -119.16698, 19000, 23000), (34.44266, -119.05955, 16000, 20000), (34.34296, -118.97319, 14000, 17000),
           (34.25571, -118.89405, 12000, 16000), (34.16508, -118.81082, 12000, 13000), (34.02965, -118.66367, 9000, 0), (34.01932, -118.55408, 8000, 9000),
           (34.01018, -118.45711, 7000, 8000), (33.93395, -118.31100, 7000, 7000), (33.90273, -118.18757, 6000, 6000), (33.91513, -118.06211, 5000, 5000),
           (33.91315, -118.63858, 2600, 0)]
    there = atc.Runway(33.93555, -118.42209, 82.961, 300.0, 3939.0, 200.0)      # the ground of the simulated game is at 300 ft
    plane, log = JetPlane(lat=35.45, lon=-119.97, hdg=143.0, mass=55000.0, airborne=(29000.0, 280.0)), []
    pilot = JetPilot(Jet(**{**GAME_737, "weight": plane.m}), Mission(pattern_height=3000.0, cruise_alt=29000.0, destination=there, land=True,
                     ifr=True, waypoints=[w[:2] for w in way], limits=[w[2:] for w in way]), log=log.append)
    pilot.take_over(0.5)
    controls, step, half, where = pilot.update(plane.state()), 0, 0.0, [pilot._to_xy(*w[:2]) for w in way]
    near = [(9e9, 0.0)] * len(way)
    while plane.t < 4000 and not pilot.result and not (plane.ground and pilot.phase in ("CIRCUIT", "FINAL")):
        plane.step(controls, 1 / 60)
        controls.trim, step = 0, step + 1
        if step % 2 == 0:
            controls = pilot.update(plane.state())
            half += (controls.spoilers == "half") / 30
            here, left = pilot._to_xy(plane.lat, plane.lon), len(pilot._via)
            for i in range(max(0, len(way) - left - 1), min(len(way), len(way) - left + 1)):     # the point just passed and the next
                near[i] = min(near[i], (math.dist(here, where[i]), plane.state().alt))
    off = [max(low - alt, alt - high if high else 0.0, 0.0) for (_, _, low, high), (_, alt) in zip(way, near)]
    vs, x, y = getattr(pilot, "touchdown", (-9999.0, -9999.0, 0.0))
    ok = pilot.result == "landed and stopped" and vs > -350 and 200 < x < 950 and abs(y) < 8 and not pilot.go_arounds and max(off) < 350
    return ("the route's altitudes", ok, f"touchdown {vs:.0f} ft/min, {x:.0f} m along, speedbrake {half:.0f} s, outside the limits by "
            f"{', '.join(f'{o:.0f}' for o in off)} ft, at {', '.join(f'{n[1] / 1000:.1f}' for n in near)}", log)


def waiting():
    """While ATC keeps us waiting on the taxiway the levers creep up: brake on and thrust off, again and again."""
    sim = JetSim()
    fly_py.time = types.SimpleNamespace(monotonic=lambda: sim.clock, sleep=sim.tick, strftime=lambda f: "flight-test.csv")
    info = dict(title="737", engines=2, engine_type=fly_py.JET, retractable=1, vs1=179, span=35.7, running=1.0, on_runway=1.0)
    cockpit = fly_py.Cockpit(sim, info, locked=True, autopilot=False)
    cockpit.sample(10)
    held = []
    for _ in range(3):
        sim.parking, sim.lever, sim.c.throttle = 0.0, 0.37, 0.37
        sim.clock += 1.5
        cockpit.hold_still()
        held.append(sim.parking == 1.0 and abs(sim.c.throttle) < 0.01)
    return "waiting for ATC", all(held), f"brake on and thrust off each time: {held}", []


def main():
    names = [a for a in sys.argv[1:] if a != "-v"]
    if "-v" in sys.argv:
        results = [fly(n, True) for n in names or CASES]
    else:
        with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
            whole = [] if names else [pool.submit(in_the_cockpit, a) for a in (False, True)]
            whole += [] if names else [pool.submit(on_the_hill, *a) for a in ((True,), (False,), (True, True))]
            whole += [] if names else [pool.submit(from_high), pool.submit(small_from_high), pool.submit(small_long_way), pool.submit(small_fast_final), pool.submit(small_side_wind), pool.submit(in_the_hills), pool.submit(hills_behind), pool.submit(hills_behind, 2700.0), pool.submit(waiting), pool.submit(by_the_route)]
            whole += [] if names else [pool.submit(small, n) for n in SMALL_CASES] + [pool.submit(in_the_small_cockpit, *a) for a in ((False,), (True,), (False, True))]
            results = list(pool.map(fly, names or CASES)) + [w.result() for w in whole]
    for name, ok, text, log in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name:20} {text}")
        if not ok:
            print("      " + "\n      ".join(log[-6:]))
    print(f"{sum(r[1] for r in results)} of {len(results)} passed")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
