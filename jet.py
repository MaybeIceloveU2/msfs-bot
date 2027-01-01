"""The bot's brain for airliners with jet engines, such as the 737, and at the end for small jets. The way round the circuit, to the
destination and down the glide path is the same as for small aircraft (pilot.py); what differs is here:
flaps by speed, slow engines, a long nose that must not touch down first nor scrape the tail, spoilers and reverse.
"""
import math
from dataclasses import dataclass

from pilot import FT, G, KT, Pilot, clamp


@dataclass
class Jet:
    vs0: float                  # stall speed with full flaps and clean, as the game gives them: at the greatest weight
    vs1: float
    weight: float               # now, and the greatest, in the same unit
    max_weight: float
    flap_notches: int = 8       # 737: 1, 2, 5, 10, 15, 25, 30, 40
    rotate: float = 0.0         # 0 = work it out
    climb: float = 0.0
    approach: float = 0.0
    pitch_gain: float = 1.0
    calm: float = 1.0
    roll_gain: float = 1.0
    turboprop: bool = False
    brakes: float = 1.3         # m/s^2, and the drag and reverse per (m/s)^2: from the game's 737 landing at Sedona
    drag: float = 4.5e-4

    def __post_init__(self):
        lighter = math.sqrt(clamp(self.weight / max(self.max_weight, 1.0), 0.3, 1.0))
        self.vs0, self.vs1 = self.vs0 * lighter, self.vs1 * lighter
        ref = 1.23 * self.vs0
        n = self.flap_notches
        # (handle position, lowest speed to fly with it), as in the 737's book: reference speed for full flaps + 70 ...
        if n == 8:
            self.steps = [(0, ref + 70), (1, ref + 50), (3, ref + 30), (5, ref + 20), (7, ref + 5)]
        else:
            self.steps = [(i, ref + 5 + 65 * (1 - i / n)) for i in range(n + 1)]
        self.steps[0] = (0, max(self.steps[0][1], 1.28 * self.vs1))
        self.take_off_flaps = 3 if n == 8 else (n + 1) // 2
        self.land_flaps = self.steps[-1][0]
        self.rotate = self.rotate or ref + 5
        self.approach = self.approach or ref + 10
        self.clean = self.steps[0][1] + 15
        self.climb = self.climb or self.clean
        self.pattern = self.usual = self.clean

        self._speeds(ref, n)

    def _speeds(self, ref, n):
        pass

    def lowest(self, flaps):
        """The lowest speed to fly with the flap handle there."""
        return next((v for i, v in reversed(self.steps) if i <= flaps), self.steps[0][1])

    def stall(self, flaps):
        """About the stall speed with the flap handle there: most of the gain comes with the first notches."""
        return self.vs1 - (self.vs1 - self.vs0) * math.sqrt(clamp(flaps / self.flap_notches, 0.0, 1.0))


