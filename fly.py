"""Let the bot fly the aircraft you are sitting in, in Microsoft Flight Simulator 2024.

    python fly.py                       take off, fly a circuit, land on the same runway
                                        (from a parking spot: start the engine and taxi out first)
    python fly.py --mission             fly the route planned in the game, and land there
    python fly.py --career              the same in the Career: checks and fuel first, only take-off and landing
    python fly.py --park                already landed: follow the game's blue arrows to parking
    python fly.py --dry-run             show the aircraft and the speeds; touch nothing
    python fly.py --waypoint 13.95,100.70 --waypoint 14.00,100.62 --cruise-alt 3000

While the bot flies, the keyboard and the stick do not reach the aircraft (--no-lock to change that).
To take over: Ctrl+C in this window, or Ctrl+Alt+Q in the game.
"""
import argparse
import copy
import csv
import dataclasses
import json
import math
import os
import re
import sys
import time

import career
import mission as game_plan
import taxi
import terrain
from atc import ASK_OUT, ASK_PARKING, ASK_PATTERN, Radio, Runway, runway_from
from autopilot import Autopilot
import preflight
from inputs import GameKey, KeyboardLock, RadioKey, ShutdownKey, SkipKey, click_game, in_or_out
from jet import SMALL, Jet, JetPilot, SmallJet, SmallJetPilot
from learn import Learner
from pilot import Aircraft, Mission, Pilot, State, clamp, wrap
from screen import Reader
from simconnect import SimConnect, SimConnectError
from steps import VK_RETURN, Steps

INFO = {
    "title": ("TITLE", None),
    "sim_disabled": ("SIM DISABLED", "bool"),
    "lat": ("PLANE LATITUDE", "degrees"),
    "lon": ("PLANE LONGITUDE", "degrees"),
    "engine_type": ("ENGINE TYPE", "enum"),
    "engines": ("NUMBER OF ENGINES", "number"),
    "running": ("GENERAL ENG COMBUSTION:1", "bool"),
    "tail_dragger": ("IS TAIL DRAGGER", "bool"),
    "retractable": ("IS GEAR RETRACTABLE", "bool"),
    "notches": ("FLAPS NUM HANDLE POSITIONS", "number"),
    "span": ("WING SPAN", "meters"),
    "vs0": ("DESIGN SPEED VS0", "knots"),
    "vs1": ("DESIGN SPEED VS1", "knots"),
    "weight": ("TOTAL WEIGHT", "kilograms"),
    "max_weight": ("MAX GROSS WEIGHT", "kilograms"),
    "hdg": ("PLANE HEADING DEGREES TRUE", "degrees"),
    "on_ground": ("SIM ON GROUND", "bool"),
    "on_runway": ("ON ANY RUNWAY", "bool"),
    "slew": ("IS SLEW ACTIVE", "bool"),
}

STATE = {
    "t": ("SIMULATION TIME", "seconds"),
    "lat": ("PLANE LATITUDE", "degrees"),
    "lon": ("PLANE LONGITUDE", "degrees"),
    "alt": ("PLANE ALTITUDE", "feet"),
    "agl": ("PLANE ALT ABOVE GROUND MINUS CG", "feet"),
    "pitch": ("PLANE PITCH DEGREES", "degrees"),            # the sim counts nose down as +
    "bank": ("PLANE BANK DEGREES", "degrees"),              # and left as +
    "hdg": ("PLANE HEADING DEGREES TRUE", "degrees"),
    "ias": ("AIRSPEED INDICATED", "knots"),
    "tas": ("AIRSPEED TRUE", "knots"),
    # Not VERTICAL SPEED: that is the cockpit needle, one second late, and chasing it makes the bot porpoise.
    "climb": ("VELOCITY WORLD Y", "feet per second"),
    "ve": ("VELOCITY WORLD X", "meters per second"),
    "vn": ("VELOCITY WORLD Z", "meters per second"),
    "on_ground": ("SIM ON GROUND", "bool"),
    "flaps": ("FLAPS HANDLE INDEX", "number"),
    "torque": ("TURB ENG MAX TORQUE PERCENT:1", "percent"),
    "n1": ("TURB ENG N1:1", "percent"),
    "temp": ("AMBIENT TEMPERATURE", "celsius"),
    # read back, to notice a human on the controls or a surface that does not answer
    "elevator": ("ELEVATOR POSITION", "position"),
    "aileron": ("AILERON POSITION", "position"),
    "throttle": ("GENERAL ENG THROTTLE LEVER POSITION:1", "percent"),
    "trim_position": ("ELEVATOR TRIM POSITION", "degrees"),
    "gear": ("GEAR HANDLE POSITION", "bool"),
    "parking": ("BRAKE PARKING POSITION", "bool"),
    "brake": ("BRAKE LEFT POSITION", "position"),
    "autopilot": ("AUTOPILOT MASTER", "bool"),
    "crashed": ("CRASH FLAG", "enum"),
}

PISTON, JET, TURBOPROP = 0, 1, 5
REVERSE = -20.0         # percent, the lever at full reverse thrust
AVIONICS_SWITCH = re.compile(r"ELECTRICAL_LINE_AVIONICS_BUS_\d_TO_PWR_BUS_DISTRIB")
AFTER_START = ([(f"ELECTRICAL_GENERATOR_{n}", 0.0) for n in (1, 2)] + [(f"PNEUMATICS_ENGINE_BLEED_{n}", 0.0) for n in (1, 2)]
               + [(f"HYD_{kind}_{n}_PUMP", 0.0) for kind in ("ENG", "ELEC") for n in (1, 2)]
               + [(f"FUEL_PUMP_{end}_{n}", 0.0) for end in ("AFT", "FWD") for n in (1, 2)]
               + [("PNEUMATICS_L_PACK", 1.0), ("PNEUMATICS_R_PACK", 1.0), ("FLT_CONTROLS_PANEL_YAW_DAMPER", 0.0),
                  ("AFT_OVHD_L_IRS", 2.0), ("AFT_OVHD_R_IRS", 2.0)])
# Levers of the Vision Jet: parking brake (1 is on; it hears no event for it), flaps (0, 1, 2), gear (1 is down).
PARKING_LEVER, FLAP_LEVER, GEAR_LEVER = "SF50_HANDLING_PARKING_BRAKE", "SF50_HANDLING_FLAP_SELECTOR", "SF50_HANDLING_LANDING_GEAR_LEVER"
LEARNED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "learned")      # one file per aircraft type
LAST_RUNWAY = os.path.join("logs", "last-runway.json")      # where we took off, for --land


AGAIN = -1      # one_flight: take over anew, the game has moved the aircraft
LOST = -2          # one_flight: the mission has failed


class Handover(Exception):
    """The bot must let go of the controls."""


class Restarted(Handover):
    """The simulation's clock went back."""


class Surface:
    """One control surface. The game weakens the controls as speed rises (to a third at 155 kt in the
    Caravan), so learn how much of a command really arrives and ask for more to make up for it."""

    LEAD = 0.12     # s; the game smooths every command by about this much, so aim ahead by as much

    def __init__(self):
        self.command = self.smooth = 0.0    # last sent, and the same with the game's lag
        self._wanted = 0.0
        self.grip = 1.0
        self._num = self._den = 0.0

    def learn(self, read, ias, fade_speed, dt):
        self.smooth += (self.command - self.smooth) * dt / (dt + 0.12)
        guess = min(1.0, (fade_speed / max(ias, 1.0)) ** 2)     # until there is enough to go on
        keep = 1.0 - min(dt / 4.0, 1.0)
        if not self.fought(read):
            self._num = keep * self._num + self.smooth * read * dt
            self._den = keep * self._den + self.smooth ** 2 * dt
        self.grip = clamp((self._num + 0.004 * guess) / (self._den + 0.004), 0.25, 1.0)

    def ask(self, wanted, dt):
        ahead = self.LEAD * clamp((wanted - self._wanted) / max(dt, 0.01), -4.0, 4.0)
        self._wanted = wanted
        self.command = clamp((wanted + ahead) / self.grip, -1.0, 1.0)
        return self.command

    def follow(self, read):
        """The autopilot moves this surface: be ready to carry on from where it is."""
        self._wanted, self.command = read, clamp(read / self.grip, -1.0, 1.0)
        self.smooth = self.command

    def fought(self, read):
        """True if the surface is somewhere no weakening of our command could put it."""
        return not min(0.0, self.smooth) - 0.2 < read < max(0.0, self.smooth) + 0.2


