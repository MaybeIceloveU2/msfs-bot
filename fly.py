"""Let the bot fly the aircraft you are sitting in, in Microsoft Flight Simulator 2024.

    python fly.py                       take off, fly a circuit, land on the same runway
    python fly.py --mission             fly the route planned in the game, and land there
    python fly.py --park                already landed: follow the game's blue arrows to parking
    python fly.py --dry-run             show the aircraft and the speeds; touch nothing
    python fly.py --waypoint 13.95,100.70 --waypoint 14.00,100.62 --cruise-alt 3000

While the bot flies, the keyboard and the stick do not reach the aircraft (--no-lock to change that).
To take over: Ctrl+C in this window, or Ctrl+Alt+Q in the game.
"""
import argparse
import csv
import dataclasses
import json
import math
import os
import sys
import time

import mission as game_plan
import taxi
from atc import Radio, Runway, runway_from
from autopilot import Autopilot
from inputs import KeyboardLock, RadioKey
from pilot import Aircraft, Mission, Pilot, State, clamp, wrap
from screen import Reader
from simconnect import SimConnect, SimConnectError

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

PISTON, TURBOPROP = 0, 5
LAST_RUNWAY = os.path.join("logs", "last-runway.json")      # where we took off, for --land


class Handover(Exception):
    """The bot must let go of the controls."""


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
        self.autopilot = Autopilot(sim) if autopilot else None
        self.engines = max(1, int(info["engines"]))
        self.raw = {}
        self._sent = {}
        self._flap_time = self._gear_time = 0.0
        self._fight = 0.0
        self.elevator, self.aileron = Surface(), Surface()
        self.idle = 0.0         # lever position for idle, percent

    def sample(self, timeout=3.0):
        """Wait for a sample with newer simulation time; None while paused."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.sim.poll()
            if self.sim.quit:
                raise Handover("the simulator closed")
            _, raw = self.sim.read(self.data)
            if raw and raw["t"] < self.raw.get("t", 0.0) - 1.0:
                raise Handover("the flight was restarted")
            if raw and raw["t"] > self.raw.get("t", -1.0) + 0.015:
                self.raw = raw
                return State(t=raw["t"], lat=raw["lat"], lon=raw["lon"], alt=raw["alt"],
                             agl=raw["agl"], pitch=-raw["pitch"], bank=-raw["bank"], hdg=raw["hdg"],
                             ias=raw["ias"], tas=max(raw["tas"], raw["ias"]), vs=60.0 * raw["climb"],
                             ve=raw["ve"], vn=raw["vn"], on_ground=raw["on_ground"] > 0.5,
                             flaps=round(raw["flaps"]), torque=raw["torque"])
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
        flat = ground_idle and self.raw["on_ground"] > 0.5 and value <= 0.0
        lever = 0.0 if flat else self.idle + (100.0 - self.idle) * value
        for n in range(1, self.engines + 1):
            self._set(f"GENERAL ENG THROTTLE LEVER POSITION:{n}", "percent", lever, step=0.1)

    def power(self):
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
        if c.lever is None:
            self.throttle(c.throttle, c.ground_idle)
        else:
            for n in range(1, self.engines + 1):
                self._set(f"GENERAL ENG THROTTLE LEVER POSITION:{n}", "percent", c.lever, step=0.1)
        self.brakes(c.brake)
        if c.trim and not auto:
            self.sim.event("ELEV_TRIM_UP" if c.trim > 0 else "ELEV_TRIM_DN")
        now = time.monotonic()
        flaps = round(self.raw["flaps"])
        if flaps != c.flaps and now - self._flap_time > 1.0:
            self.sim.event("FLAPS_INCR" if c.flaps > flaps else "FLAPS_DECR")
            self._flap_time = now
        if self.info["retractable"] and (self.raw["gear"] > 0.5) != c.gear_down and now - self._gear_time > 1.0:
            self.sim.event("GEAR_DOWN" if c.gear_down else "GEAR_UP")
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

    def release_brake(self):
        if self.raw["parking"] > 0.5:
            self.sim.event("PARKING_BRAKE_SET", 0)

    def prepare(self, on_ground):
        if self.raw["autopilot"] > 0.5 and (on_ground or not self.autopilot):
            self.sim.event("AUTOPILOT_OFF")
        for n in range(1, self.engines + 1):
            self.sim.set(f"GENERAL ENG PROPELLER LEVER POSITION:{n}", "percent", 100.0)
            if self.info["engine_type"] == PISTON:
                self.sim.set(f"GENERAL ENG MIXTURE LEVER POSITION:{n}", "percent", 100.0)
        if self.info["engine_type"] == TURBOPROP:
            # Below flight idle a turboprop lever flattens the propeller into a brake. The game parks the
            # lever at flight idle (15% in the Caravan), so never go under that.
            lever = self.raw["throttle"]
            self.idle = lever if on_ground and 1.0 < lever < 30.0 else 15.0

    def shut_down(self, patience=10.0):
        """Parked: brake on, then the engine off. True if it really stopped burning."""
        self.throttle(0.0, ground_idle=True)
        self.sim.event("PARKING_BRAKE_SET", 1)
        burning = self.sim.subscribe({"burning": ("GENERAL ENG COMBUSTION:1", "bool")})
        self.sim.event("ENGINE_AUTO_SHUTDOWN")
        end = time.monotonic() + patience
        while time.monotonic() < end:
            self.sim.poll()
            time.sleep(0.1)
            values = self.sim.read(burning)[1]
            if values and values["burning"] < 0.5:
                print("engine off")
                return True
        print("the engine is still running; shut it down yourself")
        return False

    def let_go(self):
        """Leave the aircraft tidy: neutral stick in the air, idle and braked on the ground."""
        if not self.raw:
            return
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
                self.sim.event("PARKING_BRAKE_SET", 1)      # or the idling propeller drags it away
        elif self.raw["agl"] > 100 and self.raw["throttle"] < 60:
            self.throttle(0.6)      # do not hand over an aircraft that is gliding down with the power off


def arguments():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="show the plan; touch no controls")
    p.add_argument("--waypoint", action="append", default=[], metavar="LAT,LON", help="fly over this point (repeatable)")
    p.add_argument("--mission", action="store_true",
                   help="fly the route planned in the game and land at its destination (also from the air)")
    p.add_argument("--land", action="store_true",
                   help="started in the air: go back to the runway of the last take-off and land")
    p.add_argument("--park", action="store_true", help="on the ground: no flight, only drive to parking")
    p.add_argument("--stay", action="store_true", help="stop on the runway after landing, do not drive to parking")
    p.add_argument("--cruise-alt", type=float, default=0.0, metavar="FT", help="altitude for the waypoints, feet MSL")
    p.add_argument("--pattern-height", type=float, default=1000.0, metavar="FT", help="circuit height above the field")
    p.add_argument("--right", action="store_true", help="right-hand circuit (default is left)")
    p.add_argument("--aim", type=float, default=200.0, metavar="M",
                   help="touchdown point, metres ahead of the start, if the game does not tell")
    p.add_argument("--no-lock", action="store_true", help="let your stick and keyboard through; moving the stick takes over")
    p.add_argument("--no-autopilot", action="store_true", help="fly by hand all the way, without the aircraft's autopilot")
    p.add_argument("--no-atc", action="store_true", help="do not listen to or answer ATC")
    p.add_argument("--rotate", type=float, default=0.0, metavar="KT")
    p.add_argument("--climb", type=float, default=0.0, metavar="KT")
    p.add_argument("--approach", type=float, default=0.0, metavar="KT")
    p.add_argument("--pitch-gain", type=float, default=1.0, help="lower it if the nose bobs, raise it if it is lazy")
    p.add_argument("--roll-gain", type=float, default=1.0, help="the same for the wings")
    p.add_argument("--force", action="store_true", help="fly even if the aircraft type is not supported")
    a = p.parse_args()
    try:
        a.waypoint = [tuple(float(v) for v in w.split(",")) for w in a.waypoint]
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
    if not info["running"]:
        hard.append("the engine is not running; start on a runway, or start it yourself first")
    if info["vs0"] < 20 or info["vs1"] < 20:
        hard.append("this aircraft gives no stall speeds")
    if info["engine_type"] not in (PISTON, TURBOPROP):
        soft.append("only propeller aeroplanes are supported")
    if info["tail_dragger"] and info["on_ground"] and not args.park:
        soft.append("tailwheel take-offs are not supported")
    if info["on_ground"] and not info["on_runway"] and not args.park:
        soft.append("the aircraft is not on a runway; the bot takes off straight ahead")
    return hard, soft


def main():
    args = arguments()
    try:
        sim = SimConnect()
    except SimConnectError as e:
        print("error:", e)
        return 2
    cockpit = lock = reader = None
    code = 1
    try:
        print("connected to", sim.app)
        info = read_info(sim)
        aircraft = Aircraft(vs0=info["vs0"], vs1=info["vs1"], rotate=args.rotate, climb=args.climb,
                            approach=args.approach, flap_notches=int(info["notches"]),
                            turboprop=info["engine_type"] == TURBOPROP,
                            pitch_gain=args.pitch_gain, roll_gain=args.roll_gain)
        print(f"{info['title']}: rotate {aircraft.rotate:.0f}, climb {aircraft.climb:.0f}, "
              f"circuit {aircraft.pattern:.0f}, approach {aircraft.approach:.0f} kt")
        hard, soft = objections(info, args)
        for text in hard + soft:
            print("cannot fly:" if text in hard or not args.force else "warning:", text)
        if hard or (soft and not args.force):
            return 1
        if args.park and not info["on_ground"]:
            print("cannot fly: --park is for an aircraft on the ground")
            return 1
        mission = Mission(pattern_height=args.pattern_height, aim=args.aim, right_pattern=args.right,
                          waypoints=args.waypoint, cruise_alt=args.cruise_alt)
        if args.mission:
            try:
                plan, name, mission.destination = game_plan.load(sim, info["lat"], info["lon"], info["on_ground"])
            except game_plan.NoPlan as e:
                print("cannot fly:", e)
                return 1
            mission.waypoints = mission.waypoints or plan.points
            mission.cruise_alt = mission.cruise_alt or plan.cruise_alt
            mission.land = True
            print(f"mission: {plan.departure} to {plan.destination} runway {name}, {len(mission.waypoints)} points between, "
                  f"{game_plan.distance(info['lat'], info['lon'], mission.destination.lat, mission.destination.lon) / 1000:.0f} km")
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
        if args.dry_run and args.park:
            _, spot, way = way_to_parking(sim, info["lat"], info["lon"], info["hdg"], info["span"])
            print(f"way to {spot.name}: {len(taxi.smooth(way))} m")
        if args.dry_run:
            print("ready; run again without --dry-run to fly")
            return 0
        cockpit = Cockpit(sim, info, locked=not args.no_lock, autopilot=not args.no_autopilot)
        if not args.no_atc:
            reader = Reader(every=0.6)
        radio = Radio(sim, reader, RadioKey())
        if args.mission:
            mhz = sim.tower(plan.destination)
            radio.tower = mhz and (mhz, mission.destination.lat, mission.destination.lon)
        if not args.no_lock:
            lock = KeyboardLock()
            print("keyboard and stick are locked out of the aircraft; Ctrl+Alt+Q in the game to take over"
                  if lock.active else "warning: Windows refused the keyboard lock")
        code = fly(sim, cockpit, Pilot(aircraft, mission), radio, lock, talk=not args.no_atc,
                   park=not args.stay, only_park=args.park)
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
            if cockpit and not sim.quit:
                cockpit.let_go()
        except SimConnectError:
            pass
        for text in dict.fromkeys(sim.errors):
            print("simulator complaint:", text)
        sim.close()
    return code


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
        os.makedirs("logs", exist_ok=True)
        with open(LAST_RUNWAY, "w") as f:
            json.dump(dataclasses.asdict(runway), f)
        return runway
    print("warning: the game names no runway here; using the aircraft's own heading as the runway")
    return None


def wait_for_clearance(sim, radio, pilot, lock):
    said = False
    while not radio.may_take_off():
        if not said:
            print("holding: waiting for ATC to clear us for take-off")
            said = True
        if lock and lock.wants_out:
            raise Handover("Ctrl+Alt+Q")
        sim.poll()
        radio.step(pilot, time.monotonic())
        time.sleep(0.1)


def ask_for_taxi(sim, radio, pilot, lock, patience=60.0):
    """Ask ATC for the way to parking; with it the game shows its blue arrows. True if ATC gave it."""
    print("asking ATC for the way to parking")
    radio.want_taxi, given, end = True, None, time.monotonic() + patience
    while time.monotonic() < end:
        if lock and lock.wants_out:
            raise Handover("Ctrl+Alt+Q")
        sim.poll()
        radio.step(pilot, time.monotonic())
        if radio.taxi_given:
            given = given or time.monotonic()
            if time.monotonic() - given > 12.0:         # time to acknowledge it
                break
        time.sleep(0.1)
    radio.want_taxi = False
    return radio.taxi_given


def way_to_parking(sim, lat, lon, hdg, span, ask=None):
    """(Ground, Spot, points) from here, on the map of the airport we are at. Raises taxi.NoWay."""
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
    sim.around.clear()
    sim.look_around(5000)
    end = time.monotonic() + 3
    while len(sim.around) < 2:
        if time.monotonic() > end:
            raise taxi.NoWay("the game does not tell which parking spots are taken")
        sim.poll()
        time.sleep(0.02)
    things = taxi.things_around(ground, sim.around, lat, lon)
    route = taxi.game_route(sim.saved_state(), code, ground)        # the blue arrows
    if not route and ask and ask():
        route = taxi.game_route(sim.saved_state(), code, ground)
    if route:
        try:
            way = taxi.join(route[0], ground.xy(lat, lon), hdg, things, span / 2, ground.runways)
            print("following the game's own taxi route")
            return ground, route[1], way
        except taxi.NoWay as e:
            print(f"  {e}; looking for another")
    print("the game gives no taxi route; choosing a free spot on this side of the runways")
    way, spot = taxi.plan(ground, lat, lon, hdg, span, things)
    return ground, spot, way


def fly(sim, cockpit, pilot, radio, lock=None, talk=True, park=False, only_park=False):
    state = cockpit.sample(10)
    if state is None:
        raise Handover("the simulator is paused")
    cockpit.prepare(state.on_ground)
    if state.on_ground and only_park:
        if state.ias > 30:
            raise Handover("still rolling fast; stop first")
    elif state.on_ground:
        if state.ias > 30:
            raise Handover("already rolling; stop on the runway first")
        pilot.m.runway = find_runway(radio, state)
        cockpit.control_check()
    else:       # take over the power where it is
        pilot.take_over(cockpit.power())
    os.makedirs("logs", exist_ok=True)
    path = os.path.join("logs", time.strftime("flight-%Y%m%d-%H%M%S.csv"))
    if talk:
        radio.notes = open(path[:-4] + "-radio.txt", "w", encoding="utf-8")
    if state.on_ground and not only_park:
        if talk:
            wait_for_clearance(sim, radio, pilot, lock)
        cockpit.release_brake()
        state = cockpit.sample() or state
    print("bot has control; log in", path)
    with open(path, "w", newline="") as f:
        out = csv.writer(f)
        columns = ["alt", "agl", "pitch", "bank", "hdg", "ias", "vs", "torque", "lat", "lon"]
        extras = ["elevator", "aileron", "trim_position", "throttle"]
        controls = ["elevator", "aileron", "rudder", "throttle", "brake", "flaps", "trim"]
        out.writerow(["t", "phase"] + columns + controls + ["elevator_read", "aileron_read", "trim_read", "throttle_read", "elevator_grip", "aileron_grip", "autopilot"])
        last, shown, looked = state, 0.0, 0.0
        driver = None if only_park else pilot       # first the pilot, then the drive to parking
        while True:
            if driver is None or driver.result:
                if driver:
                    print("drive over:" if driver is not pilot else "flight over:", driver.result)
                    if driver is not pilot and driver.result.startswith("parked"):
                        cockpit.shut_down()
                if driver not in (None, pilot) or (driver and not (park and driver.result == "landed and stopped")):
                    break
                radio.arrived = True
                try:
                    ground, spot, way = way_to_parking(
                        sim, state.lat, state.lon, state.hdg, cockpit.info["span"],
                        (lambda: ask_for_taxi(sim, radio, pilot, lock)) if talk else None)
                except taxi.NoWay as e:
                    print("staying here:", e)
                    break
                driver = taxi.Taxi(ground, way, spot, cockpit.info["span"])
                radio.hold, last = False, state
                print(f"driving to {spot.name}, {len(driver.way)} m")
                cockpit.release_brake()
            if driver is not pilot:
                driver.hold = radio.hold
                driver.things = taxi.things_around(driver.ground, sim.around, state.lat, state.lon)
                if time.monotonic() - looked > 1.0:
                    looked = time.monotonic()
                    sim.look_around(6000)
            c = driver.update(state)
            dt = clamp(state.t - last.t, 0.0, 0.2)
            driver.on_autopilot = cockpit.apply(c, dt, state)
            if pilot.on_autopilot:
                pilot.follow_through(cockpit.raw["elevator"], cockpit.raw["aileron"])
            if talk:
                radio.step(pilot, time.monotonic())
            if lock and lock.wants_out:
                raise Handover("Ctrl+Alt+Q")
            if not driver.on_autopilot:
                cockpit.check_for_human(dt)
            if cockpit.raw["crashed"] > 0:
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
                fresh = cockpit.sample()
            state = fresh
    return 0


if __name__ == "__main__":
    sys.exit(main())