class JetPilot(Pilot):
    SHAKING = 99.0              # it needs a strong hand, and is far too heavy to be shaken
    PITCH_P, PITCH_I, PITCH_D = 0.10, 0.05, 0.10
    SETTLE, SETTLE_LOW, TRIM_WAIT = 4.0, 4.0, 2.0
    SPEED_P, SPEED_I, SPEED_D = 0.020, 0.0025, 0.05
    ANSWER = 13.0, 30.0
    FAST, SLOWING = 280.0, 15000.0      # kt above 10,000 ft on the way to another airport
    TURN_BANK = 22.0            # degrees the turns are planned with
    UP, DOWN, DOWN_HIGH = 2200.0, 1500.0, 2200.0        # ft/min; the last above 12,000 ft
    HIGHEST = 38000.0
    TAIL = 8.5                  # degrees of pitch at which the tail is still well clear of the ground
    N1_TAKEOFF, N1_CLIMB = 92.0, 89.0
    REVERSE_UNTIL = 65.0        # kt
    HARD = 1.0
    IDLE = 115.0, 100.0         # ft per km that is about all we lose with idle engines: the speedbrake comes out, goes in
    STEP = 110.0                # what idle engines alone lose
    SINK = 1e6                  # its path is planned by STEEP alone
    STEEP_IFR = 140.0           # so fast, 200 ft per km would need more than DOWN

    def __init__(self, aircraft, mission=None, log=print):
        super().__init__(aircraft, mission, log)
        self._nose = None       # the pitch we ask for while rotating
        self._lean = 0.0        # rudder that a side wind needs on the ground
        self._gaining = None    # the speed we ask for while the flaps come in
        self.short = False      # the runway to land on

    # ---- the aircraft

    def _limit_torque(self, s, dt):
        """The lever at the stop may turn the fan faster than it should."""
        if s.n1 > 0:
            most = self.N1_TAKEOFF if self.phase == "TAKEOFF" else self.N1_CLIMB
            self._cap = clamp(self._cap + clamp(0.02 * (most - s.n1), -0.2, 0.05) * dt, 0.5, 1.0)

    def _stall_margin(self, s):
        load = 1.0 / math.sqrt(max(0.5, math.cos(math.radians(s.bank))))
        return max(0.0, 1.1 * self.ac.stall(s.flaps) * load - s.ias)

    def _flaps(self, s, target):
        """The flaps for the speed we have: out before it gets too low for the present ones, in once it allows."""
        now = self.out.flaps
        settings = [i for i, _ in self.ac.steps]
        k = max(range(len(settings)), key=lambda k: (settings[k] <= now, k))
        if s.ias < self.ac.lowest(settings[k]) + 3.0 and k + 1 < len(settings) and target < self.ac.lowest(settings[k]) + 5.0:
            k += 1
        elif k > 0 and s.ias > self.ac.lowest(settings[k - 1]) + 3.0 and target >= self.ac.lowest(settings[k - 1]):
            k -= 1
        if s.flaps == now:      # one step after the other
            self.out.flaps = settings[k]

    def _slow_to(self, s, speed):
        """The speed to ask the engines for on the way down to `speed`: never below what the flaps now out allow."""
        self._flaps(s, speed)
        return max(speed, self.ac.lowest(s.flaps))

    def _steer_ground(self, s, x_y):
        """As for small aircraft, but much of an airliner is tail, and a side wind pushes it all the way."""
        dt = min(s.t - self._last.t, 0.25)
        super()._steer_ground(s, x_y)
        if s.ias > 25:
            aim = self.course - clamp(0.9 * x_y[1] * 20.0 / max(s.ias, 20.0), -12.0, 12.0)
            err = (aim - s.hdg + 180.0) % 360.0 - 180.0
            self._lean = clamp(self._lean + 0.025 * clamp(err, -6.0, 6.0) * dt, -0.5, 0.5)
        else:
            self._lean *= max(0.0, 1.0 - dt)
        self.out.rudder = clamp(1.6 * self.out.rudder + self._lean, -1.0, 1.0)

    # ---- a short runway: touch down early, firmly and slowly, then brake with all there is

    def _use_runway(self, runway):
        super()._use_runway(runway)
        self.short = runway.length < 2200.0
        if self.short:
            self.aim = min(self.aim, max(200.0, 0.15 * runway.length))
            self.SOFT, self.FLARE_CUT, self.FLARE_TIME, self.FLOAT = -260.0, 0.30, 3.4, 2.0
            self.ac.approach = min(self.ac.approach, self.ac.lowest(self.ac.land_flaps) + 1.0)

    # ---- shape of the flight

    def _circuit_shape(self, alt=None):
        side = 1.0 if self.m.right_pattern else -1.0
        speed = self.ac.pattern * KT * 1.05 + 5.0
        radius = speed ** 2 / (G * math.tan(math.radians(self.TURN_BANK)))
        off = side * max(7400.0, 2.3 * radius)
        intercept = ((alt or self.pattern_alt) - self.alt0) * FT / self.glide
        return off, radius, self.aim - intercept - max(4000.0, 1.3 * radius)

    def _autopilot_target(self, s):
        target = super()._autopilot_target(s)
        if target:
            target.up, target.down = self._up(s, self._speed), -self._down(s, self._speed)
        return target

    # ---- height by the elevator, speed by the engines

    def _up(self, s, speed):
        return clamp(self.UP + 90.0 * (s.ias - speed + 5.0), 500.0, self.UP)

    def _down(self, s, speed):
        most = self.DOWN_HIGH if s.alt > 12000.0 else self.DOWN
        return clamp(-most + 60.0 * (s.ias - speed - 8.0), -most, -400.0)

    def _hold_altitude(self, s, dt, alt, speed):
        alt = max(alt, s.alt - s.agl + 500.0)
        self._alt_goal, self._speed = alt, speed
        if not self.on_autopilot:
            err = alt - s.alt
            self._hold_vs(s, dt, clamp(4.5 * err, self._down(s, speed), self._up(s, speed)), hi=15.0)
        self._hold_speed(s, dt, speed)

    # ---- phase by phase

    def start(self, s):
        super().start(s)
        if self.phase == "TAKEOFF":
            self.out.flaps = self.ac.take_off_flaps

    def _do_takeoff(self, s, dt):
        if self._nose is None:
            if s.on_ground and s.flaps != self.out.flaps:       # flaps first
                self.out.brake, self.out.throttle = 0.6, 0.0
                self._phase_t = s.t
                return
        super()._do_takeoff(s, dt)
        if self.phase == "TAKEOFF" and (s.ias >= self.ac.rotate or not s.on_ground):
            # Lift the nose slowly, and not too far while the tail is near the ground.
            most = self.TAIL if s.agl < 15 else 14.0
            self._nose = min(most, (s.pitch if self._nose is None else self._nose) + 2.7 * dt)
            self._hold_pitch(s, dt, self._nose - self._stall_margin(s))

    def _climb_speed(self, s):
        """Hold the take-off speed first, then gain speed and take the flaps in."""
        height = s.alt - self.alt0
        if height < 1000.0:
            self._gaining = None
            return self.ac.rotate + 25.0
        self._flaps(s, self.ac.climb)
        if self._gaining is None:
            self._gaining = max(s.ias, self.ac.rotate + 25.0)
        self._gaining = min(self.ac.climb, max(self._gaining + 1.5 * (s.t - self._last.t), s.ias))
        return self._gaining

    def _do_climb(self, s, dt):
        self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0), max_bank=15.0)
        self._hold_altitude(s, dt, self.pattern_alt, self._climb_speed(s))
        if s.alt - self.alt0 > 0.7 * self.m.pattern_height and self.out.flaps == 0 or s.alt > self.pattern_alt - 200:
            if self.m.destination and not self._arriving:
                self._begin_route(s)
            else:
                self._plan_circuit(s)
            self._enter("CIRCUIT", s)

    def _do_circuit(self, s, dt):
        super()._do_circuit(s, dt)
        self.out.spoilers = "half" if self.phase == "CIRCUIT" and self._too_high(s) else "in"

    def _too_high(self, s):
        """Idle engines alone will not bring us down in the way that is left: half of the speedbrake."""
        out = self.out.spoilers == "half"
        spare = s.alt - self.pattern_alt
        if not (self._descended or self._stepping) or len(self._legs) < 2 or s.flaps or self.out.gear_down or s.agl < 1500.0 or spare < (300.0 if out else 1000.0):
            return False
        ahead = self._limits_ahead(s) if self._stepping else []
        if ahead:
            need = max((s.alt - high) / max(away / 1000.0, 1.0) for away, _, high in ahead)
            return need > self.IDLE[out] and s.ias > self._speed - (10.0 if out else 3.0)
        path = [self._to_xy(s.lat, s.lon), *(b for _, b, _ in self._legs[:-1])]
        left = sum(math.dist(a, b) for a, b in zip(path, path[1:])) / 1000.0
        return spare / max(left, 1.0) > self.IDLE[out] and s.ias > self._speed - (10.0 if out else 3.0)

    def _circuit_speed(self, s, on_base):
        if on_base:
            return self._slow_to(s, self.ac.lowest(self.ac.take_off_flaps) + 5.0)
        if len(self._legs) == 2 and self.m.destination is None or self._descended:
            return self._slow_to(s, self.ac.steps[0][1] + 5.0)
        self._flaps(s, self.ac.pattern)
        # Near a runway that we measure first: a wide turn at high speed would miss it.
        slow = self.m.survey and math.hypot(*self._to_xy(s.lat, s.lon)) < 35000.0
        if self.m.destination and self._arriving and s.alt > 10200.0 and s.flaps == 0 and not self.go_arounds and not slow:
            return max(self.FAST, self.ac.pattern)
        return self.ac.pattern

    def _final_speed(self, s, height):
        """Gear and flaps in steps; ready to land a good thousand feet above the runway."""
        self.out.gear_down = True
        if not self._on_path:
            return self._slow_to(s, self.ac.lowest(self.ac.take_off_flaps) + 5.0)
        self.out.spoilers = "armed"
        return self._slow_to(s, self.ac.approach if height < 2200.0 else self.ac.steps[-2][1] + 5.0)

    FLARE_TIME, FLARE_LEAD, FLARE_CUT, SOFT = 3.0, 2.0, 0.12, -130.0
    FLARE_HEIGHTS = 20.0, 45.0

    def _go_around(self, s, why):
        super()._go_around(s, why)
        self.out.spoilers = "in"
        self.out.flaps = 5 if self.ac.flap_notches == 8 else self.ac.take_off_flaps

    def _do_rollout(self, s, dt):
        super()._do_rollout(s, dt)
        speed = math.hypot(s.ve, s.vn) / KT
        if s.on_ground:
            self.out.spoilers = "out" if speed > 30 else "in"
        since = s.t - self._phase_t
        want = 1.0 if s.on_ground and since > 1.0 and speed > self.REVERSE_UNTIL else 0.0
        self.out.reverse += clamp(want - self.out.reverse, -0.5 * dt, 0.6 * dt)
        if self.short and s.on_ground and since > 0.7 and not self.result and speed > 2.0:
            # The pedals of the 737 do little until they are far down: 46% slows it by 0.35 m/s^2, 100% by over 1.3.
            self._stamp = min(1.0, max(getattr(self, "_stamp", 0.3), self.out.brake) + 0.7 * dt)
            self.out.brake = self._stamp
        if self.result:
            self.out.reverse, self.out.spoilers = 0.0, "in"