class Cockpit:
    """Turns simulator data into State and Controls into simulator commands."""

    def __init__(self, sim, info, locked=False, autopilot=True):
        self.sim, self.info, self.locked = sim, info, locked
        self.data = sim.subscribe(STATE)
        self.jet = info["engine_type"] == JET
        self.small = self.jet and info.get("max_weight", 1e9) < SMALL
        # The PC-12 writes its own lever over the variable: it ran down 800 m of runway idling, and over the end of it.
        self.by_axis = self.small or "PC-12" in info.get("title", "")
        self.autopilot = Autopilot(sim, own_window=self.jet and not self.small) if autopilot else None
        self.engines = max(1, int(info["engines"]))
        self.raw = {}
        self._sent = {}
        self._flap_time = self._gear_time = 0.0
        self._fight = 0.0
        self.elevator, self.aileron = Surface(), Surface()
        self.idle = 0.0         # lever position for idle, percent
        self._spoilers, self._spoiler_time = "in", 0.0
        self._still = -9.0
        self._reversing = self._autobrake = False
        self._warm, self._warm_time = None, -99.0

    def sample(self, timeout=3.0):
        """Wait for a sample with newer simulation time; None while paused."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.sim.poll()
            if self.sim.quit:
                raise Handover("the simulator closed")
            _, raw = self.sim.read(self.data)
            if raw and raw["t"] < self.raw.get("t", 0.0) - 1.0:
                raise Restarted("the flight was restarted")
            if raw and raw["t"] > self.raw.get("t", -1.0) + 0.015:
                self.raw = raw
                return State(t=raw["t"], lat=raw["lat"], lon=raw["lon"], alt=raw["alt"],
                             agl=raw["agl"], pitch=-raw["pitch"], bank=-raw["bank"], hdg=raw["hdg"],
                             ias=raw["ias"], tas=max(raw["tas"], raw["ias"]), vs=60.0 * raw["climb"],
                             ve=raw["ve"], vn=raw["vn"], on_ground=raw["on_ground"] > 0.5,
                             flaps=round(raw["flaps"]), torque=raw["torque"],
                             n1=raw["n1"] if self.jet else 0.0, lever=raw["throttle"] / 100.0)
            time.sleep(0.004)
        return None

    def _set(self, var, units, value, step=0.0005):
        """Send only what changed, but repeat everything twice a second."""
        now = time.monotonic()
        old, when = self._sent.get(var, (None, 0.0))
        if old is None or abs(value - old) > step or now - when > 0.5:
            self.sim.set(var, units, value)
            self._sent[var] = (value, now)

    def surfaces(self, elevator, aileron, rudder):
        self._set("ELEVATOR POSITION", "position", elevator)
        self._set("AILERON POSITION", "position", aileron)
        self._set("RUDDER POSITION", "position", rudder)

    def throttle(self, value, ground_idle=False):
        # Flight idle still pulls the Caravan along at 44 kt; on the ground the lever may go below it.
        if self.by_axis or self.jet and "ENGINE_THROTTLE_REVERSER_1" in self.sim.switches():     # these obey only their axis
            for n in range(1, self.engines + 1):
                self._axis(n, value)
            return
        flat = ground_idle and self.raw["on_ground"] > 0.5 and value <= 0.0
        lever = 0.0 if flat else self.idle + (100.0 - self.idle) * value
        for n in range(1, self.engines + 1):
            self._set(f"GENERAL ENG THROTTLE LEVER POSITION:{n}", "percent", lever, step=0.1)

    def jet_levers(self, c):
        """Thrust or reverse, and the spoilers: armed they come up by themselves at touchdown; make sure of it."""
        if self.small:          # it has neither, and its lever springs back unless it is moved by the axis
            return self.throttle(c.throttle)
        back = c.reverse if self.raw["on_ground"] > 0.5 and c.throttle <= 0.0 else 0.0
        own = "ENGINE_THROTTLE_REVERSER_1" in self.sim.switches()       # the 737: only its own levers open the reversers
        if own and (back > 0.3) != self._reversing:
            self._reversing = back > 0.3
            self.reversers(float(self._reversing))
        if self.raw["on_ground"] < 0.5 and c.gear_down and not self._autobrake:     # for the landing: the most there is
            self._autobrake = True
            if "FWD_PDSTL_AUTOBRAKE" in self.sim.switches():
                self.sim.set_switch("FWD_PDSTL_AUTOBRAKE", 5.0)
        for n in range(1, self.engines + 1):
            if own:     # it writes its own lever over the variable, and leaves half of the thrust; its axis it obeys
                if not self._reversing:
                    self._axis(n, c.throttle)
                continue
            self._set(f"GENERAL ENG THROTTLE LEVER POSITION:{n}", "percent", REVERSE * back if back > 0.0 else 100.0 * c.throttle, step=-1.0)     # the 737 writes its own lever over ours
        now = time.monotonic()
        self.anti_ice(now)
        if c.spoilers != self._spoilers and now - self._spoiler_time > 0.3:
            for name, value in {"armed": (("SPOILERS_ARM_SET", 1),), "out": (("SPOILERS_ON", 0),), "half": (("SPOILERS_SET", 8191),),
                                "in": (("SPOILERS_ARM_SET", 0), ("SPOILERS_OFF", 0))}[c.spoilers]:
                self.sim.event(name, value)
            self._spoilers, self._spoiler_time = c.spoilers, now

    def anti_ice(self, now):
        """In the air and near or below freezing: warm the wings, and the engines or the propeller. The 737 gathers ice in every cloud,
        and only its own switches answer. On them 0 is ON; on those of the PC-12, 1."""
        temp = self.raw.get("temp", 15.0)
        cold = self.raw["on_ground"] < 0.5 and temp < (13.0 if self._warm else 10.0)
        if cold != self._warm and now - self._warm_time > 5.0:
            if self._warm is not None or cold:
                print(f"  anti-ice {'on' if cold else 'off'}, {temp:.0f} degrees outside")
            self._warm, self._warm_time = cold, now
            for name in ("ANTI_ICE_ENG_1", "ANTI_ICE_ENG_2", "ANTI_ICE_WING") if self.jet else PROP_ICE:
                self.sim.set_switch(name, float(cold != self.jet))

    def lean(self, alt):
        """High up a piston engine wants less fuel with its thin air. A little on the rich side of the best."""
        if self.info["engine_type"] == PISTON:
            thin = (1.0 - 6.8756e-6 * clamp(alt, 0.0, 25000.0)) ** 4.2559
            for n in range(1, self.engines + 1):
                self._set(f"GENERAL ENG MIXTURE LEVER POSITION:{n}", "percent", clamp(112.0 * thin, 45.0, 100.0), step=1.0)

    def power(self):
        if self.jet:        # the 737's own lever always reads nothing; the fan tells: 20% idling, 89% at lever 87%
            return clamp((self.raw["n1"] - 20.0) / 79.0, 0.0, 1.0)
        return clamp((self.raw["throttle"] - self.idle) / (100.0 - self.idle), 0.0, 1.0)

    def brakes(self, value):
        """By the pedal events: a brake position written as a variable springs back within a tenth of a second."""
        now = time.monotonic()
        old, when = self._sent.get("brakes", (None, 0.0))
        slipped = abs(self.raw["brake"] - value) > 0.1 and now - when > 0.1
        if old is None or abs(value - old) > 0.005 or slipped or now - when > 0.5:
            for side in ("LEFT", "RIGHT"):
                self.sim.event(f"AXIS_{side}_BRAKE_SET", int(-16383 + 32766 * value))
            self._sent["brakes"] = (value, now)

    def apply(self, c, dt, state):
        """Returns True while the aircraft's autopilot has the elevator, ailerons and rudder."""
        auto = bool(self.autopilot and self.autopilot.step(c.autopilot, self.raw["autopilot"] > 0.5, state, time.monotonic()))
        if auto:
            self._sent.pop("ELEVATOR POSITION", None)
            self._sent.pop("AILERON POSITION", None)
            for surface, name in ((self.elevator, "elevator"), (self.aileron, "aileron")):
                surface.follow(self.raw[name])
        elif self.autopilot and self.autopilot.release:
            self.surfaces(self.elevator.ask(c.elevator, dt), self.aileron.ask(0.0, 1.0), 0.0)
        else:
            self.surfaces(self.elevator.ask(c.elevator, dt), self.aileron.ask(c.aileron, dt), c.rudder)
        if self.jet and c.lever is None:
            self.jet_levers(c)
        elif c.lever is None and c.reverse > 0.0 and self.raw["on_ground"] > 0.5 and c.throttle <= 0.0:
            for n in range(1, self.engines + 1):
                self.sim.event(f"THROTTLE{n}_SET", -6000)       # the PC-12 then goes to full reverse
                self._sent.pop(f"THROTTLE{n}_AXIS_SET_EX1", None)
        elif c.lever is None:
            self.throttle(c.throttle, c.ground_idle)
        else:
            for n in range(1, self.engines + 1):
                if self.by_axis:
                    self._axis(n, c.lever / 100.0)
                    continue
                self._set(f"GENERAL ENG THROTTLE LEVER POSITION:{n}", "percent", c.lever, step=-1.0 if self.jet else 0.1)
        if self.jet and not self.small:     # the nosewheel is steered by the tiller; the pedals hardly turn it
            tiller = c.rudder if c.lever is not None else 0.0
            old, when = self._sent.get("tiller", (None, 0.0))
            now = time.monotonic()
            if old is None or abs(tiller - old) > 0.003 or (c.lever is not None and now - when > 0.5):
                self.sim.event("AXIS_STEERING_SET", int(-16383 * tiller))
                self._sent["tiller"] = (tiller, now)
        self.brakes(c.brake)
        self.lean(state.alt)
        if not self.jet and PROP_ICE[0] in self.sim.switches():
            self.anti_ice(time.monotonic())
        if c.trim and not auto:
            for _ in range(4 if self.small else 1):     # one click is only 0.03 degrees in the Vision Jet
                self.sim.event("ELEV_TRIM_UP" if c.trim > 0 else "ELEV_TRIM_DN")
        now = time.monotonic()
        flaps = round(self.raw["flaps"])
        if flaps != c.flaps and now - self._flap_time > 1.0:
            self.sim.event("FLAPS_INCR" if c.flaps > flaps else "FLAPS_DECR")
            if self.small:
                self.sim.set_switch(FLAP_LEVER, float(c.flaps))
            self._flap_time = now
        if self.info["retractable"] and (self.raw["gear"] > 0.5) != c.gear_down and now - self._gear_time > 1.0:
            self.sim.event("GEAR_DOWN" if c.gear_down else "GEAR_UP")
            if self.small:
                self.sim.set_switch(GEAR_LEVER, float(c.gear_down))
            self._gear_time = now
        return auto

    def check_for_human(self, dt):
        """Someone holding the stick keeps the surfaces away from where the bot put them."""
        fade_speed = 1.4 * self.info["vs1"]
        self.elevator.learn(self.raw["elevator"], self.raw["ias"], fade_speed, dt)
        self.aileron.learn(self.raw["aileron"], self.raw["ias"], fade_speed, dt)
        fought = self.elevator.fought(self.raw["elevator"]) or self.aileron.fought(self.raw["aileron"])
        self._fight = self._fight + dt if fought else max(0.0, self._fight - 2 * dt)
        if self.locked:         # the stick is meant to have no say: just write over it, every sample
            if fought:
                self._sent.clear()
            return
        if self._fight > 0.8:
            raise Handover("the controls are being moved by someone else")

    def control_check(self):
        """On the ground: move each surface and see it follow, before trusting it in the air."""
        for name, el, ai in (("elevator", 0.4, 0.0), ("aileron", 0.0, 0.4)):
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                self.surfaces(el, ai, 0.0)
                self.sample(0.5)
            if abs(self.raw[name] - 0.4) > 0.15:
                self.surfaces(0.0, 0.0, 0.0)
                raise Handover(f"control check failed: {name} was set to 0.40 but reads {self.raw[name]:.2f}")
        self.surfaces(0.0, 0.0, 0.0)
        print("control check: elevator and aileron follow the bot")

    def hold_still(self):
        """Call again and again while waiting on the ground: left alone, the levers of the 737 crept up and it rolled away."""
        now = time.monotonic()
        if now - self._still > 1.0:
            self._still = now
            self.parking_brake(1)
            self.throttle(0.0, ground_idle=True)

    def parking_brake(self, on):
        self.sim.event("PARKING_BRAKE_SET", on)
        if self.small:
            self.sim.set_switch(PARKING_LEVER, float(on))

    def release_brake(self):
        if self.raw["parking"] > 0.5:
            self.parking_brake(0)

    def prepare(self, on_ground):
        if self.raw["autopilot"] > 0.5 and (on_ground or not self.autopilot):
            self.sim.event("AUTOPILOT_OFF")
        if not self.jet or self.small:      # without it the airspeed freezes in the first cloud
            self.sim.event("PITOT_HEAT_ON")
        for n in range(1, self.engines + 1):
            self.sim.set(f"GENERAL ENG PROPELLER LEVER POSITION:{n}", "percent", 100.0)
            if self.info["engine_type"] == PISTON:
                self.sim.set(f"GENERAL ENG MIXTURE LEVER POSITION:{n}", "percent", 100.0)
        if self.info["engine_type"] == TURBOPROP:
            # Below flight idle a turboprop lever flattens the propeller into a brake. The game parks the
            # lever at flight idle (15% in the Caravan), so never go under that.
            lever = self.raw["throttle"]
            self.idle = 0.0 if "PC-12" in self.info["title"] else lever if on_ground and 1.0 < lever < 30.0 else 15.0

    def after_landing(self):
        """A jet leaving the runway: reversers and spoilers in, the automatic brake off."""
        if self.jet:
            self.reversers(0.0)
            self.sim.event("SPOILERS_ARM_SET", 0)
            self.sim.event("SPOILERS_OFF", 0)
            self.sim.set_switch("FWD_PDSTL_AUTOBRAKE", 1.0)

    def start_up(self, patience=150.0):
        """Parked with a cold engine: brake on, start, and wait until it runs steadily."""
        print("starting the engine")
        self.parking_brake(1)
        if self.jet:
            return self.start_jet()
        turbine = self.info["engine_type"] == TURBOPROP
        did = self.sim.subscribe({"burning": ("GENERAL ENG COMBUSTION:1", "bool"), "n1": ("TURB ENG N1:1", "percent")})
        steady, asked, end = 0.0, -99.0, time.monotonic() + patience
        while time.monotonic() < end:
            self.sim.poll()
            time.sleep(0.1)
            v = self.sim.read(did)[1]
            if not v:
                continue
            if v["burning"] < 0.5 and v["n1"] < 2.0 and time.monotonic() - asked > 30.0:
                self.sim.event("ENGINE_AUTO_START")     # the game ignores it while the pilot walks around outside
                asked = time.monotonic()
            steady = steady + 0.1 if v["burning"] > 0.5 and (not turbine or v["n1"] > 45) else 0.0
            if steady > 5.0:
                print("engine running")
                return
        raise Handover("the engine does not start; start it yourself, then run the bot again")

    def start_jet(self, patience=420.0):
        """The game's own start: first the APU, then with its air one engine after the other. Wait for all of them."""
        seen = {"apu": ("APU PCT RPM", "percent")}
        for n in range(1, self.engines + 1):
            seen.update({f"burning{n}": (f"GENERAL ENG COMBUSTION:{n}", "bool"), f"n2{n}": (f"TURB ENG N2:{n}", "percent"),
                         f"turning{n}": (f"GENERAL ENG STARTER:{n}", "bool")})
        did, numbers, fed = self.sim.subscribe(seen), range(1, self.engines + 1), set()
        begin = asked = last = time.monotonic()
        self.sim.event("ENGINE_AUTO_START")
        tries, steady, best, better = 1, 0.0, 0.0, begin
        while time.monotonic() < begin + patience:
            self.sim.poll()
            time.sleep(0.1)
            v, now = self.sim.read(did)[1], time.monotonic()
            dt, last = now - last, now
            if not v:
                continue
            steady = steady + dt if all(v[f"burning{n}"] > 0.5 and v[f"n2{n}"] > 50 for n in numbers) else 0.0
            if steady > 5.0:
                print("engines running")
                self.after_start()
                return
            for n in numbers:       # the game's 737 creeps to 18% and never lights by itself: give it fuel and light it
                if v[f"turning{n}"] > 0.5 and v[f"burning{n}"] < 0.5 and now - asked > 14 and v[f"n2{n}"] > 4:
                    if n not in fed:
                        fed.add(n)
                        self.sim.event(f"MIXTURE{n}_SET", 16383)
                    self.sim.set(f"GENERAL ENG COMBUSTION:{n}", "bool", 1.0)
            fastest = sum(v[f"n2{n}"] for n in numbers)
            if fastest > best + 0.5:
                best, better = fastest, now
            idle = not any(v[f"turning{n}"] > 0.5 or v[f"burning{n}"] > 0.5 for n in numbers)
            if idle and v["apu"] > 95 and now - asked > 20 and tries < 3:     # the first try ran out while the APU spun up
                self.sim.event("ENGINE_AUTO_START")
                tries, asked, best, better = tries + 1, now, 0.0, now
            elif v["apu"] > 95 and now - max(better, asked) > 45:
                raise Handover(f"the engine turns at {best:.0f}% and does not light; this happens to the game's 737 when it starts "
                               "cold. Load the flight on the runway, where the engines already run")
        raise Handover("the engines do not start; load the flight on the runway, where they already run")

    def after_start(self):
        """The 737's own switches, where 0 is mostly ON: generators, air, pumps, yaw damper, inertial system."""
        have = self.sim.switches()
        for name, value in AFTER_START:
            if name in have:
                self.sim.set_switch(name, value)
                time.sleep(0.3)

    def power_up(self, patience=15.0):
        """Before driving off: electricity for the screens and radios, and the lights."""
        for name in self.sim.switches():        # the C208B's own avionics switches; no event moves them
            if AVIONICS_SWITCH.fullmatch(name) and self.sim.switch(name) == 0.0:
                self.sim.set_switch(name, 1.0)
        did = self.sim.subscribe({"avionics": ("AVIONICS MASTER SWITCH", "bool"), "com": ("COM STATUS:1", "enum")})
        for light in ("BEACON", "NAV", "TAXI", "LANDING"):
            self.sim.event(light + "_LIGHTS_ON")
        self.sim.event("STROBES_ON")
        switched, end = False, time.monotonic() + patience
        while time.monotonic() < end:
            self.sim.poll()
            time.sleep(0.1)
            v = self.sim.read(did)[1]
            if v and v["avionics"] < 0.5 and not switched:
                self.sim.event("AVIONICS_MASTER_SET", 1)
                switched = True
            elif v and v["com"] < 0.5:
                print("radio and lights on")
                return
        print("the radio has no power; ATC will not hear us")

    def _axis(self, n, throttle):
        now, name = time.monotonic(), f"THROTTLE{n}_AXIS_SET_EX1"
        old, when = self._sent.get(name, (None, 0.0))
        # At Wakefield a lever on the desk pushed the power to 99% on final, between two of ours: 111 kt over the runway.
        slipped = self.by_axis and abs(self.raw["throttle"] - 100.0 * throttle) > 20.0 and now - when > 0.1
        if old is None or abs(throttle - old) > 0.002 or slipped or now - when > 0.5:
            self.sim.event(name, int(-16383 + 32766 * throttle))
            self._sent[name] = (throttle, now)

    def reversers(self, value):
        """The reverse levers of the 737's own cockpit: 1 is idle reverse, no thrust either way."""
        for name in ("ENGINE_THROTTLE_REVERSER_1", "ENGINE_THROTTLE_REVERSER_2"):
            if name in self.sim.switches():
                self.sim.set_switch(name, value)

    def push_back(self, metres, lock=None):
        """Let the game's tug push us straight back. True if it did; ends with the parking brake on."""
        print(f"pushing back {metres:.0f} m")
        did = self.sim.subscribe({"tug": ("PUSHBACK STATE", "enum")})       # 3: none
        start = self.sample(10)
        if start is None:
            raise Handover("the simulator is paused")
        h = math.radians(start.hdg)
        asked, stopping, still, back, looked = time.monotonic(), None, 0.0, 0.0, 0.0
        last = start
        patience = 60.0 if self.jet else 3.0
        if self.jet:        # idling engines push harder than the tug: open the reversers, and brake until it holds us
            self.reversers(1.0)
            self.brakes(1.0)
            end = time.monotonic() + 5.0
            while time.monotonic() < end:
                self.sample(1.0)
        self.parking_brake(0)
        self.sim.event("TOGGLE_PUSHBACK")
        try:
            while True:
                state = self.sample(10)
                if state is None:
                    raise Handover("the simulator is paused")
                now, tug = time.monotonic(), (self.sim.read(did)[1] or {}).get("tug", 3.0)
                north = (state.lat - start.lat) * 111132.0
                east = (state.lon - start.lon) * 111320.0 * math.cos(math.radians(start.lat))
                back = -(north * math.cos(h) + east * math.sin(h))
                speed = math.hypot(state.ve, state.vn)
                still = still + state.t - last.t if speed < 0.1 else 0.0
                last = state
                if stopping is None:
                    if lock and lock.wants_out:
                        raise Handover("Ctrl+Alt+Q")
                    if now - looked > 1.0:
                        looked = now
                        self.sim.look_around(3000)
                    ground = taxi.Ground(state.lat, state.lon, [], [], [])
                    # Only what is behind the tail: the tug itself is at our nose.
                    blocked = back > 1.0 and any(
                        8.0 < -(t.x * math.sin(h) + t.y * math.cos(h)) < 20.0 + t.reach
                        and abs(t.x * math.cos(h) - t.y * math.sin(h)) < t.reach + self.info["span"] / 2 + 1.0
                        for t in taxi.things_around(ground, self.sim.around, state.lat, state.lon))
                    if self.jet:
                        self.brakes(1.0 if tug > 2.5 else 0.0)
                    no_tug = now - asked > min(patience, 20.0) and tug > 2.5
                    if back > metres - 1.0 or blocked or no_tug or back < -0.5 or (now - asked > 90.0 and back < 1.0) \
                            or now - asked > 120.0 + metres:
                        if blocked:
                            print("  something is behind us")
                        stopping = now
                        if not no_tug:
                            self.sim.event("TOGGLE_PUSHBACK")
                        if no_tug or back < 1.0:
                            self.parking_brake(1)
                elif (still > 2.0 and tug > 2.5) or now - stopping > 20.0:
                    break
        except BaseException:
            if stopping is None:
                self.sim.event("TOGGLE_PUSHBACK")
            raise
        finally:
            self.parking_brake(1)
            if self.jet:
                self.reversers(0.0)
                self.brakes(0.0)
        print(f"  pushed back {back:.0f} m")
        return back > metres - 3.0

    def shut_down(self, patience=10.0):
        """Parked: brake on, then the engine off. True if it really stopped burning."""
        self.throttle(0.0, ground_idle=True)
        self.parking_brake(1)
        burning = self.sim.subscribe({f"burning{n}": (f"GENERAL ENG COMBUSTION:{n}", "bool") for n in range(1, self.engines + 1)})
        self.sim.event("ENGINE_AUTO_SHUTDOWN")
        begin, cut = time.monotonic(), False
        while time.monotonic() < begin + patience + (10.0 if self.jet else 0.0):
            self.sim.poll()
            time.sleep(0.1)
            if self.jet and not cut and time.monotonic() - begin > 6.0:     # still running: close the fuel levers
                cut = True
                for n in range(1, self.engines + 1):
                    self.sim.event(f"MIXTURE{n}_SET", 0)
            values = self.sim.read(burning)[1]
            if values and max(values.values()) < 0.5:
                print("engine off")
                return True
        print("the engine is still running; shut it down yourself")
        return False

    def out_of_the_wind(self, patience=120.0):
        """Parked, the engine off, but the wind on the nose keeps the propeller turning, and the game waits for it to stand
        (Miyakejima, 30 kt and more): let the tug take us round, back onto the same spot, across the wind."""
        names = {"burning": ("GENERAL ENG COMBUSTION:1", "bool"), "prop": ("PROP RPM:1", "rpm"), "tug": ("PUSHBACK STATE", "enum"),
                 "wind": ("AMBIENT WIND VELOCITY", "knots"), "from": ("AMBIENT WIND DIRECTION", "degrees")}
        did = self.sim.subscribe(names)
        start, v = self.sample(10), None
        end = time.monotonic() + 3.0
        while v is None and time.monotonic() < end:
            self.sim.poll()
            time.sleep(0.1)
            v = self.sim.read(did)[1]
        if self.jet or not start or not v or v["burning"] > 0.5 or v["prop"] < 100.0 or v["wind"] < 10.0:
            return False
        print(f"the wind ({v['wind']:.0f} kt) keeps the propeller turning: the tug takes us round, across the wind")
        ends = [(v["from"] + side + more) % 360.0 for side in (90, -90) for more in (-20, -10, 0, 10, 20)]
        ground = taxi.Ground(start.lat, start.lon, [], [], [])
        gone, near, thought, aim, last = 0.0, 99.0, -99.0, start.hdg, (0.0, 0.0)
        self.parking_brake(0)
        self.sim.event("TOGGLE_PUSHBACK")
        begin, there = time.monotonic(), False
        try:
            while time.monotonic() - begin < patience:
                state = self.sample(10)
                if state is None:
                    raise Handover("the simulator is paused")
                now, here = time.monotonic(), ground.xy(state.lat, state.lon)
                gone, last = gone + math.dist(here, last), here
                off = math.hypot(*here)
                if off > 45.0 or now - begin > 15.0 and gone < 1.0:
                    break
                if gone > 10.0 and min(abs(wrap(state.hdg - h)) for h in ends) < 15.0:
                    if off < 1.5 or off < 5.0 and off > near + 0.3:
                        there = True
                        break
                    near = min(near, off)
                if now - thought > 1.0:
                    thought = now
                    aim = taxi.tug_way(-here[0], -here[1], state.hdg, ends)[2]
                if (self.sim.read(did)[1] or v)["tug"] < 2.5:
                    self.sim.event("KEY_TUG_HEADING", int(aim % 360.0 / 360.0 * 4294967295))
        finally:
            self.sim.poll()
            if (self.sim.read(did)[1] or v)["tug"] < 2.5:
                self.sim.event("TOGGLE_PUSHBACK")
            self.parking_brake(1)
        print(f"  {'back on the spot' if there else 'not back on the spot'}, {off:.1f} m off")
        return there

    def let_go(self):
        """Leave the aircraft tidy: neutral stick in the air, idle and braked on the ground."""
        if not self.raw:
            return
        if self._spoilers == "half":        # nobody expects it out
            self.sim.event("SPOILERS_OFF")
        if self.raw["autopilot"] > 0.5 and self.raw["on_ground"] < 0.5:
            print("the aircraft's autopilot is still on and holds heading and altitude; the power is yours")
            return
        self.surfaces(0.0, 0.0, 0.0)
        if self.raw["on_ground"] > 0.5:
            self.throttle(0.0, ground_idle=True)
            if self.raw["ias"] > 25:
                self.brakes(0.6)
            else:
                self.brakes(0.0)
                self.parking_brake(1)      # or the idling propeller drags it away
        elif self.raw["agl"] > 100 and self.raw["throttle"] < 60:
            self.throttle(0.6)      # do not hand over an aircraft that is gliding down with the power off


