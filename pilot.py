"""The bot's brain: aircraft state in, control positions out. Knows nothing about SimConnect.

Units: knots, feet, feet/minute, degrees; horizontal distances in metres.
Signs: pitch + = nose up, bank + = right, elevator + = nose up, aileron/rudder + = right.
"""
import math
from dataclasses import dataclass, field

from autopilot import Target

KT = 0.514444       # m/s per knot
FT = 0.3048         # m per foot
G = 9.80665
MAX_BANK = 25.0
GLIDE = math.tan(math.radians(3.0))


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def wrap(deg):
    """Angle in -180..180."""
    return (deg + 180.0) % 360.0 - 180.0


@dataclass
class State:
    t: float            # simulation time, s
    lat: float
    lon: float
    alt: float
    agl: float          # wheels above ground
    pitch: float
    bank: float
    hdg: float          # true
    ias: float
    tas: float
    vs: float
    ve: float           # ground velocity east, m/s
    vn: float           # ground velocity north, m/s
    on_ground: bool
    flaps: int = 0
    torque: float = 0.0  # percent of maximum, turboprops only


@dataclass
class Controls:
    elevator: float = 0.0
    aileron: float = 0.0
    rudder: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0
    ground_idle: bool = False   # rolling out: a turboprop may take the propeller to flat pitch
    flaps: int = 0
    gear_down: bool = True
    lever: object = None        # taxiing: the power lever itself, percent, instead of throttle
    trim: int = 0       # -1 / 0 / +1: one click of elevator trim this step
    autopilot: object = None    # Target while the aircraft's own autopilot should fly, else None


@dataclass
class Aircraft:
    vs0: float                  # stall speed, landing flaps
    vs1: float                  # stall speed, clean
    rotate: float = 0.0         # 0 = work it out from the stall speeds
    climb: float = 0.0
    approach: float = 0.0
    flap_notches: int = 3
    turboprop: bool = False
    pitch_gain: float = 1.0
    roll_gain: float = 1.0

    def __post_init__(self):
        self.rotate = self.rotate or 1.1 * self.vs1
        self.climb = self.climb or 1.45 * self.vs1
        self.approach = self.approach or max(1.3 * self.vs0, 1.25 * self.vs1)
        self.pattern = max(1.5 * self.vs1, self.climb)


@dataclass
class Mission:
    pattern_height: float = 1000.0      # ft above the field
    aim: float = 200.0                  # touchdown aim point, m ahead of the start position
    right_pattern: bool = False
    waypoints: list = field(default_factory=list)   # [(lat, lon)], flown before the landing
    cruise_alt: float = 0.0             # ft MSL for the waypoints; 0 = pattern altitude
    runway: object = None               # atc.Runway; without it the start heading is the runway
    destination: object = None          # atc.Runway at another airport: land there, over the waypoints
    land: bool = False                  # started in the air: join the circuit of `runway` and land