SMALL = 8000.0      # kg, greatest weight: below it a jet is flown as a small aircraft with a jet engine


@dataclass
class SmallJet(Jet):
    """One like the Cirrus Vision Jet: 2.7 t, one engine, two flap positions, no reverse and no spoilers."""

    def _speeds(self, ref, n):
        self.steps = [(i, ref + 5 + 0.38 * ref * (1 - i / n)) for i in range(n + 1)]
        self.steps[0] = (0, max(self.steps[0][1], 1.28 * self.vs1))
        self.take_off_flaps, self.land_flaps = (n + 1) // 2, n
        self.clean = self.steps[0][1] + 20
        self.climb = self.pattern = self.usual = self.clean


class SmallJetPilot(JetPilot):
    """Speeds, flaps and engine as in the big one; the hand on the controls, the circuit and the flare of a light aircraft."""
    SHAKING = Pilot.SHAKING
    PITCH_P, PITCH_I, PITCH_D = 0.07, 0.05, 0.05
    SETTLE, SETTLE_LOW, TRIM_WAIT, ANSWER = Pilot.SETTLE, Pilot.SETTLE_LOW, Pilot.TRIM_WAIT, Pilot.ANSWER
    UP, DOWN, DOWN_HIGH = 1800.0, 1200.0, 1800.0
    HIGHEST = 28000.0
    FAST = 165.0                # kt above 10,000 ft: told to fly 280 it only crept up at 500 ft/min
    FLARE_TIME, FLARE_LEAD, FLARE_CUT, SOFT = 5.0, 1.5, 0.2, -90.0
    FLARE_HEIGHTS = 25.0, 60.0
    SPEED_P, SPEED_I, SPEED_D = 0.040, 0.0035, 0.12        # with the 737's numbers it fell 9 kt below the speed asked for
    SLOW_DOWN = 0.5             # kt/s
    STEER = 0.4                 # the nosewheel of the Vision Jet turns it by 20 degrees/s with half a pedal at 11 kt

    _asked = 0.0                # kt, the speed held now, on its way to the one wanted
    _aimed = 0.0                # and the one wanted a moment ago

    def _hold_speed(self, s, dt, target):
        """Slow down little by little: when the speed wanted fell from 94 to 82 kt with full flaps, the engine went to idle
        and came back too late, at 75 kt. At Beihai it fell to 72.5 for 79: what is asked must not follow the speed down."""
        if target < self._aimed - 1.0:
            self._asked = min(self._asked, s.ias + 4.0)     # only where a slower stretch begins: later it would follow the speed down
        self._aimed = target
        self._asked = target if target >= self._asked else max(target, self._asked - self.SLOW_DOWN * dt)
        kept = self._thr_int
        super()._hold_speed(s, dt, self._asked)
        if self._pushes_itself(s, dt):
            self._thr_int = kept        # that is not our power: do not learn from it

    def _flaps(self, s, target):
        """Too fast on the final with the engine at idle: the flaps as a brake. Waiting for the speed to fall first, it kept
        115 kt down the whole glide path of Tajima without any flaps, and had to go around."""
        super()._flaps(s, target)
        if self.phase == "FINAL" and s.flaps == self.out.flaps < self.ac.land_flaps and self.out.throttle < 0.05 and s.ias > target + 8.0:
            following = next(i for i, _ in self.ac.steps if i > s.flaps)
            # 134 and 154 kt; the Vision Jet is made for 150 and 190.
            if s.ias < self.ac.clean + (10.0 if following == self.ac.land_flaps else 30.0) and target < self.ac.lowest(s.flaps):     # else they come in again
                self.out.flaps = following

    LEAN = 0.025                # rudder a second for every degree the nose is off
    ROOM = 11.0                 # kt to stay above the speed at which the aircraft takes the engine
    _pushed = 0.0

    def _pushes_itself(self, s, dt):
        """The Vision Jet G2 guards against flying too slowly: at Gimpo it gave full power by itself at 77 kt, up to 108 kt,
        with our lever at idle, over and over down the glide path. So land a little faster once it has done that."""
        pushes = s.lever is not None and s.lever - self.out.throttle > 0.15
        before, self._pushed = self._pushed, self._pushed + dt if pushes else 0.0
        if before == 0.0 and pushes:
            self._pushed_at = s.ias
        if before < 1.5 <= self._pushed and self._pushed_at + self.ROOM > self.ac.approach and self._pushed_at < self.ac.approach + 5.0:
            self.ac.approach = min(self._pushed_at + self.ROOM, self.ac.vs0 * 1.6)
            self.log(f"  the aircraft adds power by itself at {self._pushed_at:.0f} kt: landing at {self.ac.approach:.0f} kt")
        return pushes

    def _steer_ground(self, s, x_y):
        """A side wind turns the nose into it all the way: hold the rudder against that, not only once we are far beside."""
        Pilot._steer_ground(self, s, x_y)
        if s.ias > 25:
            aim = self.course - clamp(0.9 * x_y[1] * 20.0 / max(s.ias, 20.0), -12.0, 12.0)
            err = (aim - s.hdg + 180.0) % 360.0 - 180.0
            self._lean = clamp(self._lean + self.LEAN * clamp(err, -6.0, 6.0) * min(s.t - self._last.t, 0.25), -0.5, 0.5)
        else:
            self._lean = 0.0
        self.out.rudder = clamp(self.out.rudder * self.STEER + self._lean, -1.0, 1.0)

    def _use_runway(self, runway):
        Pilot._use_runway(self, runway)

    def _circuit_shape(self, alt=None):
        return Pilot._circuit_shape(self, alt)

    def _too_high(self, s):
        return False            # there is no speedbrake

    IDLE_LOSES = 130.0          # ft per km; at 124 kt with the engine at idle it lost some 170, and came to Haikou 4000 ft too high
    DIVE = 155.0                # kt, with the gear down: well below the 210 kt it is made for
    _diving = False

    BRISK, NEAR = 150.0, 14000.0        # kt below 10,000 ft, until this many m before the last turn: to Tianjin 77 km at 108 kt took 23 minutes
    _brisk = False

    def _way_to_go(self, s):
        """Far enough from the last turn to go faster: clean, and with the height we have to lose easy to lose on the way."""
        if not self.m.destination or not self._arriving or self.go_arounds or self._vector or self._holding or s.flaps or self.out.flaps or self.out.gear_down or len(self._legs) < 2:
            return False
        if self.m.survey and math.hypot(*self._to_xy(s.lat, s.lon)) < 35000.0:
            return False
        path = [self._to_xy(s.lat, s.lon), *(b for _, b, _ in self._legs[:-1])]
        left = sum(math.dist(a, b) for a, b in zip(path, path[1:])) - self.NEAR
        steep = (s.alt - min(self._low(), self.alt0 + 2000.0)) / (left / 1000.0 + 1.0)
        return left > 0.0 and steep < (0.9 if self._brisk else 0.6) * self.IDLE_LOSES

    def _circuit_speed(self, s, on_base):
        """Too high for idle alone: the gear comes out early as a brake, and we go down faster and steeper."""
        speed = super()._circuit_speed(s, on_base)
        spare = s.alt - self.pattern_alt
        if on_base or self.go_arounds or not (self._descended or self._stepping) or len(self._legs) < 2 or spare < 300.0:
            diving = False
        else:
            path = [self._to_xy(s.lat, s.lon), *(b for _, b, _ in self._legs[:-1])]
            left = sum(math.dist(a, b) for a, b in zip(path, path[1:])) / 1000.0
            diving = self._diving or spare > 1000.0 and spare / max(left, 1.0) > self.IDLE_LOSES
        if diving and not self._diving:
            self.log("  too high for the way that is left: gear down as a brake")
        self._diving = diving
        self.DOWN = 1800.0 if diving else type(self).DOWN
        if not diving:
            self._brisk = not on_base and self._way_to_go(s)
            return max(speed, self.BRISK) if self._brisk else speed
        self.out.gear_down = self.out.gear_down or s.ias < 200.0
        return max(speed, self.DIVE)