def arguments():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="show the plan; touch no controls")
    p.add_argument("--waypoint", action="append", default=[], metavar="LAT,LON", help="fly over this point (repeatable)")
    p.add_argument("--mission", action="store_true",
                   help="fly the route planned in the game and land at its destination (also from the air)")
    p.add_argument("--career", action="store_true",
                   help="--mission by the rules for the Career: maintenance and fuel first, skip all but take-off and landing, "
                        "Restart when a Mission Step stays open")
    p.add_argument("--until", type=int, metavar="CREDITS",
                   help="with --career: after a mission take the next one with the VIP sign, until the game shows this many credits")
    p.add_argument("--land", action="store_true",
                   help="started in the air: go back to the runway of the last take-off and land")
    p.add_argument("--park", action="store_true", help="on the ground: no flight, only drive to parking")
    p.add_argument("--stay", action="store_true", help="stop on the runway after landing, do not drive to parking")
    p.add_argument("--straight", type=float, default=0.0, metavar="FT", help="after take-off straight ahead up to this height above the field")
    p.add_argument("--safe-until", metavar="LAT,LON", help="--safe-alt no longer counts once we are past this point")
    p.add_argument("--other-end", action="store_true", help="with --mission or --career: land on the same runway from its other end")
    p.add_argument("--glide", type=float, default=0.0, metavar="DEG", help="come down to the runway on this slope, 3 to 5.5 degrees (default: 3, or that of its lights)")
    p.add_argument("--safe-alt", type=float, default=0.0, metavar="FT", help="on the way, follow ATC down to this altitude, feet MSL")
    p.add_argument("--wait-to-land", action="store_true",
                    help="with --mission: fly over the airport first, and circle there until ATC clears the landing")
    p.add_argument("--wait-for-atc", action="store_true",
                    help="with --mission: stay at the cruising altitude until ATC allows the descent")
    p.add_argument("--on-route", action="store_true", help="the --waypoint points lie on the route in the aircraft's GPS: NAV may fly them")
    p.add_argument("--cruise-alt", type=float, default=0.0, metavar="FT", help="altitude for the waypoints, feet MSL")
    p.add_argument("--near", action="store_true",
                   help="propeller aircraft: a small circuit with a final of about 4 km (not with --mission)")
    p.add_argument("--pattern-height", type=float, default=0.0, metavar="FT",
                   help="circuit height above the field (1000, jets 3000)")
    p.add_argument("--right", action="store_true", help="right-hand circuit (default is left)")
    p.add_argument("--aim", type=float, default=0.0, metavar="M",
                   help="touchdown point, metres ahead of the start, if the game does not tell")
    p.add_argument("--no-lock", action="store_true", help="let your stick and keyboard through; moving the stick takes over")
    p.add_argument("--no-autopilot", action="store_true", help="fly by hand all the way, without the aircraft's autopilot")
    p.add_argument("--no-atc", action="store_true", help="do not listen to or answer ATC")
    p.add_argument("--rotate", type=float, default=0.0, metavar="KT")
    p.add_argument("--climb", type=float, default=0.0, metavar="KT")
    p.add_argument("--approach", type=float, default=0.0, metavar="KT")
    p.add_argument("--landing-flaps", type=int, default=0, metavar="N", help="land with at most this many notches of flap (strong or gusty wind)")
    p.add_argument("--pitch-gain", type=float, default=1.0, help="lower it if the nose bobs, raise it if it is lazy")
    p.add_argument("--roll-gain", type=float, default=1.0, help="the same for the wings")
    p.add_argument("--no-learning", action="store_true", help="do not learn from this flight, nor use what was learnt")
    p.add_argument("--force", action="store_true", help="fly even if the aircraft type is not supported or the runway is too short to land on")
    a = p.parse_args()
    a.mission = a.mission or a.career and not a.park
    try:
        a.waypoint = [tuple(float(v) for v in w.split(",")) for w in a.waypoint]
        a.safe_until = a.safe_until and tuple(float(v) for v in a.safe_until.split(","))
        if any(len(w) != 2 or abs(w[0]) > 90 or abs(w[1]) > 180 for w in a.waypoint):
            raise ValueError
    except ValueError:
        p.error("a waypoint looks like 13.95,100.70")
    return a