class Pilot:
    # Elevator per degree of pitch error, per degree*second of it, and per degree/second of pitch rate.
    PITCH_P, PITCH_I, PITCH_D, RATE_FILTER = 0.045, 0.035, 0.024, 0.03
    # Flare: seconds of sink to start it at, how hard to correct the sink rate, how fast to cut the power.
    FLARE_TIME, FLARE_LEAD, FLARE_CUT = 5.0, 1.5, 0.2

    def __init__(self, aircraft, mission=None, log=print):
        self.ac, self.m, self.log = aircraft, mission or Mission(), log
        self.out = Controls()
        self.phase = None
        self.result = None      # text once the flight is over
        self.go_arounds = 0
        self._last = None
        self._p = self._q = self._r = 0.0
        self._int_pitch = self._int_roll = 0.0
        self._alpha = 0.0
        self._thr_int = 0.5
        self._cap = 1.0
        self._climbing = False
        self._legs = []
        self._trim_time = 0.0
        self._phase_t = 0.0
        self._vector = None         # (true heading, simulation time it ends): radar vector from ATC
        self.aim, self._length = self.m.aim, None       # runway length, m, if known
        self.on_autopilot = False   # set by whoever works the cockpit
        self._arriving = False      # on the way to m.destination
        self._descended = False     # left the cruising altitude
        self._via = []              # its waypoints still ahead, in the runway frame
        self._ap_rest = 0.0         # no autopilot before this time

    # ---- geometry: x along the runway heading, y to its right, metres from the start point

    def _to_xy(self, lat, lon):
        north = (lat - self.lat0) * 111132.0
        east = (lon - self.lon0) * 111320.0 * math.cos(math.radians(self.lat0))
        c, s = math.cos(math.radians(self.course)), math.sin(math.radians(self.course))
        return north * c + east * s, east * c - north * s

    def _enter(self, phase, s):
        self.phase, self._phase_t = phase, s.t
        self.log(f"[{s.t - self.t0:6.0f}s] {phase:9} alt {s.alt:6.0f} ft  speed {s.ias:4.0f} kt")

    def start(self, s):
        self.t0, self.lat0, self.lon0, self.course = s.t, s.lat, s.lon, s.hdg
        self.alt0 = s.alt
        self.out.flaps = s.flaps
        self._alpha = s.pitch - self._gamma(s)
        if s.on_ground:
            self.airborne_start = False
            self.pattern_alt = s.alt + self.m.pattern_height
            if self.m.runway:
                self._use_runway(self.m.runway)
            if self.m.destination:
                self.pattern_alt = self._cruise()
            self.out.flaps = min(1, self.ac.flap_notches)
            self._enter("TAKEOFF", s)
        elif self.m.land and self.m.destination:
            self.airborne_start = False
            self.out.flaps = 0
            self._begin_route(s)
            self._enter("CIRCUIT", s)
        elif self.m.land and self.m.runway:
            self.airborne_start = False
            self._use_runway(self.m.runway)
            self.pattern_alt = self.alt0 + self.m.pattern_height
            self.out.flaps = 0
            self._join_circuit(s)
            self._enter("CIRCUIT", s)
        else:
            self.airborne_start = True
            self.pattern_alt = self.m.cruise_alt or s.alt
            self._plan_waypoints(s)
            self._enter("CRUISE", s)

    def take_over(self, power):
        """Started in the air: carry on from the present power."""
        self.out.throttle = self._thr_int = power

    def follow_through(self, elevator, aileron):
        """The autopilot is flying: keep our hands where the controls are, to take over without a jerk."""
        self._int_pitch, self._int_roll = clamp(elevator, -0.8, 0.8), clamp(aileron, -0.7, 0.7)

    def _autopilot_target(self, s):
        """Between take-off and final the autopilot flies, if it is safe to let it."""
        if self._stall_margin(s) > 0:
            self._ap_rest = s.t + 20.0
        if self.phase not in ("CIRCUIT", "CRUISE") or s.agl < 400 or s.t < self._ap_rest or not hasattr(self, "_track"):
            return None
        crab = clamp(wrap(s.hdg - math.degrees(math.atan2(s.ve, s.vn))), -25.0, 25.0)
        # Climb no steeper than the engine can hold the climb speed.
        up = clamp(900.0 + 60.0 * (s.ias - self.ac.climb), 200.0, 900.0)
        return Target((self._track + crab) % 360, self._alt_goal, up)

    # ---- what ATC may change

    def _use_runway(self, runway):
        self.lat0, self.lon0, self.course = runway.lat, runway.lon, runway.heading
        self.alt0, self.aim, self._length = runway.alt, runway.aim, runway.length

    def assign_altitude(self, alt):
        s = self._last
        if self.airborne_start:
            if not 500 < alt - (s.alt - s.agl) < 15000:
                return self.log(f"  ATC altitude {alt:.0f} ft ignored: not safe here")
        elif self.phase not in ("TAKEOFF", "CLIMB", "CIRCUIT") or not (1200 if self.m.destination else 500) < alt - self.alt0 < 6000:
            return self.log(f"  ATC altitude {alt:.0f} ft not flown in {self.phase}")
        if self.m.destination and not self._descended and alt < self.m.cruise_alt - 50:
            # The game also reports the heights of its own flight plan here, and that knows no mountains.
            return self.log(f"  ATC altitude {alt:.0f} ft not flown: below the cruising altitude that was chosen")
        if abs(alt - self.pattern_alt) < 50:
            return
        self.log(f"  flying ATC's altitude, {alt:.0f} ft")
        self.pattern_alt = alt
        if self.phase == "CIRCUIT" and len(self._legs) > 1:
            self._rejoin(s)
        self._legs = [(a, b, alt) for a, b, _ in self._legs]

    def assign_runway(self, runway, name):
        """Land there instead, if it really is another runway."""
        s = self._last
        if self.airborne_start or self.phase not in ("CLIMB", "CIRCUIT") or runway.length < 700:
            return
        x, y = self._to_xy(runway.lat, runway.lon)
        if math.hypot(x, y) < 150 and abs(wrap(runway.heading - self.course)) < 3:
            return
        if math.hypot(x, y) > 30000 or (self.m.destination and (not self._arriving or math.hypot(x, y) > 8000)):
            return
        self.log(f"  ATC wants runway {name}: joining its circuit")
        height = self.pattern_alt - self.alt0
        self._use_runway(runway)
        self.pattern_alt = runway.alt + height
        self._rejoin(s)
        if self.phase == "CLIMB":
            self._enter("CIRCUIT", s)

    def assign_heading(self, heading):
        if self.phase != "CIRCUIT":
            return self.log(f"  ATC heading not flown in {self.phase}")
        self.log(f"  flying ATC's heading, {heading:.0f} true")
        self._vector = (heading, self._last.t + 90.0)

    def order_go_around(self, why):
        if self.phase in ("FINAL", "FLARE"):
            self._go_around(self._last, why)

    # ---- flight planning

    def _plan_waypoints(self, s):
        here = self._to_xy(s.lat, s.lon)
        self._legs = []
        for lat, lon in self.m.waypoints:
            there = self._to_xy(lat, lon)
            self._legs.append((here, there, self.m.cruise_alt or self.pattern_alt))
            here = there
        return here

    def _circuit_shape(self, alt=None):
        """Downwind offset, turn radius, and where to turn base for a final long enough to settle on."""
        side = 1.0 if self.m.right_pattern else -1.0
        speed = self.ac.pattern * KT + 10.0
        radius = speed ** 2 / (G * math.tan(math.radians(20)))
        off = side * max(1852.0, 3.2 * radius)
        intercept = ((alt or self.pattern_alt) - self.alt0) * FT / GLIDE
        return off, radius, self.aim - intercept - max(1700.0, 2.5 * radius)

    def _cruise(self):
        return self.m.cruise_alt or self.m.destination.alt + max(self.m.pattern_height, 2000.0)

    def _come_down(self, s):
        """Leave a high cruising altitude in time to be at circuit height before the last turn."""
        low = self.alt0 + max(self.m.pattern_height, 2000.0)
        if self._descended or not self._arriving or self.go_arounds or self.pattern_alt < low + 300.0:
            return
        path = [self._to_xy(s.lat, s.lon), *self._via, (self._circuit_shape(low)[2], 0.0)]
        left = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
        if left < (self.pattern_alt - low) / 140.0 * 1000.0 + 3000.0:       # 140 ft per km, shallower than final
            self._descended, self.pattern_alt = True, low
            self._rejoin(s)
            self.log(f"[{s.t - self.t0:6.0f}s]   descending to {low:.0f} ft, {left / 1000:.0f} km before the last turn")

    def _begin_route(self, s):
        """Leave for the destination: from now on its runway is the one we measure from."""
        self._arriving = True
        self._use_runway(self.m.destination)
        self.pattern_alt = max(self.pattern_alt, self._cruise()) if self.phase else self._cruise()
        self._via = [self._to_xy(lat, lon) for lat, lon in self.m.waypoints]
        self._rejoin(s)
        self.log(f"  on the way to the destination, {math.hypot(*self._to_xy(s.lat, s.lon)) / 1000:.0f} km")

    def _rejoin(self, s):
        """Plan again from here, to the present altitude and runway."""
        if not self._arriving or self.go_arounds:
            return self._join_circuit(s)
        here, alt = self._to_xy(s.lat, s.lon), self.pattern_alt
        self._legs = []
        for there in self._via:
            self._legs.append((here, there, alt))
            here = there
        # Come in on the side we are on: straight to base if that is ahead, else over the downwind leg.
        if abs(here[1]) > 500:
            self.m.right_pattern = here[1] > 0
        off, radius, base_x = self._circuit_shape()
        if abs(here[1]) < 1500 and here[0] < base_x - 1500:
            self._legs.append((here, (base_x, 0.0), alt))
            return
        if here[0] < base_x + 3000 and abs(here[1]) > 0.8 * abs(off):
            corner = (base_x, off)
            if abs(here[1]) > abs(off) + 500:
                self._legs.append((here, corner, alt))
        else:
            corner, entry = (base_x, off), (max(self.aim, base_x + 4 * radius), off)
            self._legs += [(here, entry, alt), (entry, corner, alt)]
        self._legs.append((corner, (base_x, 0.0), alt))

    def _join_circuit(self, s):
        """From wherever we are to the downwind leg, then base."""
        off, radius, base_x = self._circuit_shape()
        x, y = self._to_xy(s.lat, s.lon)
        alt = self.pattern_alt
        downwind = abs(wrap(math.degrees(math.atan2(s.ve, s.vn)) - self.course)) > 120
        if abs(y - off) < 500 and downwind and x > base_x + 1000:
            self._legs = [((x, off), (base_x, off), alt)]
        else:
            entry = (max(self.aim, base_x + 4 * radius), off)
            self._legs = [((x, y), entry, alt), (entry, (base_x, off), alt)]
        self._legs.append(((base_x, off), (base_x, 0.0), alt))

    def _plan_circuit(self, s):
        off, radius, base_x = self._circuit_shape()
        end = self._plan_waypoints(s) if self.m.waypoints and not self.go_arounds and not self._arriving else None
        x, y = self._to_xy(s.lat, s.lon)
        alt = self.pattern_alt
        if end:     # come back to the downwind leg from the last waypoint
            entry = (0.0, off)
            self._legs.append((end, entry, alt))
        else:
            turn_x = x + 1.2 * radius
            entry = (turn_x, off)
            self._legs += [((x, 0.0), (turn_x, 0.0), alt), ((turn_x, 0.0), entry, alt)]
        self._legs += [(entry, (base_x, off), alt), ((base_x, off), (base_x, 0.0), alt)]

    # ---- inner loops

    @staticmethod
    def _gamma(s):
        return math.degrees(math.asin(clamp(s.vs * FT / 60.0 / max(s.tas * KT, 15.0), -0.7, 0.7)))

    def _rates(self, s, dt):
        a = dt / (dt + self.RATE_FILTER)
        for name, now, before in (("_q", s.pitch, self._last.pitch), ("_p", s.bank, self._last.bank),
                                  ("_r", s.hdg, self._last.hdg)):
            old = getattr(self, name)
            setattr(self, name, old + a * (wrap(now - before) / dt - old))

    def _authority(self, s):
        """Surfaces bite with the square of speed, so move them less when fast."""
        return clamp((self.ac.pattern / max(s.ias, 20.0)) ** 2, 0.35, 2.2)

    def _hold_pitch(self, s, dt, target):
        k = self._authority(s) * self.ac.pitch_gain
        err = target - s.pitch
        self._int_pitch = clamp(self._int_pitch + self.PITCH_I * k * err * dt, -0.8, 0.8)
        self.out.elevator = clamp(k * (self.PITCH_P * err - self.PITCH_D * self._q) + self._int_pitch, -1.0, 1.0)
        if abs(self._int_pitch) > 0.06 and s.t - self._trim_time > 0.5 and not s.on_ground:
            self.out.trim = 1 if self._int_pitch > 0 else -1
            self._trim_time = s.t

    def _hold_bank(self, s, dt, target):
        k = self._authority(s) * self.ac.roll_gain
        err = target - s.bank
        # Ask for a roll rate, and integrate towards the aileron that gives it: some aircraft
        # (the Caravan) roll three times slower than others for the same aileron.
        slip = clamp(0.8 * err, -10.0, 10.0) - self._p
        limit = 0.0 if s.on_ground else 0.7
        self._int_roll = clamp(self._int_roll + 0.030 * k * slip * dt, -limit, limit)
        self.out.aileron = clamp(0.016 * k * slip + self._int_roll, -1.0, 1.0)

    def _hold_vs(self, s, dt, vs, lo=-10.0, hi=12.0):
        path = math.degrees(math.asin(clamp(vs * FT / 60.0 / max(s.tas * KT, 15.0), -0.3, 0.3)))
        target = clamp(path + self._alpha, lo, hi)
        # Never pull towards a stall to chase a climb rate.
        slow = self._stall_margin(s)
        if slow > 0:
            target = min(target, s.pitch) - slow
        self._hold_pitch(s, dt, target)

    def _stall_margin(self, s):
        """Knots below the lowest speed we accept in the air (0 when fine)."""
        stall = self.ac.vs0 if s.flaps >= self.ac.flap_notches else self.ac.vs1
        load = 1.0 / math.sqrt(max(0.5, math.cos(math.radians(s.bank))))
        return max(0.0, 1.13 * stall * load - s.ias)

    def _hold_speed(self, s, dt, target):
        err = target - s.ias
        accel = (s.ias - self._last.ias) / dt
        raw = 0.045 * err - 0.05 * clamp(accel, -4, 4) + self._thr_int
        if 0.0 < raw < self._cap or raw * err < 0 or (raw >= self._cap and err < 0):
            self._thr_int = clamp(self._thr_int + 0.008 * err * dt, 0.0, 1.0)
        self._throttle(dt, 1.0 if self._stall_margin(s) > 3 else raw, rate=0.15)

    def _throttle(self, dt, target, rate=0.4):
        target = clamp(target, 0.0, self._cap)
        self.out.throttle += clamp(target - self.out.throttle, -rate * dt, rate * dt)

    def _limit_torque(self, s, dt):
        if self.ac.turboprop and 0.0 < s.torque < 300.0:
            self._cap = clamp(self._cap + clamp(0.02 * (97.0 - s.torque), -0.25, 0.05) * dt, 0.5, 1.0)

    # ---- outer loops

    def _hold_altitude(self, s, dt, alt, speed):
        alt = max(alt, s.alt - s.agl + 500.0)       # stay clear of rising ground
        self._alt_goal = alt
        if self.on_autopilot:
            self._climbing = False
            return self._hold_speed(s, dt, speed)
        err = alt - s.alt
        capture = max(90.0, 0.16 * s.vs)        # start levelling off about ten seconds early
        if err > 250 + capture:
            self._climbing = True
        elif err < capture:
            self._climbing = False
        if self._climbing:
            # Full power, and pitch for the climb speed.
            self._throttle(dt, 1.0)
            self._thr_int = clamp(self.out.throttle - 0.15, 0.0, 1.0)
            accel = (s.ias - self._last.ias) / dt
            wanted = clamp((s.ias - self.ac.climb) * 90.0 + 60.0 * clamp(accel, -4, 4) + 700.0, 100.0, 2500.0)
            self._hold_vs(s, dt, wanted)
        else:
            self._hold_vs(s, dt, clamp(5.0 * err, -600.0, 600.0))
            self._hold_speed(s, dt, speed)

    def _follow(self, s, dt, a, b, max_bank=MAX_BANK, gain=0.045):
        """Steer along the line a -> b (runway frame). Returns metres left to b."""
        x, y = self._to_xy(s.lat, s.lon)
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        off = -(x - a[0]) * uy + (y - a[1]) * ux        # + = right of the line
        line = math.degrees(math.atan2(uy, ux)) + self.course
        track = math.degrees(math.atan2(s.ve, s.vn))
        speed = max(math.hypot(s.ve, s.vn), 15.0)
        self._track = line - clamp(gain * off * 50.0 / speed, -40.0, 40.0)
        err = wrap(self._track - track)
        # Bank for a turn rate proportional to the track error.
        bank = math.degrees(math.atan(math.radians(0.30 * err) * speed / G))
        self._hold_bank(s, dt, clamp(bank, -max_bank, max_bank))
        # The rudder only damps yaw in the air.
        turn = math.degrees(G * math.tan(math.radians(clamp(s.bank, -60, 60))) / speed)
        self.out.rudder = clamp(-0.015 * (self._r - turn), -0.15, 0.15)
        return (b[0] - x) * ux + (b[1] - y) * uy

    def _steer_ground(self, s, x_y):
        """Rudder and nose wheel to the centreline."""
        aim = self.course - clamp(0.9 * x_y[1] * 20.0 / max(s.ias, 20.0), -12.0, 12.0)
        err = wrap(aim - s.hdg)
        k = clamp(35.0 / max(s.ias, 20.0), 0.35, 1.0)
        self.out.rudder = clamp(k * (0.06 * err - 0.05 * self._r), -1.0, 1.0)

    # ---- the flight, phase by phase

    def update(self, s):
        """One control step. Call it for every new sample; returns Controls."""
        if self.phase is None:
            self.start(s)
            self._last = s
            return self.out
        dt = s.t - self._last.t
        if dt <= 0.0 or self.result:
            return self.out
        dt = min(dt, 0.25)
        self.out.trim = 0
        self._rates(s, dt)
        settle = 0.4 if self.phase == "FLARE" else 1.2
        self._alpha += dt / (dt + settle) * (clamp(s.pitch - self._gamma(s), -5, 14) - self._alpha)
        self._limit_torque(s, dt)
        getattr(self, "_do_" + self.phase.lower())(s, dt)
        self.out.autopilot = self._autopilot_target(s)
        self._last = s
        return self.out

    def _do_takeoff(self, s, dt):
        x, y = self._to_xy(s.lat, s.lon)
        self.out.brake = 0.0
        self._throttle(dt, 1.0, rate=0.3)
        self._hold_bank(s, dt, 0.0)
        if s.on_ground:
            self._steer_ground(s, (x, y))
            if abs(y) > 20 or abs(wrap(s.hdg - self.course)) > 20 or s.t - self._phase_t > 60:
                self.log("  takeoff rejected: off the centreline or not accelerating")
                self._enter("ROLLOUT", s)
                self._rejected = True
                return
        else:
            self.out.rudder *= max(0.0, 1.0 - dt)
        if s.ias >= self.ac.rotate or not s.on_ground:
            self._hold_pitch(s, dt, 8.0 if self._stall_margin(s) < 2 else 5.0)
        else:
            self.out.elevator = 0.0
        if s.agl > 60 and s.vs > 100:
            self.out.gear_down = False
            self._thr_int = 0.8
            self._climbing = True
            self._enter("CLIMB", s)

    def _do_climb(self, s, dt):
        """Straight ahead until it is safe to turn."""
        self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0), max_bank=15.0)
        self._hold_altitude(s, dt, self.pattern_alt, self.ac.pattern)
        height = s.alt - self.alt0
        if height > 400 and s.ias > 1.25 * self.ac.vs1:
            self.out.flaps = 0
        if height > 0.7 * self.m.pattern_height:
            if self.m.destination and not self._arriving:
                self._begin_route(s)
            else:
                self._plan_circuit(s)
            self._enter("CIRCUIT", s)

    def _fly_legs(self, s, dt, speed):
        a, b, alt = self._legs[0]
        left = self._follow(s, dt, a, b)
        self._hold_altitude(s, dt, alt, speed)
        lead = 60.0
        if len(self._legs) > 1 or self.phase == "CIRCUIT":
            nxt = self._legs[1][:2] if len(self._legs) > 1 else ((b[0], 0.0), (self.aim, 0.0))
            turn = abs(wrap(math.degrees(math.atan2(nxt[1][1] - nxt[0][1], nxt[1][0] - nxt[0][0])
                                         - math.atan2(b[1] - a[1], b[0] - a[0]))))
            speed_ms = math.hypot(s.ve, s.vn)
            radius = speed_ms ** 2 / (G * math.tan(math.radians(20)))
            lead += radius * math.tan(math.radians(min(turn, 120) / 2)) + 1.5 * speed_ms
        if left < lead:
            self._legs.pop(0)
            if self._via:
                self._via.pop(0)
            if self._legs:
                self.log(f"[{s.t - self.t0:6.0f}s]   next leg, {len(self._legs)} to go")

    def _do_circuit(self, s, dt):
        if self._vector:
            heading, until = self._vector
            if s.t < until and len(self._legs) > 0:
                x, y = self._to_xy(s.lat, s.lon)
                a = math.radians(heading - self.course)
                self._follow(s, dt, (x, y), (x + 1000 * math.cos(a), y + 1000 * math.sin(a)))
                self._hold_altitude(s, dt, self.pattern_alt, self.ac.pattern)
                return
            self.log("  end of ATC's heading: rejoining the circuit")
            self._vector = None
            self._rejoin(s)
        self._come_down(s)
        on_base = len(self._legs) == 1
        speed = self.ac.pattern
        if on_base:
            speed = 0.5 * (self.ac.pattern + self.ac.approach)
            self.out.gear_down = True
            if s.ias < 1.7 * self.ac.vs1:
                self.out.flaps = min(1, self.ac.flap_notches)
        self._fly_legs(s, dt, speed)
        if not self._legs:
            self.out.gear_down = True
            self._enter("FINAL", s)

    def _do_cruise(self, s, dt):
        """Started in the air: fly the waypoints, then hold the last course and altitude."""
        if self._legs:
            self._fly_legs(s, dt, max(self.ac.pattern, 1.7 * self.ac.vs1))
            if not self._legs:
                self.lat0, self.lon0 = s.lat, s.lon
                self.course = math.degrees(math.atan2(s.ve, s.vn)) % 360
                self.log("  last waypoint passed: holding course and altitude (Ctrl+C to take over)")
        else:
            self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0))
            self._hold_altitude(s, dt, self.pattern_alt, max(self.ac.pattern, 1.7 * self.ac.vs1))

    def _do_final(self, s, dt):
        x, y = self._to_xy(s.lat, s.lon)
        dist = self.aim - x
        height = s.alt - self.alt0
        self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0), max_bank=20.0 if s.agl > 200 else 10.0, gain=0.07)
        gs = max(math.hypot(s.ve, s.vn), 15.0)
        error = dist * GLIDE / FT - height       # + = below the glide path
        if error > 60 and height > 500 and not getattr(self, "_on_path", False):
            self._hold_vs(s, dt, clamp(5.0 * (self.pattern_alt - s.alt), -500, 500))    # level until we meet it
        else:
            self._on_path = True
            slope = -gs * GLIDE / FT * 60.0
            self._hold_vs(s, dt, clamp(slope + 7.0 * error, 2.0 * slope, 100.0))
        if getattr(self, "_on_path", False):
            notches = self.ac.flap_notches
            self.out.flaps = notches if height < 800 else max(self.out.flaps, (notches + 1) // 2)
            speed = self.ac.approach if height < 800 else 0.5 * (self.ac.pattern + self.ac.approach)
        else:
            speed = 0.5 * (self.ac.pattern + self.ac.approach)
        self._hold_speed(s, dt, speed)
        if 100 < s.agl < 200 and not (abs(y) < 25 and abs(error) < 60 and abs(s.bank) < 12
                                      and -8 < s.ias - self.ac.approach < 20):
            self._go_around(s, f"not stable: {y:+.0f} m sideways, {-error:+.0f} ft on the path, {s.ias:.0f} kt")
        elif s.agl < clamp(-s.vs / 60.0 * self.FLARE_TIME, 20.0, 60.0):      # the faster the sink, the earlier the flare
            self._flare_vs, self._flare_h = s.vs, max(s.agl, 15.0)
            self._enter("FLARE", s)

    def _go_around(self, s, why):
        self.log(f"  going around ({why})")
        self.go_arounds += 1
        self._on_path = False
        self._climbing = True
        self.out.gear_down = False
        self.out.flaps = min(1, self.ac.flap_notches)
        self._enter("CLIMB", s)

    def _do_flare(self, s, dt):
        x, y = self._to_xy(s.lat, s.lon)
        self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0), max_bank=6.0, gain=0.07)
        # Straighten the nose with the runway for the last few feet.
        if s.agl < 12:
            self.out.rudder = clamp(0.03 * wrap(self.course - s.hdg) - 0.03 * self._r, -0.5, 0.5)
        # Let the sink rate fade smoothly from what we arrived with to a gentle touchdown.
        entry = min(self._flare_vs, -200.0)
        sink = -90.0 + (entry + 90.0) * clamp(s.agl / self._flare_h, 0.0, 1.0)
        # Lead the target: speed is bleeding off, so lift needs more nose every second.
        sink += clamp(self.FLARE_LEAD * (sink - s.vs), -60.0, 350.0)
        nose_up = 2.0 * clamp(1.0 - s.agl / 8.0, 0.0, 1.0)      # never nose wheel first
        self._hold_vs(s, dt, sink, lo=nose_up - 1.0, hi=9.0)
        self._throttle(dt, 0.0, rate=self.FLARE_CUT)
        if s.on_ground:
            self.log(f"  touchdown: {self._last.vs:.0f} ft/min, {s.ias:.0f} kt, {y:+.1f} m from the centreline")
            self.touchdown = (self._last.vs, x, y)
            self._enter("ROLLOUT", s)
        elif x > self.aim + 900:
            self._go_around(s, "floated too far")

    def _do_rollout(self, s, dt):
        self.out.throttle = 0.0
        self.out.elevator += clamp(0.0 - self.out.elevator, -0.4 * dt, 0.4 * dt)
        self._hold_bank(s, dt, 0.0)
        self._steer_ground(s, self._to_xy(s.lat, s.lon))
        speed = math.hypot(s.ve, s.vn)
        self.out.ground_idle = s.on_ground
        if s.on_ground and s.t - self._phase_t > 1.5:
            # Brake harder if the runway is running out.
            left = self._length - self._to_xy(s.lat, s.lon)[0] - 200.0 if self._length else 1e9
            most = 1.0 if speed ** 2 / 2.0 > 1.5 * max(left, 1.0) else 0.6
            self.out.brake = min(most, self.out.brake + 0.25 * dt)
            if left < -260.0:
                self.out.brake = 1.0
                self.result = "ran off the end of the runway"
                self.log(f"[{s.t - self.t0:6.0f}s] {self.result} at {speed / KT:.0f} kt")
                return
        if speed < 0.4:
            self.out.brake = 1.0
            self.out.rudder = self.out.aileron = 0.0
            self.result = "takeoff rejected, stopped" if getattr(self, "_rejected", False) else "landed and stopped"
            self.log(f"[{s.t - self.t0:6.0f}s] {self.result}")