def read_info(sim):
    did = sim.subscribe(INFO)
    end = time.monotonic() + 5
    while time.monotonic() < end:
        sim.poll()
        info = sim.read(did)[1]
        if info:
            return info
        time.sleep(0.02)
    raise Handover("the simulator sends no aircraft data")


def objections(info, args):
    """Reasons not to fly: (always, unless --force)."""
    hard, soft = [], []
    if info["sim_disabled"] or (abs(info["lat"]) < 0.5 and abs(info["lon"]) < 0.5):
        hard.append("the simulator is in a menu; start a flight and press Ready to Fly")
        return hard, soft
    if info["slew"]:
        hard.append("slew mode is on")
    if not info["running"] and (args.park or not info["on_ground"]):
        hard.append("the engine is not running")
    if info["vs0"] < 20 or info["vs1"] < 20:
        hard.append("this aircraft gives no stall speeds")
    if info["engine_type"] not in (PISTON, TURBOPROP, JET):
        soft.append("only aeroplanes with propellers or jet engines are supported")
    if info["tail_dragger"] and info["on_ground"] and not args.park:
        soft.append("tailwheel take-offs are not supported")
    return hard, soft


def main():
    asked, career_round, lost = arguments(), career.Round(), 0
    if asked.career and asked.until:
        code = go_on(asked.until, only_there=True)
        if code != AGAIN:
            return code
    while True:         # each time around, the game has put the aircraft somewhere else
        if asked.career and asked.park:         # landed already: only the rest of this mission
            career_round.landed = career_round.skipped = True
        code = one_flight(copy.copy(asked), career_round)
        if asked.career and asked.park:
            asked.park, asked.mission = False, True
        lost = lost + 1 if code == LOST else 0 if code == 0 else lost
        if code in (0, LOST) and lost < 3 and asked.career and asked.until:
            code, career_round = go_on(asked.until), career.Round()
        if code != AGAIN:
            return code


def go_on(until, only_there=False):
    """After a mission, or in the headquarters: take the next one. AGAIN if there is one to fly, 0 if we have enough credits.
    only_there: do nothing unless the headquarters are shown now; we may be in a mission already."""
    try:
        sim = SimConnect()
    except SimConnectError as e:
        print("error:", e)
        return 2
    reader = Reader(every=0.6)
    page = career.Screen(reader, click_game, career.press_key)
    try:
        if only_there and not career.at_headquarters(page) and not page.spot("next", 0.5):
            return AGAIN
        have = career.headquarters(page)
        print(f"credits: {have:,} of {until:,}")
        if have >= until:
            return 0
        for left in (2, 1, 0):
            try:
                career.next_mission(page, sim.airport)
                return AGAIN
            except career.Trouble as e:
                if not left or not career.back_to_headquarters(page):
                    raise
                print(f"trying again: {e}")
    except career.Trouble as e:
        print("no next mission:", e)
        return 1
    finally:
        reader.close()
        sim.close()


def follow_clearance(sim, pilot, state):
    """Read the game's route again after a clearance in the air, and fly it if it is another one."""
    goal, text = pilot.m.destination, sim.saved_state()
    points = game_plan.full_route(text, goal) if text and goal else []
    if not points:
        return False
    _, limits = game_plan.limits(text, goal)
    left = game_plan.still_ahead(points, (state.lat, state.lon), state.lat, state.lon, (goal.lat, goal.lon))
    return pilot.new_route(left, limits[len(limits) - len(left):])


def begin_career(sim, career_round):
    """The Career on the ground: the mission's page, the walk around, the taxi. True if we may go on and fly."""
    if career_round.skipped:
        return True
    flying = (preflight.one_look(sim, {"ground": ("SIM ON GROUND", "bool")}) or {}).get("ground", 1) < 0.5
    reader = Reader(every=0.6)
    page = career.Screen(reader, click_game, career.press_key)
    try:
        if flying:          # or only the game's menu: on the page of the mission to Rheine it said the same
            page.look()
            if not (page.spot("fly", 0.8) and page.spot("m?anage aircra(?:ft?)?")):
                return True
        if career.look_after(page):
            time.sleep(10.0)
        skip = SkipKey()
        if not career.to_the_runway(sim, reader, click_game, career.press_key, skip):
            start_again(page, career_round)
        skip.wait()
        return True
    finally:
        reader.close()


def start_again(page, career_round):
    """A step stays open although Enter was pressed: Restart. Raises career.Again."""
    if career_round.restarts >= career.RESTARTS:
        raise Handover("a Mission Step still stays open after several restarts")
    career.restart(page)
    career_round.__init__(career_round.restarts + 1)
    time.sleep(10.0)
    raise career.Again("a Mission Step stayed open: the mission begins again")


def mind_the_steps(radio, career_round, flying=False):
    """A step that stays open although Enter was pressed: Restart, but only on the ground before the take-off. In the
    air, on the way to VVGL, that ended the mission: "You landed in the wrong place". There we keep on pressing."""
    if radio.steps:
        radio.steps.LATER = 30.0 if career_round and flying else Steps.LATER
    if career_round and not flying and not career_round.skipped and not career_round.landed and radio.steps and radio.steps.skip != "shutdown" and radio.steps.stuck(time.monotonic()):
        start_again(career.Screen(radio.reader, click_game, career.press_key), career_round)


def one_flight(args, career_round):
    try:
        sim = SimConnect()
    except SimConnectError as e:
        print("error:", e)
        return 2
    cockpit = lock = reader = learner = None
    code = 1
    try:
        print("connected to", sim.app)
        if args.career and not args.dry_run and not begin_career(sim, career_round):
            return 1
        if not args.dry_run and not preflight.get_in(sim, Reader, click_game, in_or_out):
            return 1
        info = read_info(sim)
        if info["on_ground"] and not info["on_runway"] and last_runway(info["lat"], info["lon"], info["hdg"]):
            info["on_runway"] = 1.0         # at Don Mueang the game said no in the middle of 03L
        if args.career and info["on_ground"] and not info["on_runway"] and at_the_start(sim, info):
            info["on_runway"] = 1.0
        if args.career and info["on_ground"] and info["on_runway"]:
            course = runway_course(sim, info)
            if course is not None and abs(wrap(course - info["hdg"])) > 30:
                print("standing on another runway than the one we are to use")     # the bot took off from Sywell's 31 instead of 21R
                info["on_runway"] = 0.0
        jet, small = info["engine_type"] == JET, False
        own = dict(vs0=info["vs0"], vs1=info["vs1"], rotate=args.rotate, climb=args.climb, approach=args.approach,
                   flap_notches=min(int(info["notches"]), args.landing_flaps or 99), pitch_gain=args.pitch_gain, roll_gain=args.roll_gain)
        if info["engine_type"] == PISTON and info["weight"] < 1500 and info["vs1"] < 60:
            sim.enough_runway = 550.0       # a light Cessna is off the ground after some 250 m
            own["calm"] = 0.4               # and answers the elevator six times as fast as a Caravan
        if info["engine_type"] == TURBOPROP and info["weight"] < 5000:
            sim.enough_runway = 650.0 if info["retractable"] else 550.0     # a Caravan is 50 ft high after some 390 m, with little in it
        if "PC-12" in info["title"]:    # the game gives the stall speed of the full weight without flaps: 91 kt
            own.update(vs0=58.0, vs1=min(info["vs1"], 78.0), rotate=args.rotate or 82.0, climb=args.climb or 130.0, approach=args.approach or 78.0,
                       up=2600.0, reverse=True, brakes=1.1, drag=1e-3,        # slowed by 1.1 m/s^2 at Pajares with 60% of the brakes
                       pitch_gain=2.5 * args.pitch_gain)     # its elevator is weak: with the usual hand the sink rate swung by 400 ft/min
        if jet:
            small = info["max_weight"] < SMALL
            aircraft = (SmallJet if small else Jet)(weight=info["weight"], max_weight=info["max_weight"], **own)
            args.stay = not (small and args.career)     # the big one cannot taxi to a gate yet
        else:
            aircraft = Aircraft(turboprop=info["engine_type"] == TURBOPROP, **own)
            if "PC-12" in info["title"]:
                aircraft.cruise = 180.0         # far out; it slows down in time for the last turns
        chosen = args.pattern_height > 0
        args.pattern_height = args.pattern_height or (1000.0 if not jet else 1500.0 if small else 3000.0)
        args.aim = args.aim or (400.0 if jet and not small else 200.0)
        print(f"{info['title']}: rotate {aircraft.rotate:.0f}, climb {aircraft.climb:.0f}, "
              f"circuit {aircraft.pattern:.0f}, approach {aircraft.approach:.0f} kt")
        hard, soft = objections(info, args)
        if not hard:
            soft += preflight.look_over(sim, course=runway_course(sim, info) if small and info["on_ground"] else None,
                                        over=1.12 if args.career else 1.01)       # the cargo is the mission's choice: 11% too much to Rheine
        for text in hard + soft:
            print("cannot fly:" if text in hard or not args.force else "warning:", text)
        if hard or (soft and not args.force):
            return 1
        if args.park and not info["on_ground"]:
            print("cannot fly: --park is for an aircraft on the ground")
            return 1
        mission = Mission(near=args.near and (small or not jet), pattern_height=args.pattern_height, firm_circuit=chosen, any_length=args.force, aim=args.aim, right_pattern=args.right,
                          waypoints=args.waypoint, cruise_alt=args.cruise_alt, glide=args.glide and min(5.5, max(3.0, args.glide)), safe_alt=args.safe_alt,
                          safe_until=args.safe_until or (), straight=args.straight)
        if args.mission:
            try:
                plan, name, mission.destination = game_plan.load(sim, info["lat"], info["lon"], info["on_ground"])
            except game_plan.NoPlan as e:
                print("cannot fly:", e)
                return 1
            if args.other_end:
                mission.destination, name = other_end(mission.destination), f"{name}, from its other end"
            mission.cruise_alt = mission.cruise_alt or plan.cruise_alt
            if plan.career:
                print("this is a Career flight: only Enter for ATC and the Mission Steps, and the altitudes of the game's route")
                if (jet or info["engine_type"] == TURBOPROP) and not mission.cruise_alt and 5000 <= plan.top <= 41000:
                    mission.cruise_alt = plan.top if jet else min(plan.top, 30000.0 if info["retractable"] else 24500.0)
                if not mission.waypoints:
                    mission.limits = plan.limits
                # Far out on a wide circuit the game lost track of us at Wakefield: the tower's turn came only at the touchdown.
                if not info["on_ground"] and game_plan.distance(info["lat"], info["lon"], mission.destination.lat, mission.destination.lon) < 20000:
                    career_round.skipped = True     # started again in the air behind the skip
                mission.short = (small or not jet) and career_round.skipped
            mission.waypoints = mission.waypoints or plan.points
            mission.land, mission.ifr, mission.survey = True, plan.ifr, plan.survey
            mission.wait_for_atc, mission.wait_to_land = args.wait_for_atc, args.wait_to_land
            mission.gps = (small or not jet) and (args.on_route or not args.waypoint)     # the 737's own computer has a route of its own
            print(f"mission: {plan.departure} to {plan.destination} runway {name}, {len(mission.waypoints)} points between, "
                  f"{game_plan.distance(info['lat'], info['lon'], mission.destination.lat, mission.destination.lon) / 1000:.0f} km")
            if plan.career and (small or not jet):
                mind_the_hills(mission, asked=bool(args.glide))
        elif args.land and not info["on_ground"]:
            try:
                with open(LAST_RUNWAY) as f:
                    mission.runway, mission.land = Runway(**json.load(f)), True
            except (OSError, ValueError, TypeError):
                print("cannot fly: --land needs the runway of an earlier take-off, and none is saved")
                return 1
            if abs(mission.runway.lat - info["lat"]) > 0.3 or abs(mission.runway.lon - info["lon"]) > 0.3:
                print("cannot fly: the runway of the last take-off is more than about 30 km away")
                return 1
        pilot = (SmallJetPilot if small else JetPilot if jet else Pilot)(aircraft, mission)
        goal = mission.destination or mission.runway
        why = goal and pilot.why_not(goal)
        if why:
            print(f"cannot fly: {why}. Choose a longer runway; --force lands there anyway")
            return 1
        if args.dry_run and args.park:
            _, spot, way, _ = way_to_parking(sim, info["lat"], info["lon"], info["hdg"], info["span"])
            print(f"way to {spot.name}: {len(taxi.smooth(way))} m")
        if args.dry_run:
            print("ready; run again without --dry-run to fly")
            return 0
        cockpit = Cockpit(sim, info, locked=not args.no_lock, autopilot=not args.no_autopilot)
        if args.career and cockpit.autopilot:       # "Reach 1500m" was never ticked at 4,940 ft: the altimeter showed 4,800
            cockpit.autopilot.BY_ALTIMETER = 3500.0
        if not args.no_atc:
            reader = Reader(every=0.6)
        radio = Radio(sim, reader, RadioKey())
        radio.steps = Steps(GameKey(VK_RETURN))
        radio.career = plan.career if args.mission else game_plan.is_career(sim.saved_state())
        if args.mission:
            radio.ifr = plan.ifr
            radio.runways = plan.ends
            mhz = sim.tower(plan.destination)
            radio.tower = mhz and (mhz, mission.destination.lat, mission.destination.lon)
            radio.other_towers = sim.stations(plan.destination, 6)[1:]
            radio.destination = plan.destination
            radio.behind = sim.stations(plan.departure, 6) + sim.stations(plan.departure, 5)
        if not args.no_lock:
            lock = KeyboardLock()
            print("keyboard and stick are locked out of the aircraft; Ctrl+Alt+Q in the game to take over"
                  if lock.active else "warning: Windows refused the keyboard lock")
        if not args.no_learning:
            learner = Learner(info["title"], pilot, LEARNED)
        code = fly(sim, cockpit, pilot, radio, lock, talk=not args.no_atc,
                   park=not args.stay, only_park=args.park, learner=learner, career_round=career_round if args.career else None)
    except career.Again as e:
        print(e)
        code = AGAIN
    except career.Failed as e:
        print(f"the mission has failed: {e}")
        code = LOST
    except career.Trouble as e:
        print("cannot fly:", e)
    except Restarted as e:
        if career_round.skips and not career_round.skipped:     # the clock may start anew behind the skip
            career_round.skipped, code = True, AGAIN
            print("the game has skipped to the descent")
        else:
            print(f"\nYOU HAVE CONTROL: {e}")
    except Handover as e:
        print(f"\nYOU HAVE CONTROL: {e}")
    except KeyboardInterrupt:
        print("\nYOU HAVE CONTROL: stopped with Ctrl+C")
    except SimConnectError as e:
        print("error:", e)
    finally:
        if lock:
            lock.close()
        if reader:
            reader.close()
        try:
            if cockpit and not sim.quit and code != AGAIN:
                cockpit.let_go()
        except SimConnectError:
            pass
        if learner and learner.trained and not learner.kept:     # stopped on the way: keep what was learnt until then
            learner.finish()
        for text in dict.fromkeys(sim.errors):
            print("simulator complaint:", text)
        sim.close()
    return code


def put_back(cockpit, patience=90.0):
    """After a crash the Career puts the aircraft back in the air, with nobody flying it. True once it has."""
    end = time.monotonic() + patience
    while time.monotonic() < end:
        try:
            if cockpit.sample(0.5) and cockpit.raw["crashed"] == 0:
                return True
        except Restarted:       # its clock may start anew
            return True
    return False


def mind_the_hills(mission, asked=False, look=terrain.look):
    """Before a Career landing: a steeper way down, and a higher circuit, where hills stand in the way. At Ann the usual
    3 degrees led into a ridge 4 km before the runway."""
    there = mission.destination
    found = look(there, right=mission.right_pattern)
    if not found:
        print("the map of ground heights does not answer: coming down the usual way")
        return
    need, where, top = found
    if where and not asked:
        mission.glide = min(terrain.STEEPEST, need + 0.2)
        print(f"a hill of {where[1]:.0f} ft stands {where[0] / 1000:.1f} km before the runway: coming down at {mission.glide:.1f} degrees")
        if need > terrain.STEEPEST:
            print("warning: that is still too low over it; better another runway, or --other-end")
    height = min(top - there.alt + 1150.0, 3000.0)
    if mission.firm_circuit and height > mission.pattern_height:
        mission.pattern_height = height
        print(f"hills up to {top:.0f} ft beside the runway: the circuit is {height:.0f} ft above it")


def other_end(runway):
    """The same runway, landed on from the other side: when the wind is behind us on the one the game wants."""
    a = math.radians(runway.heading)
    lat = runway.lat + runway.length * math.cos(a) / 111132.0
    lon = runway.lon + runway.length * math.sin(a) / (111320.0 * math.cos(math.radians(runway.lat)))
    return Runway(lat, lon, (runway.heading + 180.0) % 360.0, runway.alt, runway.length, runway.aim, soft=runway.soft)


def remember(runway):
    """For --land, and for a take-off from where a landing ended."""
    os.makedirs("logs", exist_ok=True)
    with open(LAST_RUNWAY, "w") as f:
        json.dump(dataclasses.asdict(runway), f)


def last_runway(lat, lon, hdg):
    """(runway, m along it, m right of its centreline) if we stand on the runway we used last, looking along it; else None."""
    try:
        with open(LAST_RUNWAY) as f:
            runway = Runway(**json.load(f))
    except (OSError, ValueError, TypeError):
        return None
    a, k = math.radians(runway.heading), 111320 * math.cos(math.radians(runway.lat))
    n, e = (lat - runway.lat) * 111132, (lon - runway.lon) * k
    along, right = n * math.cos(a) + e * math.sin(a), e * math.cos(a) - n * math.sin(a)
    if abs(right) < 20 and -50 < along < runway.length and abs(wrap(runway.heading - hdg)) < 20:
        return runway, along, right
    return None


def at_the_start(sim, info):
    """Do we stand at the start of a runway of the airport the game's plan begins at? find_runway then uses it."""
    try:
        airport = sim.airport(game_plan.read_plan(game_plan.newest_plan()).departure)
    except game_plan.NoPlan:
        return False
    runway = airport and game_plan.standing_at(airport, info["lat"], info["lon"], info["hdg"])
    if runway:
        print("standing at the very start of the runway")
        remember(runway)
    return bool(runway)


def find_runway(radio, state):
    """The runway under us, from the game."""
    end = time.monotonic() + 3
    while radio.poll() is None and time.monotonic() < end:
        radio.sim.poll()
        time.sleep(0.02)
    v, runway = radio.values, runway_from(radio.values)
    if runway and abs(v["rw_x"]) < v["rw_width"] and abs(wrap(runway.heading - state.hdg)) < 20:
        print(f"runway {v['takeoff_rw']}, {v['rw_hdg']:.1f} true, {v['rw_len']:.0f} m; "
              f"we are {v['rw_x']:+.1f} m from its centreline")
        remember(runway)
        return runway
    last = last_runway(state.lat, state.lon, state.hdg)     # after a landing the game no longer names the runway we stand on
    if last and last[1] < last[0].length - 1000:
        runway, along, right = last
        print(f"still on the runway we used last, {runway.length:.0f} m; we are {along:.0f} m along it and {right:+.1f} m from its centreline")
        return runway
    print("warning: the game names no runway here; using the aircraft's own heading as the runway")
    return None


def with_lights(sim, runway):
    """The same runway with its PAPI, if the game's plan names the airport and it has one."""
    try:
        plan = game_plan.read_plan(game_plan.newest_plan())
    except game_plan.NoPlan:
        return runway
    for code in dict.fromkeys((plan.departure, plan.destination)) if runway else ():
        airport = sim.airport(code) or sim.airport(code)
        if airport and game_plan.distance(runway.lat, runway.lon, airport["lat"], airport["lon"]) < 6000:
            runway.papi = game_plan.papi_of(airport, runway)
            if runway.papi:
                print(f"PAPI lights {runway.papi[0]:.0f} m along the runway, {runway.papi[1]:.1f} degrees")
            break
    return runway


def can_come_back(pilot):
    """Before a take-off for a circuit: the runway must do for the landing too."""
    if pilot.m.runway and not pilot.m.destination:
        why = pilot.why_not(pilot.m.runway)
        if why:
            raise Handover(f"not taking off: {why}. --force flies anyway")


def runway_course(sim, info):
    """Of the runway that the game has us take off from, degrees true. None if that is not known."""
    try:
        code, airport, ground, _ = map_here(sim, info["lat"], info["lon"])
        name = taxi.planned_runway(sim.saved_state(), code)
        return name and taxi.take_off_end(airport, ground, name)[1][2]
    except (taxi.NoWay, AttributeError, TypeError):
        return None


def wait_for_clearance(sim, radio, pilot, lock, career_round=None):
    said = False
    while not radio.may_take_off():
        if not said:
            print("holding: waiting for ATC to clear us for take-off")
            said = True
        if lock and lock.wants_out:
            raise Handover("Ctrl+Alt+Q")
        sim.poll()
        radio.step(pilot, time.monotonic())
        mind_the_steps(radio, career_round)
        time.sleep(0.1)


def ask_for_taxi(sim, radio, pilot, lock, code, want=ASK_PARKING, patience=100.0, still=None):
    """Ask ATC for the way; with it the game shows its blue arrows. True if ATC gave it."""
    where = "parking" if want is ASK_PARKING else "the runway"
    if radio.career:            # there only the Mission Steps ask
        print("listening for ATC's way to", where)
        patience = min(patience, 40.0)
    else:
        print("asking ATC for the way to", where)
    radio.ground = sim.stations(code, 5) or sim.stations(code, 6)
    radio.taxi_given = False
    if want is not ASK_PARKING:
        radio.leaving = want
    radio.want_taxi, given, again, end = want, None, False, time.monotonic() + patience
    while time.monotonic() < end:
        if lock and lock.wants_out:
            raise Handover("Ctrl+Alt+Q")
        sim.poll()
        if still:
            still()
        radio.step(pilot, time.monotonic())
        if radio.taxi_given:
            given = given or time.monotonic()
            if time.monotonic() - given > 12.0:         # time to acknowledge it
                if again or want is ASK_PARKING or not any(want.search(text) for text in (radio.menu or {}).values()):
                    break
                print("  ATC still waits for our request; asking once more")
                again, given, radio.taxi_given, end = True, None, False, time.monotonic() + patience
        time.sleep(0.1)
    radio.want_taxi = None
    return radio.taxi_given or again


def map_here(sim, lat, lon):
    """(code, airport, Ground, things) of the airport we are at. Raises taxi.NoWay."""
    try:
        plan = game_plan.read_plan(game_plan.newest_plan())
        codes = (plan.destination, plan.departure)
    except game_plan.NoPlan:
        codes = ()
    for code in codes:
        airport = sim.airport(code) or sim.airport(code)        # the game sometimes leaves a question unanswered
        if airport and game_plan.distance(lat, lon, airport["lat"], airport["lon"]) < 6000:
            break
    else:
        raise taxi.NoWay("the game's flight plan does not name the airport we are at")
    roads = sim.taxiways(code) or sim.taxiways(code)
    if not roads:
        raise taxi.NoWay(f"the game has no taxiway map of {code}")
    ground = taxi.ground_from(airport, roads)
    ground.enough = getattr(sim, "enough_runway", ground.enough)
    sim.around.clear()
    sim.look_around(5000)
    end = time.monotonic() + 3
    while len(sim.around) < 2:
        if time.monotonic() > end:
            raise taxi.NoWay("the game does not tell which parking spots are taken")
        sim.poll()
        time.sleep(0.02)
    return code, airport, ground, taxi.things_around(ground, sim.around, lat, lon)


def way_off_runway(ground, saved, code, lat, lon, hdg, span, things):
    """(Spot, points, (Spot, points)): to behind the hold line, where we call ATC, and on to parking from there.
    None if we are not on a runway, or there is no such way."""
    here, half = ground.xy(lat, lon), span / 2
    runway = next((r for r in ground.runways if taxi.in_strip(here, r, 5.0)), None)
    if not runway:
        return None
    wanted, ways = taxi.planned_spot(saved, code), []

    def to_parking(p, course):
        for find in (taxi.plan, taxi.plan_behind):
            for only in ([wanted] if wanted else []) + [None]:
                try:
                    return find(ground, *ground.latlon(p), course, span, things, only=only)
                except taxi.NoWay:
                    pass
        return None

    route = taxi.game_route(saved, code, ground)
    if route:
        try:
            way, spot = taxi.join(route[0], here, hdg, things, half, ground.runways), route[1]
            if spot.kind == taxi.EXIT:      # it ends on the line; go on a little, or our tail stays on the runway
                rest = to_parking(way[-1], taxi.bearing(way[-2], way[-1]))
                way, spot = (way + rest[0][1:], rest[1]) if rest else (way, None)
            if spot:
                ways.append((way, spot, "following the game's own taxi route off the runway"))
        except taxi.NoWay as e:
            print(f"  {e}; looking for another")
    own = to_parking(here, hdg)
    if own:
        ways.append((*own, "leaving the runway by the next taxiway"))
    for way, spot, text in ways:
        try:
            first, rest = taxi.off_runway(ground, way, runway)
        except taxi.NoWay as e:
            print(f"  {e}")
            continue
        print(text)
        return taxi.Spot(*first[-1], taxi.EXIT, 0.0, 0.0, "behind the hold line"), first, (spot, rest)
    if own:         # the stands are right behind the line (Changnyeong): all the way to ours
        print("leaving the runway, straight to parking")
        return own[1], own[0], None
    try:
        way, spot = taxi.just_off(ground, lat, lon, hdg, span, things)
    except taxi.NoWay as e:
        print(f"  {e}")
        return None
    print("no stand here will do: only off the runway")
    ground.no_cars = True
    return spot, way, None


def way_to_parking(sim, lat, lon, hdg, span, ask=None, leave=False, onward=None):
    """(Ground, Spot, points, onward) from here, on the map of the airport we are at. Raises taxi.NoWay.
    leave: first only off the runway, to call ATC from behind the hold line. Then `onward` is the way we found
    from there; give it back with the next call, for the case that ATC and the game show none."""
    code, _, ground, things = map_here(sim, lat, lon)
    saved = sim.saved_state()
    if leave and ask:
        off = way_off_runway(ground, saved, code, lat, lon, hdg, span, things)
        if off:
            return ground, *off
    route = taxi.game_route(saved, code, ground)        # the blue arrows
    if route and route[1].kind == taxi.EXIT and not leave:
        route = None
    if not route and ask and ask(code):
        route = taxi.game_route(sim.saved_state(), code, ground)
    if route:
        try:
            way = taxi.join(route[0], ground.xy(lat, lon), hdg, things, span / 2, ground.runways)
            print("following the game's own taxi route")
            return ground, route[1], way, None
        except taxi.NoWay as e:
            print(f"  {e}; looking for another")
    if onward and not any(math.dist((t.x, t.y), (onward[0].x, onward[0].y)) < t.reach + span / 2 + 1.0 for t in things):
        print(f"the game gives no taxi route; going on to {onward[0].name}")
        return ground, *onward, None
    wanted = taxi.planned_spot(saved, code)
    if wanted:
        try:
            way, spot = taxi.plan(ground, lat, lon, hdg, span, things, only=wanted)
            print(f"the game gives no taxi route; going to {wanted}, as planned")
            return ground, spot, way, None
        except taxi.NoWay:
            print(f"  {wanted}, as planned, is taken or cannot be reached")
    print("the game gives no taxi route; choosing a free spot on this side of the runways")
    try:
        way, spot = taxi.plan(ground, lat, lon, hdg, span, things)
    except taxi.NoWay as e:
        try:
            way, spot = taxi.plan_behind(ground, lat, lon, hdg, span, things)
        except taxi.NoWay:
            raise e
    return ground, spot, way, None


WIND = {"direction": ("AMBIENT WIND DIRECTION", "degrees"), "speed": ("AMBIENT WIND VELOCITY", "knots")}


def read_wind(sim):
    did, end = sim.subscribe(WIND), time.monotonic() + 2
    while time.monotonic() < end:
        sim.poll()
        wind = sim.read(did)[1]
        if wind:
            return wind["direction"], wind["speed"]
        time.sleep(0.02)
    return 0.0, 0.0


PROP_ICE = "DEICE_AIRFRAME_1", "DEICE_PROPELLER_1", "DEICE_WINDSHIELD_1", "DEICE_WINDSHIELD_2"
ON_GRASS = 1.3         # the take-off run on grass against a hard runway: dry grass 1.2, wet 1.3, as pilots reckon


def with_tailwind(ground, runway, wind, airport=None, lift_off=80.0):
    """The take-off run grows with the wind from behind, and on grass: then want more of the runway ahead, all of it at most."""
    tail = -wind[1] * math.cos(math.radians(wind[0] - runway[2]))
    soft = any(r.get("soft") and abs(r["length"] - runway[3]) < 1.0 and abs((r["heading"] - runway[2] + 90) % 180 - 90) < 2.0
               for r in (airport or {}).get("runways", ()))
    want = ground.enough * (1.0 + max(tail, 0.0) / lift_off) ** 2 * (ON_GRASS if soft else 1.0)
    ground.enough = max(ground.enough, min(want, runway[3] - 90.0))


def way_to_runway(sim, radio, lat, lon, hdg, span, ask=None):
    """(Ground, runway, points to its hold line) from a parking spot. Raises taxi.NoWay."""
    code, airport, ground, things = map_here(sim, lat, lon)
    radio.departure = sim.stations(code, 6)
    given = ask and ask(code)
    name = (radio.poll() or {}).get("takeoff_rw") if given else None
    if name in (None, "", "None"):
        name = taxi.planned_runway(sim.saved_state(), code)
    wind = read_wind(sim)
    name, runway = taxi.take_off_end(airport, ground, name, wind)
    with_tailwind(ground, runway, wind, airport)
    here = ground.xy(lat, lon)
    route = taxi.game_way_out(sim.saved_state(), code, ground) if ask else None
    if route:
        if taxi.along(route[-1], runway)[0] > runway[3] / 2:        # it leads to the other end
            x, y, course, length, width = runway
            name, runway = "at its other end", (x, y, (course + 180.0) % 360.0, length, width)
        try:
            way = taxi.until_hold(ground, taxi.join(route, here, hdg, things, span / 2, ground=ground), runway, span=span)
            print(f"following the game's own taxi route to runway {name}")
            return ground, runway, way
        except taxi.NoWay as e:
            print(f"  {e}; looking for another")
    print(f"the game gives no taxi route; finding our own to runway {name}")
    way = way_past_cars(ground, here, hdg, span, runway, things, anywhere=False)
    return ground, runway, taxi.until_hold(ground, way, runway, span=span)


def passes(thing):
    return thing.car and thing.speed > 1.0


def way_past_cars(ground, here, hdg, span, runway, things, anywhere=True):
    """taxi.way_out(). If only driving service cars are in the way, as if they were not there: in the game they are decoration
    (at Aligarh two were at our nose and tail at the hold line, and the bot gave up)."""
    try:
        return taxi.way_out(ground, here, hdg, span, runway, things, anywhere)
    except taxi.NoWay:
        if not any(passes(t) for t in things):
            raise
    way = taxi.way_out(ground, here, hdg, span, runway, [t for t in things if not passes(t)], anywhere)
    print("  only service cars that drive are in the way: not counting them")
    ground.no_cars = True
    return way


def make_room(sim, cockpit, radio, lock, state):
    """Parked nose in, with no room to turn round: get pushed back. Returns where we stand then, and
    the finished drive if we already stand at the hold line."""
    pushes, end = 0, time.monotonic() + 60.0
    while True:
        code, airport, ground, things = map_here(sim, state.lat, state.lon)
        wind = read_wind(sim)
        runway = taxi.take_off_end(airport, ground, taxi.planned_runway(sim.saved_state(), code), wind)[1]
        with_tailwind(ground, runway, wind, airport)
        metres = taxi.push_distance(ground, ground.xy(state.lat, state.lon), state.hdg, cockpit.info["span"], runway, things)
        if metres is None and taxi.push_distance(ground, ground.xy(state.lat, state.lon), state.hdg, cockpit.info["span"], runway,
                                                 [t for t in things if not passes(t)]) == 0:
            metres = 0
        if metres == 0:
            here = ground.xy(state.lat, state.lon)
            try:
                taxi.until_hold(ground, way_past_cars(ground, here, state.hdg, cockpit.info["span"], runway, things,
                                                      anywhere=False), runway, span=cockpit.info["span"])
            except taxi.AtRunway:
                radio.departure, radio.ground = sim.stations(code, 6), sim.stations(code, 5)
                done = taxi.Taxi(ground, [here, (here[0] + 1.0, here[1])], taxi.Spot(*here, taxi.HOLD, 0.0, 0.0, ""), cockpit.info["span"])
                done.runway, done.result = runway, taxi.ARRIVED[taxi.HOLD]
                return state, done
            return state, None
        if time.monotonic() > end:
            return state, None
        if metres and pushes < 3:       # None: perhaps a car is only passing behind us
            pushes += 1
            if cockpit.push_back(metres, lock):
                pushes = 3
            else:
                print("  the tug did not do all of it")
            end = time.monotonic() + 60.0
        if lock and lock.wants_out:
            raise Handover("Ctrl+Alt+Q")
        time.sleep(3.0)             # let the tug drive away
        state = cockpit.sample(10) or state


def taxi_out(sim, cockpit, pilot, radio, lock, talk, state):
    """Drives from the parking spot to the runway's hold line. None if there is no way."""
    radio.taxiing = True
    want = ASK_OUT if pilot.m.destination else ASK_PATTERN
    try:
        state, ready = make_room(sim, cockpit, radio, lock, state)
        if ready:
            return ready
        ground, runway, way = way_to_runway(
            sim, radio, state.lat, state.lon, state.hdg, cockpit.info["span"],
            (lambda code: ask_for_taxi(sim, radio, pilot, lock, code, want)) if talk else None)
    except taxi.NoWay as e:
        print("staying here:", e)
        return None
    driver = taxi.Taxi(ground, way, taxi.Spot(*way[-1], taxi.HOLD, 0.0, 0.0, "the hold line"), cockpit.info["span"])
    driver.runway, radio.hold = runway, False
    print(f"driving to the hold line, {len(driver.way)} m")
    cockpit.release_brake()
    return driver


def next_step_out(sim, cockpit, pilot, radio, lock, talk, state, done, career_round=None):
    """After the drive `done`: at the hold line, get cleared and line up; lined up, let the pilot take off."""
    cockpit.parking_brake(1)
    if done.spot.kind == taxi.HOLD and done.result == taxi.ARRIVED[taxi.HOLD]:
        radio.taxiing = False
        if talk:
            wait_for_clearance(sim, radio, pilot, lock, career_round)
        sim.look_around(5000)
        things = taxi.things_around(done.ground, sim.around, state.lat, state.lon)
        try:
            way = way_past_cars(done.ground, done.ground.xy(state.lat, state.lon), state.hdg, cockpit.info["span"],
                               done.runway, things)
        except taxi.NoWay as e:
            print("staying here:", e)
            return None
        driver = taxi.Taxi(done.ground, way, taxi.Spot(*way[-1], taxi.LINEUP, 0.0, 0.0, "the runway"), cockpit.info["span"])
        driver.runway = done.runway
        print(f"lining up on the runway, {len(driver.way)} m")
    elif done.result == taxi.ARRIVED[taxi.LINEUP]:
        pilot.m.runway = with_lights(sim, find_runway(radio, state))
        can_come_back(pilot)
        cockpit.control_check()
        driver = pilot
    else:
        print("staying here:", done.result)
        return None
    cockpit.parking_brake(0)
    return driver


def fly(sim, cockpit, pilot, radio, lock=None, talk=True, park=False, only_park=False, learner=None, career_round=None):
    state = cockpit.sample(10)
    if state is None:
        raise Handover("the simulator is paused")
    if state.on_ground and not cockpit.info.get("running", 1):
        cockpit.start_up()
        state = cockpit.sample(10) or state
    cockpit.prepare(state.on_ground)
    out_first = state.on_ground and not only_park and not cockpit.info.get("on_runway", 1)      # parked: taxi out
    if out_first:
        cockpit.power_up()
        state = cockpit.sample(10) or state
    if state.on_ground and only_park:
        if state.ias > 30:
            raise Handover("still rolling fast; stop first")
        cockpit.after_landing()
    elif state.on_ground:
        if state.ias > 30:
            raise Handover("already rolling; stop on the runway first")
        if not out_first:
            pilot.m.runway = with_lights(sim, find_runway(radio, state))
            can_come_back(pilot)
            cockpit.control_check()
    else:       # take over the power where it is
        if career_round and career_round.skipped and pilot.m.cruise_alt:      # from here on only down
            # ... but not below the circuit: at Stara Ves the skip ended 1,700 ft over the field, lower than the hills around it.
            circuit = pilot.m.destination.alt + pilot.m.arrive_at if pilot.m.destination else 0.0
            pilot.m.cruise_alt = min(pilot.m.cruise_alt, max(circuit, 100.0 * round(state.alt / 100.0)))
        pilot.take_over(cockpit.power())
    os.makedirs("logs", exist_ok=True)
    path, skip = os.path.join("logs", time.strftime("flight-%Y%m%d-%H%M%S.csv")), SkipKey()
    if talk:
        radio.notes = open(path[:-4] + "-radio.txt", "w", encoding="utf-8")
    if state.on_ground and not only_park and not out_first:
        if talk:
            wait_for_clearance(sim, radio, pilot, lock, career_round)
        cockpit.release_brake()
        state = cockpit.sample() or state
    print("bot has control; log in", path)
    with open(path, "w", newline="") as f:
        out = csv.writer(f)
        columns = ["alt", "agl", "pitch", "bank", "hdg", "ias", "vs", "torque", "lat", "lon"]
        extras = ["elevator", "aileron", "trim_position", "throttle"]
        controls = ["elevator", "aileron", "rudder", "throttle", "brake", "flaps", "trim"]
        out.writerow(["t", "phase"] + columns + controls + ["elevator_read", "aileron_read", "trim_read", "throttle_read", "elevator_grip", "aileron_grip", "autopilot"])
        last, shown, looked, onward, detours, ends = state, 0.0, 0.0, None, 0, 0
        driver = None if only_park or out_first else pilot      # first the pilot, then the drive to parking
        if out_first:
            driver = taxi_out(sim, cockpit, pilot, radio, lock, talk, state)
            if driver is None:
                return 1
        while True:
            if driver is None or driver.result:
                if driver:
                    print("drive over:" if driver is not pilot else "flight over:", driver.result)
                    if career_round and driver is pilot and driver.result == "landed and stopped":
                        career_round.landed = True
                    if driver is pilot and driver.result == "landed and stopped" and pilot.m.destination:
                        remember(pilot.m.destination)
                    if learner and driver is pilot and driver.result == "landed and stopped":
                        learner.finish(getattr(pilot, "touchdown", None))
                        learner = None
                    if driver is not pilot and driver.result.startswith("parked"):
                        cockpit.shut_down()
                if out_first and driver.result == "something is in the way" and detours < 3:
                    detours += 1
                    print("looking for another way")
                    around = taxi_out(sim, cockpit, pilot, radio, lock, talk, state)
                    end = time.monotonic() + (0 if around else 60)
                    while time.monotonic() < end:       # none yet; it may still drive away
                        cockpit.sample()
                        if lock and lock.wants_out:
                            raise Handover("Ctrl+Alt+Q")
                        time.sleep(0.1)
                    driver, last = around or driver, cockpit.sample() or state
                    state = last
                    continue
                if out_first:
                    driver = next_step_out(sim, cockpit, pilot, radio, lock, talk, state, driver, career_round)
                    if driver is None:
                        return 1
                    out_first, last = driver is not pilot, cockpit.sample() or state
                    state = last
                    continue
                left = (driver not in (None, pilot) and driver.result == "clear of the runway"
                        or driver is None and career_round and only_park and not cockpit.info.get("on_runway", 1))
                if left and career_round and talk and radio.steps and radio.reader:
                    if career.to_the_end(sim, radio.reader, radio.steps, skip, ShutdownKey(), cockpit.hold_still, calm=cockpit.out_of_the_wind):
                        return 0
                if not left and (driver not in (None, pilot) or (driver and not (park and driver.result == "landed and stopped"))):
                    break
                radio.arrived = True
                try:
                    ask, before = (lambda code: ask_for_taxi(sim, radio, pilot, lock, code, still=cockpit.hold_still)) if talk else None, state
                    ground, spot, way, onward = way_to_parking(sim, state.lat, state.lon, state.hdg, cockpit.info["span"], ask,
                                                               leave=not left, onward=onward)
                    state = cockpit.sample() or state
                    if math.dist(ground.xy(state.lat, state.lon), ground.xy(before.lat, before.lon)) > 3.0:
                        print("  we have moved meanwhile: finding the way again")
                        ground, spot, way, onward = way_to_parking(sim, state.lat, state.lon, state.hdg, cockpit.info["span"], None,
                                                                   leave=not left, onward=onward)
                except taxi.NoWay as e:
                    print("staying here:", e)
                    break
                driver = taxi.Taxi(ground, way, spot, cockpit.info["span"])
                radio.hold, last = False, state
                print(f"driving to {spot.name}, {len(driver.way)} m")
                cockpit.release_brake()
            if driver is not pilot:
                driver.hold = radio.hold
                driver.things = taxi.things_around(driver.ground, sim.around, state.lat, state.lon, math.hypot(state.ve, state.vn))
                if driver.ground.no_cars:
                    # Not even those that seem to drive: at Aligarh two stood still and the game gave them 20 kt for minutes.
                    driver.things = [t for t in driver.things if not t.car]
                if time.monotonic() - looked > 1.0:
                    looked = time.monotonic()
                    sim.look_around(6000)
            c = driver.update(state)
            dt = clamp(state.t - last.t, 0.0, 0.2)
            driver.on_autopilot = cockpit.apply(c, dt, state)
            if learner and driver is pilot:
                raw = cockpit.raw
                learner.watch(state, raw["elevator"], raw["aileron"], raw["trim_position"], (state.n1 if cockpit.jet else raw["throttle"]) / 100.0,
                              by_hand=not driver.on_autopilot and raw["autopilot"] < 0.5)
            if pilot.on_autopilot:
                pilot.follow_through(cockpit.raw["elevator"], cockpit.raw["aileron"])
            if talk:
                if radio.steps:
                    radio.steps.low = driver is pilot and state.agl < 150.0 and pilot.phase in ("FINAL", "FLARE", "ROLLOUT")
                radio.step(pilot, time.monotonic())
            if career_round and talk:
                if driver is pilot and radio.steps and radio.steps.cleared and time.monotonic() > radio.steps.cleared + 8.0 and pilot.on_autopilot:
                    radio.steps.cleared = None
                    if not career_round.skipped:
                        follow_clearance(sim, pilot, state)
                if driver is pilot:
                    career_round.watch(state, pilot, radio.steps, skip, time.monotonic())
                mind_the_steps(radio, career_round, flying=not state.on_ground)
                if driver is not pilot and not out_first and radio.steps and radio.reader and ends < 3 and (radio.steps.shutdown or radio.steps.skip == "shutdown"):
                    ends += 1           # it may be offered only on the way to the stand: every metre less to drive is one less to crash on
                    if career.to_the_end(sim, radio.reader, radio.steps, skip, ShutdownKey(), cockpit.hold_still, calm=cockpit.out_of_the_wind):
                        return 0
                    cockpit.release_brake()
                    last = state = cockpit.sample() or state
            if lock and lock.wants_out:
                raise Handover("Ctrl+Alt+Q")
            if not driver.on_autopilot:
                cockpit.check_for_human(dt)
            if cockpit.raw["crashed"] > 0:
                if career_round and career_round.crashes < 2 and put_back(cockpit):
                    career_round.crashes += 1
                    raise career.Again("the aircraft has crashed, and the game has put it back: flying on")
                raise Handover("the aircraft has crashed")
            out.writerow([f"{state.t:.2f}", driver.phase] + [f"{getattr(state, k):.5g}" if k not in ("lat", "lon")
                         else f"{getattr(state, k):.6f}" for k in columns]
                         + [f"{getattr(c, k):.4g}" for k in controls]
                         + [f"{cockpit.raw[k]:.3f}" for k in extras]
                         + [f"{x.grip:.2f}" for x in (cockpit.elevator, cockpit.aileron)]
                         + [int(pilot.on_autopilot)])
            if state.t - shown > 10:
                shown = state.t
                if driver is not pilot:
                    print(f"          {len(driver.way) - driver.i:5d} m to go  speed {math.hypot(state.ve, state.vn) / 0.5144:4.1f} kt  "
                          f"hdg {state.hdg:03.0f}  off the line {driver.off:.1f} m")
                else:
                    print(f"          alt {state.alt:6.0f} ft  agl {state.agl:5.0f}  speed {state.ias:4.0f} kt  "
                          f"hdg {state.hdg:03.0f}  vs {state.vs:+5.0f}  bank {state.bank:+3.0f}  "
                          f"power {100 * c.throttle:3.0f}%")
            last = state
            fresh = cockpit.sample()
            while fresh is None:            # paused: wait, holding everything
                if career_round and radio.reader and career.failed(radio.reader.latest):
                    raise career.Failed(career.failed(radio.reader.latest))
                fresh = cockpit.sample()
            state = fresh
    return 0


if __name__ == "__main__":
    sys.exit(main())
