"""The bot's brain: aircraft state in, control positions out. Knows nothing about SimConnect.

Units: knots, feet, feet/minute, degrees; horizontal distances in metres.
Signs: pitch + = nose up, bank + = right, elevator + = nose up, aileron/rudder + = right.
"""
import copy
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
    n1: float = 0.0      # percent, jets only
    lever: object = None    # where the power lever really is, 0 to 1, if known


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
    reverse: float = 0.0        # 0..1, jets only
    spoilers: str = "in"        # in / half / armed / out, jets only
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
    calm: float = 1.0           # how much of the usual hand on the elevator to begin with; less if that shakes it
    brakes: float = 0.0         # how it slows down after the touchdown, m/s^2 ...
    drag: float = 0.0           # ... and that much more per (m/s of airspeed)^2
    up: float = 900.0           # ft/min at most, climbing on the autopilot
    reverse: bool = False       # its propeller can push backwards, and the cockpit knows how to ask for it

    def __post_init__(self):
        # Turboprop: from five landings of the game's Caravan, whose flat propeller does much of it. Others: a guess.
        self.brakes = self.brakes or (0.9 if self.turboprop else 1.3)
        self.drag = self.drag or (2.6e-3 if self.turboprop else 5e-4)
        self.rotate = self.rotate or 1.1 * self.vs1
        self.climb = self.climb or 1.45 * self.vs1
        self.approach = self.approach or max(1.3 * self.vs0, 1.25 * self.vs1)
        self.usual = max(1.5 * self.vs1, self.climb)        # the speed our hand on the controls is measured at
        # At 1.5 x stall (72 kt) the autopilot of the game's Cessna 172 hunted for its altitude, 64 to 79 kt, after every turn.
        self.pattern = max((1.5 if self.turboprop else 1.75) * self.vs1, self.climb)
        # A Cessna 172 on the way: 105 kt. The Caravan's circuit speed is what was flown in the game, so it stays.
        self.cruise = self.pattern if self.turboprop else max(self.pattern, 2.2 * self.vs1)


@dataclass
class Mission:
    pattern_height: float = 1000.0      # ft above the field
    straight: float = 0.0               # ft above the field before the first turn, where mountains stand beside the valley
    aim: float = 200.0                  # touchdown aim point, m ahead of the start position
    right_pattern: bool = False
    waypoints: list = field(default_factory=list)   # [(lat, lon)], flown before the landing
    cruise_alt: float = 0.0             # ft MSL for the waypoints; 0 = pattern altitude
    safe_until: tuple = ()              # (lat, lon): from there on the hills are behind us
    limits: list = field(default_factory=list)      # [(low, high)] ft MSL to keep to at each waypoint, 0 = any; or empty
    ifr: bool = False                   # ATC decides when we go down, and may lead us by headings
    glide: float = 0.0                  # degrees, a steeper way down than usual: over a ridge before the runway
    safe_alt: float = 0.0               # ft MSL, clear of the hills: ATC may send us down to here; 0 = to cruise_alt
    runway: object = None               # atc.Runway; without it the start heading is the runway
    destination: object = None          # atc.Runway at another airport: land there, over the waypoints
    land: bool = False                  # started in the air: join the circuit of `runway` and land
    firm_circuit: bool = False          # the circuit height was chosen, for the hills around: ATC may not send us below it
    any_length: bool = False            # land even where the runway seems too short
    wait_for_atc: bool = False          # stay at the cruising altitude until ATC lets us come down
    wait_to_land: bool = False          # over the airport first, then circle there until ATC clears us to land
    near: bool = False                  # a small circuit: come down on the downwind leg, turn to a short final
    short: bool = False                 # at the destination: tighter turns and a shorter final than usual, from the same height
    gps: bool = False                   # the GPS has this route: let the autopilot fly it by NAV
    survey: bool = False                # the height of the destination's runway is in doubt: fly over it and measure first

    @property
    def arrive_at(self):
        """Feet above the destination to arrive at: 2,000, for the hills, unless a lower circuit was asked for."""
        return self.pattern_height if self.firm_circuit and self.short else max(self.pattern_height, 2000.0)


class Pilot:
    # Elevator per degree of pitch error, per degree*second of it, and per degree/second of pitch rate.
    PITCH_P, PITCH_I, PITCH_D, RATE_FILTER = 0.045, 0.035, 0.024, 0.03
    # Flare: seconds of sink to start it at, how hard to correct the sink rate, how fast to cut the power.
    FLARE_TIME, FLARE_LEAD, FLARE_CUT = 5.0, 1.5, 0.2
    FLARE_HEIGHTS, SOFT = (20.0, 60.0), -90.0       # ft, lowest and highest to start it; ft/min to touch down with
    # Throttle per knot too slow, per knot*second of it, and per knot/second of acceleration.
    SPEED_P, SPEED_I, SPEED_D = 0.045, 0.008, 0.05
    SHAKING = 0.8               # full strokes of the elevator per second that are too many
    SETTLE, SETTLE_LOW = 1.2, 0.4       # s to average the angle of attack over; while flaring
    LOW = 600.0                 # ft above the field to turn to a short final at
    PATH_GAIN = 7.0             # ft/min for every foot beside the glide path
    HIGHEST = 17500.0           # ft above the destination: what ATC may ask for
    _may_descend = False        # ATC has let us come down
    FLATTEST, STEEPEST = 2.5, 4.0       # degrees of a PAPI that we follow
    glide = GLIDE               # the slope we come down
    _papi, _lights, _lights_t = (), None, -99.0
    _usual_aim = None           # where we would touch down, if we now aim elsewhere
    _over = None                # the middle of the airport, until we have been there
    _may_land = False           # ATC has cleared us to land
    SINK = 560.0                # ft/min to plan the descent with; the autopilot may use 700
    STEEP_IFR = 200.0           # ft per km to come down with when ATC leads
    STEP = 150.0                # the same, to be below the route's altitude limits in time
    OVER_HILLS = 1000.0, 2000.0     # ft to stay above the highest ground seen around the airport, where no ATC gives the altitude
    SLOWING = 3000.0            # m to lose the cruising speed in before the last turn
    FLOAT, BRAKES_AFTER = 3.0, 1.0      # s from the aim point to the touchdown, and from there to working brakes
    # Landing a turboprop on a short strip: m, m/s^2, s. At Rheine, 497 m, the Caravan aimed at 40 m, touched down 3 m
    # behind the start and stood after 239 m: so aim as far in as the strip allows, up to SHORT_FAR.
    SHORT_AIM, SHORT_FAR, SHORT_BRAKES, SHORT_AFTER = 40.0, 90.0, 2.2, 2.0
    _short = False              # we land like that now
    ON_GRASS, _grip = 0.6, 1.0          # what is left of the brakes on grass: our guess, not measured in the game
    _normal = None              # approach speed and brakes for any other runway
    SPARE = 1.15                # the runway must be this much longer than what we work out
    HARD = 1.5                  # m/s^2 needed to stop in time from which on we brake with all there is
    ANSWER = 9.6, 25.0          # degrees of pitch and degrees/s of roll per full control that the numbers above suit
    TRIM_WAIT, TRIM_FROM = 0.5, 0.06    # s between clicks of trim; how much elevator is worth one

    def __init__(self, aircraft, mission=None, log=print):
        self.ac, self.m, self.log = aircraft, mission or Mission(), log
        self.out = Controls()
        self.phase = None
        self.result = None      # text once the flight is over
        self.go_arounds = 0
        self._last = None
        self._p = self._q = self._r = 0.0
        self._calm, self._stick, self._stroke, self._stir, self._turns = self.ac.calm, 0.0, 0.0, 0.0, 0.0
        self._int_pitch = self._int_roll = self._int_nose = 0.0
        if getattr(aircraft, "turboprop", False):
            self.HIGHEST = 30000.0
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
        self._ordered = False       # ATC has given an altitude
        self._descended = False     # left the cruising altitude
        self._via = []              # its waypoints still ahead, in the runway frame
        self._limits = {}           # {waypoint: (low, high)} ft
        self._stepping = False      # coming down by them
        self._ap_rest = 0.0         # no autopilot before this time
        self._rate, self._rate_t = getattr(aircraft, "up", 900.0), 0.0       # ft/min the engine has been seen to hold
        self._past = None           # a point behind the runway that we fly over to measure it
        self._seen = {}             # ground under us while over the runway: {metres along it // 10: ft}
        self._uphill = 0.0          # how the runway climbs, ft per metre
        self._tail = None           # tailwind on final, m/s, averaged over some seconds
        self._refused = 0           # approaches broken off because the runway is too short in this wind
        self._on_path = False       # on final: reached the glide path
        self._gear_up_later, self._rising = False, 0.0
        self._hills, self._looked = [], -99.0       # [(place, ft)] of the high ground seen around the airport
        self._before_hills = None       # the circuit's altitude before a hill made it higher
        self._turned_down = set()   # runways ATC wanted that are too short
        self._holding = False       # circle over the airport, do not land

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
            self.out.gear_down = False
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
        # Climb no steeper than the engine can hold the climb speed; high up that is not much.
        over, dt = s.ias - self.ac.climb, clamp(s.t - self._rate_t, 0.0, 0.5)
        self._rate, self._rate_t = clamp(self._rate + 3.0 * over * dt, 100.0, getattr(self.ac, "up", 900.0)), s.t
        up = clamp(self._rate + 60.0 * over, 0.0, getattr(self.ac, "up", 900.0))
        return Target(self._heading_for(s, self._track), self._alt_goal, up, nav=self._by_gps(s))

    WIND_SETTLE = 20.0          # s
    _wind = None                # m/s towards north and east, and the time

    def _heading_for(self, s, track):
        """The heading that gives this track in the wind. From the angle between nose and track of this moment it would change
        with every turn: with 20 kt on the nose at Shenyang the autopilot chased it 25 degrees to either side."""
        air, a = max(s.tas * KT, 20.0), math.radians(s.hdg)
        now = s.vn - air * math.cos(a), s.ve - air * math.sin(a)
        if self._wind is None or s.t - self._wind[2] > 60.0:
            self._wind = (*now, s.t)
        k = min(1.0, (s.t - self._wind[2]) / self.WIND_SETTLE)
        self._wind = (*(w + k * (n - w) for w, n in zip(self._wind, now)), s.t)
        a = math.radians(track)
        across = self._wind[1] * math.cos(a) - self._wind[0] * math.sin(a)      # towards the right of the track
        return (track - math.degrees(math.asin(clamp(across / air, -0.5, 0.5)))) % 360

    def _by_gps(self, s):
        """NAV as long as we are under way: not on a heading from ATC, and not for the last turns before the landing.
        While we may not land yet, that is until we are over the airport."""
        return bool(self.m.gps and self._arriving and not self._vector and not self.go_arounds
                    and (math.hypot(*self._to_xy(s.lat, s.lon)) > 15000.0 or self._over in self._via and self._waits(s)))

    # ---- what ATC may change

    def _use_runway(self, runway):
        self.lat0, self.lon0, self.course = runway.lat, runway.lon, runway.heading
        self.alt0, self.aim, self._length, self._usual_aim = runway.alt, runway.aim, runway.length, None
        self.glide, self._papi = math.tan(math.radians(self.m.glide)) if self.m.glide else GLIDE, ()
        self._grip = self.ON_GRASS if runway.soft else 1.0
        self._normal = self._normal or (self.ac.approach, self.ac.brakes)
        (self.ac.approach, self.ac.brakes), self._short = self._normal, False
        if runway.papi and self.FLATTEST <= runway.papi[1] <= self.STEEPEST:
            before = self.aim, self.too_short()
            self.aim, self._papi = max(runway.papi[0], 100.0), tuple(runway.papi)
            self.glide = math.tan(math.radians(max(runway.papi[1], self.m.glide)))
            if self.too_short() and not before[1]:      # the same angle, but touch down earlier
                self.aim = before[0]
        if getattr(self.ac, "turboprop", False) and self.too_short():
            self._land_short()

    def _land_short(self, tail=0.0, thin=None):
        """Touch down right behind the start of the runway and brake at once with all there is; slower too, if that is
        not enough: a heavy Caravan then drops onto the runway. Only if it makes the runway long enough."""
        before = self.aim, self.ac.approach, self.ac.brakes
        self._short, self.aim, self.ac.brakes = True, min(self.aim, self.SHORT_AIM), max(self.ac.brakes, self.SHORT_BRAKES)
        if self.too_short(tail, thin):
            self.ac.approach = min(self.ac.approach, max(1.3 * self.ac.vs0, 1.15 * self.ac.vs1))
        if self.too_short(tail, thin):
            self._short, (self.aim, self.ac.approach, self.ac.brakes) = False, before
        else:
            spare = (self._length - self.landing_distance(tail, thin)) / self.SPARE
            self.aim = max(self.aim, min(before[0], self.SHORT_FAR, self.aim + spare))
            self.log(f"  a short runway, {self._length:.0f} m: aiming {self.aim:.0f} m behind its start at {self.ac.approach:.0f} kt and braking hard")

    # ---- is the runway long enough?

    def landing_distance(self, tail=0.0, thin=None):
        """Metres of runway we need, from its start to standing still, with something to spare. tail: tailwind, m/s;
        thin: true airspeed over indicated, else worked out from the height of the runway."""
        thin = thin or (1.0 - 6.8756e-6 * clamp(self.alt0, 0.0, 20000.0)) ** -2.128
        tail *= 1.5 if tail > 0 else 0.5        # as airlines reckon: it may be worse near the ground than up here
        air = 0.95 * self.ac.approach * KT * thin
        speed = max(air + tail, 5.0)
        way = self.aim + (self.SHORT_AFTER if self._short else self.FLOAT + self.BRAKES_AFTER) * speed
        while speed > 0:
            slowing = self._grip * self.ac.brakes + self.ac.drag * max(speed - tail, 0.0) ** 2 + G * self._uphill * FT
            way += speed * 0.05
            speed -= max(slowing, 0.2) * 0.05
        return self.SPARE * way

    def too_short(self, tail=0.0, thin=None):
        """Why we cannot land on this runway, or an empty text."""
        if self.m.any_length or not self._length:
            return ""
        need = self.landing_distance(tail, thin)
        if need <= self._length:
            return ""
        blow = f"with {abs(tail) / KT:.0f} kt of {'tailwind' if tail > 0 else 'headwind'}" if abs(tail) > KT / 2 else "without wind"
        return f"landing needs {need:.0f} m of runway {blow}, there are {self._length:.0f} m"

    def why_not(self, runway):
        """The same for another runway, before we choose it; nothing is known of the wind there."""
        trial = copy.copy(self)
        trial.ac, trial._uphill = copy.copy(self.ac), 0.0
        trial.log = lambda text: None
        trial._use_runway(runway)
        return trial.too_short()

    def _watch_wind(self, s, dt):
        """The tailwind on final: how much faster we move over the ground than through the air."""
        a = math.radians(self.course)
        over_ground = s.vn * math.cos(a) + s.ve * math.sin(a)
        through_air = s.tas * KT * math.cos(math.radians(self._gamma(s))) * math.cos(math.radians(wrap(s.hdg - self.course)))
        now = over_ground - through_air
        self._tail = now if self._tail is None else self._tail + (now - self._tail) * min(1.0, dt / 6.0)

    def allow_descent(self):
        if self.m.wait_for_atc and not self._may_descend and self.phase and not self.airborne_start:
            self._may_descend = True
            self.log("  ATC lets us come down")

    def allow_landing(self):
        if self.m.wait_to_land and not self._may_land and self.phase and self._arriving:
            self._may_land = True
            self.log("  ATC lets us land")

    def _waits(self, s):
        return self.m.wait_to_land and self._arriving and not self._may_land or self._waits_high(s)

    def _waits_high(self, s):
        """Too high to land, because ATC did not let us come down or did so late: circle, do not turn in."""
        return self.m.wait_for_atc and self._arriving and s.alt > self.alt0 + self.m.arrive_at + 300.0

    def assign_altitude(self, alt):
        s = self._last
        if self.airborne_start:
            if not 500 < alt - (s.alt - s.agl) < 15000:
                return self.log(f"  ATC altitude {alt:.0f} ft ignored: not safe here")
        # Going up is safe wherever we land: Kunming lies at 6,100 ft, and "Climb to 1500m" on the way there was refused.
        elif self.phase not in ("TAKEOFF", "CLIMB", "CIRCUIT") or not (-99999 if s.alt + 200 < alt else 1200 if self.m.destination else 500) < alt - self.alt0 < (self.HIGHEST if self.m.destination else 6000):
            return self.log(f"  ATC altitude {alt:.0f} ft not flown in {self.phase}")
        floor = self.m.safe_alt or (0.0 if self._may_descend else self.m.cruise_alt)
        if self.m.safe_until and self._arriving and (math.hypot(*self._to_xy(s.lat, s.lon))
                                                     < math.hypot(*self._to_xy(*self.m.safe_until))):
            floor = 0.0
        if self.m.ifr and self.m.safe_alt and not self._descended and 0 < alt < floor - 50 and self.pattern_alt > floor + 50:
            self.log(f"  ATC altitude {alt:.0f} ft is below the safe altitude of this route: staying at {floor:.0f} ft")
            alt = floor
        if self.m.destination and not self._descended and alt < floor - 50:
            # The game also reports the heights of its own flight plan here, and that knows no mountains.
            return self.log(f"  ATC altitude {alt:.0f} ft not flown: below " + ("the safe altitude of this route" if self.m.safe_alt else "the cruising altitude that was chosen"))
        if (self._descended or not self.m.destination) and self.m.firm_circuit and alt < self.alt0 + self.m.pattern_height - 50:
            return self.log(f"  ATC altitude {alt:.0f} ft not flown: below the circuit height that was chosen")
        hills = self._clear_of_hills()[1]
        if self.phase == "CIRCUIT" and self.go_arounds and alt < hills:
            return self.log(f"  ATC altitude {alt:.0f} ft not flown: too low over the hills here")
        if abs(alt - self.pattern_alt) < 50:
            return
        # The centre still believes in the climb before the Career's skip. At Hamamatsu it sent us back up to 2,100 ft each time
        # we came down for the last turn, which meant one circle after the other; the landing is what the mission waits for.
        if self.m.short and self.m.destination and alt > self.pattern_alt:
            return self.log(f"  ATC altitude {alt:.0f} ft not flown: this close we do not climb again")
        self._ordered = True
        self.log(f"  flying ATC's altitude, {alt:.0f} ft")
        self.pattern_alt = alt
        if self.phase == "CIRCUIT" and len(self._legs) > 1:
            self._rejoin(s, straight_on=True)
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
        why = self.why_not(runway)
        if why:
            if name not in self._turned_down:
                self._turned_down.add(name)
                self.log(f"  ATC wants runway {name}, but {why}: not going there")
            return
        self.log(f"  ATC wants runway {name}: joining its circuit")
        self._refused, self._holding, self._uphill = 0, False, 0.0
        height = self.pattern_alt - self.alt0
        self._use_runway(runway)
        self.pattern_alt = runway.alt + height
        self._rejoin(s)
        if self.phase == "CLIMB":
            self._enter("CIRCUIT", s)

    def assign_heading(self, heading):
        if self.phase != "CIRCUIT":
            return self.log(f"  ATC heading not flown in {self.phase}")
        if self.m.short and self.m.destination:     # after the Career's skip the radio window showed the orders of the climb again
            return self.log(f"  ATC heading {heading:.0f} true not flown: this close we follow the game's route")
        self.log(f"  flying ATC's heading, {heading:.0f} true")
        self._vector = (heading, self._last.t + (240.0 if self.m.ifr else 90.0))

    def own_navigation(self):
        """ATC lets us find the way ourselves again."""
        if self._vector:
            self._vector = (self._vector[0], self._last.t)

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

    def _low(self):
        """Where the last turn is flown, ft MSL."""
        return min(self.pattern_alt, self.alt0 + self.LOW) if self.m.near and not self.m.destination else self.pattern_alt

    def _circuit_shape(self, alt=None):
        """Downwind offset, turn radius, and where to turn base for a final long enough to settle on."""
        side = 1.0 if self.m.right_pattern else -1.0
        low = self._low()
        near = low < self.pattern_alt or self.m.short and bool(self.m.destination)
        speed = self.ac.pattern * KT + (5.0 if near else 10.0)
        radius = speed ** 2 / (G * math.tan(math.radians(25 if near else 20)))
        off = side * (max(1400.0, 2.4 * radius) if near else max(1852.0, 3.2 * radius))
        intercept = ((alt or low) - self.alt0) * FT / self.glide
        return off, radius, self.aim - intercept - (max(1100.0, 2.0 * radius) if near else max(1700.0, 2.5 * radius))

    def _to_base(self, start, base_x, off):
        """The legs from the downwind leg to the start of the final."""
        alt, low = self.pattern_alt, self._low()
        abeam = (self.aim, off)
        if low < alt and start[0] > abeam[0] + 500.0:
            legs = [(start, abeam, alt), (abeam, (base_x, off), low)]
        else:
            legs = [(start, (base_x, off), low)]
        return legs + [((base_x, off), (base_x, 0.0), low)]

    def _cruise(self):
        return self.m.cruise_alt or self.m.destination.alt + self.m.arrive_at

    def _come_down(self, s):
        """Leave a high cruising altitude in time to be at circuit height before the last turn."""
        if self.m.wait_for_atc and not self._may_descend:
            return
        low = self.alt0 + self.m.arrive_at
        if self._limits and self._step_down(s, low):
            return
        if self._descended or not self._arriving or self.go_arounds or self.pattern_alt < low + 300.0:
            return
        path = [self._to_xy(s.lat, s.lon), *self._via, (self._circuit_shape(low)[2], 0.0)]
        left = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
        steep = self.STEEP_IFR if self.m.ifr else 140.0      # ft per km, shallower than final; leaves ATC time to say it first
        steep = min(steep, self.SINK / (0.06 * max(math.hypot(s.ve, s.vn), 30.0)))     # with 60 kt behind us it takes longer
        if left < (self.pattern_alt - low) / steep * 1000.0 + self.SLOWING:
            self._descended, self.pattern_alt = True, low
            self._rejoin(s)
            self.log(f"[{s.t - self.t0:6.0f}s]   descending to {low:.0f} ft, {left / 1000:.0f} km before the last turn")

    def _limits_ahead(self, s):
        """[(m to fly, low, high)] for the points ahead that we must not pass above some altitude."""
        out, away, here = [], 0.0, self._to_xy(s.lat, s.lon)
        for there in self._via:
            away, here = away + math.dist(here, there), there
            if self._limits.get(there, (0, 0))[1]:
                out.append((away, *self._limits[there]))
        return out

    def _step_down(self, s, low):
        """Come down by the altitudes of the route: always to the highest floor that is still ahead. True while they lead."""
        ahead = self._limits_ahead(s)
        if self._descended or not self._arriving or self.go_arounds or not ahead:
            return False
        if not self._stepping and any(away < (self.pattern_alt - high) / self.STEP * 1000.0 + 5000.0 for away, _, high in ahead
                                      if high < self.pattern_alt):
            self._stepping = True
        floor = max(low, *(self._limits.get(there, (0, 0))[0] for there in self._via))
        if self._stepping and floor < self.pattern_alt - 50.0:
            self.pattern_alt = floor
            self._legs = [(a, b, floor) for a, b, _ in self._legs]
            self.log(f"[{s.t - self.t0:6.0f}s]   down to {floor:.0f} ft, as the route wants")
        return True

    def _begin_route(self, s):
        """Leave for the destination: from now on its runway is the one we measure from."""
        self._arriving = True
        self._use_runway(self.m.destination)
        if not self.phase:
            self.pattern_alt = self._cruise()
        elif not (self.m.ifr and self._ordered):        # else ATC says when we may go higher
            self.pattern_alt = max(self.pattern_alt, self._cruise())
        self._via = [self._to_xy(lat, lon) for lat, lon in self.m.waypoints]
        self._limits = dict(zip(self._via, self.m.limits)) if len(self.m.limits) == len(self._via) else {}
        if self.m.survey:       # along the runway, with room to settle before it and to turn after it
            self._past = ((self._length or 2000.0) + 1500.0, 0.0)
            self._via += [(-20000.0, 0.0), self._past]
            self.log("  the height of the runway is in doubt: flying over it first, to measure")
        if self.m.wait_to_land:
            self._over = (self._length or 2000.0) / 2.0, 0.0
            self._via.append(self._over)
            self.log("  over the airport first; landing when ATC allows it")
        self._rejoin(s)
        self.log(f"  on the way to the destination, {math.hypot(*self._to_xy(s.lat, s.lon)) / 1000:.0f} km")

    def new_route(self, points, limits=()):
        """ATC has cleared us along another route than the one we left with. True if we now fly that one. At Chofu, which
        one leaves without a flight plan, the game drew the way round Tokyo only after the clearance in the air."""
        here = self._last
        if not (points and here and self._arriving and self._via) or self.go_arounds or self._vector or self.phase != "CIRCUIT":
            return False
        known = [self._to_xy(*p) for p in self.m.waypoints]
        way = [self._to_xy(*p) for p in points]
        if all(any(math.dist(a, b) < 500.0 for b in known) for a in way):
            return False
        ends = [p for p in self._via if p not in known]        # over the airport, or along its runway
        self.m.waypoints, self.m.limits = list(points), list(limits)
        self._limits = dict(zip(way, limits)) if len(limits) == len(way) else {}
        self._via = way + ends
        self._rejoin(here)
        self.log(f"  a new route from ATC, {len(way)} points: following that one")
        return True

    def _clear_of_hills(self):
        """(highest ground seen, the lowest altitude to fly over it), ft. Not so far above low hills: with 2,000 ft
        over the 420 ft of Shenyang the circuit was so high that the final began 16 km out."""
        highest = max((g for _, g in self._hills), default=-9999.0)
        return highest, highest + clamp(4.0 * (highest - self.alt0), *self.OVER_HILLS)

    def _above_the_hills(self, s):
        """Stay well above the highest ground seen around here: where one hill was, the next may be higher (at Changnyeong
        the hills began at 1100 ft, and the mountain behind them was too steep to climb over once it was below us)."""
        if s.t < self._looked + 1.0 or s.agl <= 0.0 or self._ordered and not self.go_arounds:
            return
        self._looked, ground, here = s.t, s.alt - s.agl, self._to_xy(s.lat, s.lon)
        if math.hypot(*here) > 40000.0:
            return
        # Those near the way that is left count too: we shall come back to them.
        left = [(here, here)] + [leg[:2] for leg in self._legs]
        self._hills = [(p, g) for p, g in self._hills
                       if math.dist(p, here) < 10000.0 or self._before_hills is None or any(self._beside(p, a, b) < 5000.0 for a, b in left)]
        if ground > self.alt0 + 300.0:
            self._hills.append((here, ground))
        highest, need = self._clear_of_hills()
        if self.m.firm_circuit and self.pattern_alt > highest + 1000.0:
            return      # a height somebody chose for this place: every change begins the circuit anew
        if need > self.pattern_alt + 50.0:
            # A higher circuit is a longer one, and may only reach the next, higher hill (at Matsuyama four times round,
            # 55 minutes): about to turn in, and well above this hill, we turn in.
            if self._turning_in(here) and s.alt > highest + 1000.0:
                return
            if self._before_hills is None:
                self._before_hills = self.pattern_alt
            self.pattern_alt = need + 300.0         # not again for every few feet
            self.log(f"[{s.t - self.t0:6.0f}s]   hills up to {highest:.0f} ft here: up to {self.pattern_alt:.0f} ft")
            self._rejoin(s)
        elif self._before_hills is not None and max(self._before_hills, need + 300.0) < self.pattern_alt - 200.0:
            self._lower_again(s, here, max(self._before_hills, need + 300.0))

    @staticmethod
    def _beside(p, a, b):
        """How far p is from the way from a to b, m."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        k = clamp(((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / max(dx * dx + dy * dy, 1.0), 0.0, 1.0)
        return math.dist(p, (a[0] + k * dx, a[1] + k * dy))

    def _base_leg(self):
        """The last leg, if it is the one across to the start of the final."""
        return self._legs[-1] if self._legs and abs(self._legs[-1][0][0] - self._legs[-1][1][0]) < 1.0 else None

    def _turning_in(self, here):
        base = self._base_leg()
        return bool(base) and (len(self._legs) == 1 or len(self._legs) == 2 and math.dist(here, base[0]) < 2500.0)

    def _lower_again(self, s, here, alt):
        """The hills are behind us: back to the lower circuit, which turns in earlier, if that turn is still well ahead."""
        base, x = self._base_leg(), self._circuit_shape(alt)[2]
        if not base or len(self._legs) < 2 or self.go_arounds or here[0] < x + 3000.0:
            return
        corner = (x, base[0][1])
        start = self._legs[-2][0]
        if abs(start[1] - corner[1]) > 1.0 and len(self._legs) == 2:       # not along the runway: from here
            start = here
        self.pattern_alt = alt
        self._legs = [(a, b, alt) for a, b, _ in self._legs[:-2]] + [(start, corner, alt), (corner, (x, 0.0), alt)]
        self.log(f"[{s.t - self.t0:6.0f}s]   past the hills: down to {alt:.0f} ft")

    def _measure_runway(self, s):
        """While we fly along over the runway, note the height of the ground; past it, go by what was seen."""
        if not self.m.survey or not self._arriving or not self._length:
            return
        x, y = self._to_xy(s.lat, s.lon)
        if 0.0 <= x <= self._length and abs(y) < 100.0:
            self._seen[int(x // 10)] = s.alt - s.agl
        elif x > self._length and self._seen:
            seen, self._seen = self._seen, {}
            if len(seen) * 10 < 0.5 * self._length:
                return self.log("  saw too little of the runway to measure it")
            for _ in range(2):          # a straight line through it, then again without what stands out
                n, mx, my = len(seen), sum(seen) / len(seen), sum(seen.values()) / len(seen)
                rise = sum((k - mx) * (v - my) for k, v in seen.items()) / sum((k - mx) ** 2 for k in seen)
                seen = {k: v for k, v in seen.items() if abs(v - my - rise * (k - mx)) < 15.0} or seen
            at = lambda x: my + rise * ((x - 5.0) / 10.0 - mx)
            if abs(rise / 10.0 * FT) > 0.05:
                return self.log("  what was measured over the runway cannot be a runway")
            self.log(f"  measured the runway: {at(0):.0f} ft where it starts, {at(self._length):.0f} ft at its end, "
                     f"{at(self.aim):.0f} ft where we touch down (thought: {self.alt0:.0f})")
            self.alt0, self._uphill, self.m.survey = at(self.aim), rise / 10.0, False

    def _rejoin(self, s, straight_on=False):
        """Plan again from here, to the present altitude and runway. straight_on: if we fly the downwind leg already, stay on it."""
        if not self._arriving or self.go_arounds:
            return self._join_circuit(s)
        here, alt = self._to_xy(s.lat, s.lon), self.pattern_alt
        self._legs = []
        for there in self._via:
            if there == self._past:         # along the middle of the runway, wherever we come from
                here = (min(here[0], 0.0) - 1000.0, 0.0)
            self._legs.append((here, there, alt))
            here = there
        # Come in on the side we are on: straight to base if that is ahead, else over the downwind leg.
        if abs(here[1]) > 500:
            self.m.right_pattern = here[1] > 0
        off, radius, base_x = self._circuit_shape()
        if abs(here[1]) < 1500 and here[0] < base_x - 1500:
            self._legs.append((here, (base_x, 0.0), alt))
            return
        away = straight_on and abs(wrap(math.degrees(math.atan2(s.ve, s.vn)) - self.course)) > 120
        if away and not self._via and here[0] > base_x + 1000 and abs(here[1]) > 0.5 * abs(off):
            corner = (base_x, off)          # on the downwind leg already: at Battambang a new altitude cost a whole extra circle
            self._legs.append((here, corner, alt))
        elif here[0] < base_x + 3000 and abs(here[1]) > 0.8 * abs(off):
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
            self._legs = self._to_base((x, off), base_x, off)
        else:
            entry = (max(self.aim, base_x + 4 * radius), off)
            self._legs = [((x, y), entry, alt)] + self._to_base(entry, base_x, off)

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
        self._legs += self._to_base(entry, base_x, off)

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
        return clamp((self.ac.usual / max(s.ias, 20.0)) ** 2, 0.35, 2.2)

    def _hold_pitch(self, s, dt, target):
        k = self._authority(s) * self.ac.pitch_gain * self._calm
        err = target - s.pitch
        self._int_pitch = clamp(self._int_pitch + self.PITCH_I * k * err * dt, -0.8, 0.8)
        self.out.elevator = clamp(k * (self.PITCH_P * err - self.PITCH_D * self._q) + self._int_pitch, -1.0, 1.0)
        self._calm_down(s, dt)
        if abs(self._int_pitch) > self.TRIM_FROM and s.t - self._trim_time > self.TRIM_WAIT and not s.on_ground:
            self.out.trim = 1 if self._int_pitch > 0 else -1
            self._trim_time = s.t

    def _calm_down(self, s, dt):
        """Too strong a hand on a quick aircraft shakes it: the stick goes to and fro several times a second. Then use less."""
        step, self._stick = self.out.elevator - self._stick, self.out.elevator
        turned = step * self._stroke < 0
        self._stroke = step or self._stroke
        a = min(1.0, dt / 1.5)
        self._stir += a * (abs(step) / dt - self._stir)         # full strokes per second
        self._turns += a * (turned / dt - self._turns)          # and how often it turns back
        if s.on_ground:
            self._stir = self._turns = 0.0
        elif self._stir > self.SHAKING and self._turns > 3.0:
            self._calm = max(0.25, self._calm * math.exp(-0.5 * dt))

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
        raw = self.SPEED_P * err - self.SPEED_D * clamp(accel, -4, 4) + self._thr_int
        if 0.0 < raw < self._cap or raw * err < 0 or (raw >= self._cap and err < 0):
            self._thr_int = clamp(self._thr_int + self.SPEED_I * err * dt, 0.0, 1.0)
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
            # Near the ground height comes before speed: a PC-12 levelled off at 60 ft to speed up, and flew into the trees.
            near = clamp((1000.0 - s.agl) / 500.0, 0.0, 1.0)
            least = clamp(80.0 * (s.ias - 1.2 * self.ac.vs1) + 60.0 * clamp(accel, -4, 0), 100.0, 1200.0) * near
            wanted = clamp((s.ias - self.ac.climb) * 90.0 + 60.0 * clamp(accel, -4, 4) + 700.0, max(100.0, least), 2500.0)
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
        aim = self.course - clamp(1.5 * x_y[1] * 20.0 / max(s.ias, 20.0), -12.0, 12.0)
        err = wrap(aim - s.hdg)
        # A wind from the side turns the nose into it all the time: a heavy Caravan drifted 19 m in 15 kt of it.
        self._int_nose = clamp(self._int_nose + 0.03 * err * clamp(s.t - self._last.t, 0.0, 0.1), -0.4, 0.4) if s.ias > 20 else 0.0
        k = clamp(35.0 / max(s.ias, 20.0), 0.35, 1.0)
        self.out.rudder = clamp(k * (0.06 * err - 0.05 * self._r) + self._int_nose, -1.0, 1.0)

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
        settle = self.SETTLE_LOW if self.phase == "FLARE" else self.SETTLE
        self._alpha += dt / (dt + settle) * (clamp(s.pitch - self._gamma(s), -5, 14) - self._alpha)
        self._limit_torque(s, dt)
        getattr(self, "_do_" + self.phase.lower())(s, dt)
        self.out.autopilot = self._autopilot_target(s)
        if self._gear_up_later and s.agl > 150.0 and self.phase in ("CLIMB", "CIRCUIT"):
            self._gear_up_later = self.out.gear_down = False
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
            if self.ac.turboprop and 0.0 < s.torque < 45.0 and s.t - self._phase_t > 12.0 and self.out.throttle > 0.9:
                self.log(f"  takeoff rejected: full power asked, but the engine gives only {s.torque:.0f}%")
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
        if self.go_arounds and s.on_ground and s.ias < 0.95 * self.ac.vs0:      # it sank onto the runway all the same
            self.log("  on the runway after all: stopping here")
            self.touchdown = (self._last.vs, *self._to_xy(s.lat, s.lon))
            return self._enter("ROLLOUT", s)
        self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0), max_bank=15.0)
        self._hold_altitude(s, dt, self.pattern_alt, self.ac.pattern)
        height = s.alt - self.alt0
        if height > 400 and s.ias > 1.25 * self.ac.vs1:
            self.out.flaps = 0
        if height > max(0.7 * self.m.pattern_height, self.m.straight):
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
        if (len(self._legs) > 1 or self.phase == "CIRCUIT") and b != self._past:      # turn early, but not off the runway we measure
            nxt = self._legs[1][:2] if len(self._legs) > 1 else ((b[0], 0.0), (self.aim, 0.0))
            turn = abs(wrap(math.degrees(math.atan2(nxt[1][1] - nxt[0][1], nxt[1][0] - nxt[0][0])
                                         - math.atan2(b[1] - a[1], b[0] - a[0]))))
            speed_ms = math.hypot(s.ve, s.vn)
            radius = speed_ms ** 2 / (G * math.tan(math.radians(20)))
            if self._via and turn > 100:        # nearly back the way we came: over the point first, or it is never reached
                lead += 1.5 * speed_ms
            elif nxt[1] != self._past or turn < 100:      # turning back towards the runway we measure: use all the room there is
                lead += radius * math.tan(math.radians(min(turn, 120) / 2)) + 1.5 * speed_ms
        if b == self._over:         # right over it, and only then turn
            lead = 0.0
        if left < lead:
            if b == self._over:
                x, y = self._to_xy(s.lat, s.lon)
                self._over = None
                self.log(f"[{s.t - self.t0:6.0f}s]   over the airport at {s.alt:.0f} ft, {math.dist((x, y), b):.0f} m from its middle")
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
            here = math.hypot(*self._to_xy(s.lat, s.lon))
            while self._via and math.hypot(*self._via[0]) > here:       # led past it
                self._via.pop(0)
            self._rejoin(s)
        self._measure_runway(s)
        self._come_down(s)
        self._above_the_hills(s)
        self._fly_legs(s, dt, self._circuit_speed(s, len(self._legs) == 1 and not self._holding and not self._waits(s)))
        if not self._legs and self._waits(s):
            self._join_circuit(s)
            self.log(f"[{s.t - self.t0:6.0f}s]   circling at {s.alt:.0f} ft: " + ("ATC has not cleared us to land" if not self._waits_high(s) else
                                                                               "coming down" if self._may_descend else "ATC has not let us come down"))
        elif not self._legs and self._holding:
            self._join_circuit(s)
        elif not self._legs:
            self.out.gear_down = True
            self._tail = None
            self._enter("FINAL", s)

    def _far_out(self, s):
        """On the way to another airport, level, with time left to slow down before the last turn."""
        if not self._arriving or self._descended or self.go_arounds or self._vector or s.flaps or abs(s.alt - self.pattern_alt) > 500.0:
            return False        # by the altimeter 14,000 ft were 13,600
        path = [self._to_xy(s.lat, s.lon), *(b for _, b, _ in self._legs)]
        return sum(math.dist(a, b) for a, b in zip(path, path[1:])) > 12000.0

    def _circuit_speed(self, s, on_base):
        """Gear and flaps for this part of the circuit; returns the speed to fly."""
        if not on_base:
            return self.ac.cruise if self._far_out(s) else self.ac.pattern
        self.out.gear_down = True
        if s.ias < 1.7 * self.ac.vs1:
            self.out.flaps = min(1, self.ac.flap_notches)
        return 0.5 * (self.ac.pattern + self.ac.approach)

    def _final_speed(self, s, height):
        """The same on final."""
        if not self._on_path:
            return 0.5 * (self.ac.usual + self.ac.approach)
        notches = self.ac.flap_notches
        self.out.flaps = notches if height < 800 else max(self.out.flaps, (notches + 1) // 2)
        return self.ac.approach if height < 800 else 0.5 * (self.ac.usual + self.ac.approach)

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
        error = dist * self.glide / FT - height       # + = below the glide path
        if error > 60 and height > 500 and not self._on_path:
            self._hold_vs(s, dt, clamp(5.0 * (self._low() - s.alt), -500, 500))    # level until we meet it
        else:
            self._on_path = True
            slope = -gs * self.glide / FT * 60.0
            self._hold_vs(s, dt, clamp(slope + self.PATH_GAIN * error, 2.0 * slope, 100.0))
        self._hold_speed(s, dt, self._final_speed(s, height))
        self._watch_wind(s, dt)
        self._watch_papi(s, x, height)
        # Long enough in still air, but not with the wind from behind (Hangzhou, 1,194 m with 7 kt): land short instead
        # of going around. Settled up here, where there is time to come down to the nearer point.
        if self._on_path and height > 500 and getattr(self.ac, "turboprop", False) and not self._short:
            thin = s.tas / max(s.ias, 20.0)
            if self.too_short(self._tail, thin):
                self._land_short(self._tail, thin)
                if self._short:
                    self.log(f"  because of {self._tail / KT:.0f} kt from behind")
        # At Seething it blew 23 kt from behind at 1,600 ft and next to nothing on the ground: a light aircraft can wait and see.
        if self._on_path and s.agl > 60 and height < (300 if self.ac.approach < 95 else 1500):
            why = self.too_short(self._tail, s.tas / max(s.ias, 20.0))
            if why:
                self._refused += 1
                self._holding = self._refused >= 2
                self._go_around(s, why)
                if self._holding:
                    self.log("  NOT LANDING HERE: circling over the airport. Take over with Ctrl+Alt+Q, or let ATC give another runway")
                return
        # Near the ground, but not just over a ridge on the way (Stara Ves: 190 ft above one, 850 ft above the runway).
        if 100 < s.agl < 200 and height < 400 and not (abs(y) < 25 and abs(error) < 60 and abs(s.bank) < 12
                                      and -8 < s.ias - self.ac.approach < 20):
            self._go_around(s, f"not stable: {y:+.0f} m sideways, {-error:+.0f} ft on the path, {s.ias:.0f} kt, bank {s.bank:+.0f}")
            self._aim_deeper()
        elif height < 400 and s.agl < clamp((self._uphill * gs - s.vs / 60.0) * self.FLARE_TIME, *self.FLARE_HEIGHTS):      # the faster the sink, the earlier the flare
            self._flare_vs, self._flare_h = s.vs, max(s.agl, 15.0)
            self._rising = self._uphill * gs * 60.0
            self._enter("FLARE", s)

    def _watch_papi(self, s, x, height):
        """What the four lights beside the runway show from here. Worked out from where we are, not seen."""
        if not self._papi or s.t - self._lights_t < 5.0 or self._papi[0] - x < 300.0:
            return
        angle = math.degrees(math.atan2(height * FT, self._papi[0] - x))
        white = sum(angle > self._papi[1] + step for step in (-0.5, -1 / 6, 1 / 6, 0.5))
        if white != self._lights:
            self._lights, self._lights_t = white, s.t
            word = ("far too low", "a little low", "on the glide path", "a little high", "far too high")[white]
            self.log(f"  PAPI: {white} white, {4 - white} red, {word} ({angle:.1f} degrees at {height:.0f} ft)")

    def _go_around(self, s, why):
        self.log(f"  going around ({why})")
        self.go_arounds += 1
        self._on_path = False
        self._climbing = True
        self._gear_up_later = s.agl < 150.0             # it may still touch the ground: the PC-12 came down on its belly
        self.out.gear_down = self.out.gear_down and self._gear_up_later
        self.out.flaps = min(1, self.ac.flap_notches)
        self._enter("CLIMB", s)

    DEEPER = 800.0      # m

    def _aim_deeper(self):
        """Something threw us off just before the runway, such as the wind behind a ridge. It is likely to be there the
        next time too: come in higher over that place, by touching down further along, as far as the runway allows."""
        usual = self._usual_aim = self._usual_aim or self.aim
        if not self._length or self.aim > usual or self._short:
            return
        for more in (self.DEEPER, 0.75 * self.DEEPER, 0.5 * self.DEEPER):
            self.aim = usual + more
            if not self.too_short(self._tail or 0.0) and self.aim < 0.5 * self._length:
                self.log(f"  next time aiming {more:.0f} m further along the runway, to be {more * self.glide / FT:.0f} ft higher before it")
                return
        self.aim = usual

    def _do_flare(self, s, dt):
        x, y = self._to_xy(s.lat, s.lon)
        self._follow(s, dt, (0.0, 0.0), (1000.0, 0.0), max_bank=6.0, gain=0.07)
        # Straighten the nose with the runway for the last few feet.
        if s.agl < 12:
            self.out.rudder = clamp(0.03 * wrap(self.course - s.hdg) - 0.03 * self._r, -0.5, 0.5)
        # Let the sink rate fade smoothly from what we arrived with to a gentle touchdown.
        # How fast the ground comes up to meet us, ft/min: seen now, as a runway not flown over before may fall away
        # (Stara Ves: 1.5% down; we flew along 17 ft above it until it was too late).
        if 0.0 < s.agl < 60.0 and self._last.agl > 0.0 and dt > 0.0:
            seen = clamp(s.vs - (s.agl - self._last.agl) / dt * 60.0, -400.0, 400.0)
            self._rising += clamp(dt / 0.8, 0.0, 1.0) * (seen - self._rising)
        rise = self._rising
        entry = min(self._flare_vs, -200.0)
        sink = self.SOFT + rise + (entry - self.SOFT - rise) * clamp(s.agl / self._flare_h, 0.0, 1.0)
        # Lead the target: speed is bleeding off, so lift needs more nose every second.
        sink += clamp(self.FLARE_LEAD * (sink - s.vs), -60.0, 350.0)
        nose_up = 2.0 * clamp(1.0 - s.agl / 8.0, 0.0, 1.0)      # never nose wheel first
        self._hold_vs(s, dt, sink, lo=nose_up - 1.0, hi=9.0)
        self._throttle(dt, 0.0, rate=self.FLARE_CUT)
        if s.on_ground:
            self.log(f"  touchdown: {self._last.vs:.0f} ft/min, {s.ias:.0f} kt, {y:+.1f} m from the centreline")
            self.touchdown = (self._last.vs, x, y)
            self._enter("ROLLOUT", s)
        elif x > (min(self.aim + 900.0, 0.42 * self._length) if self._short else self.aim + 900.0):
            self._go_around(s, "floated too far")

    def _do_rollout(self, s, dt):
        self.out.throttle = 0.0
        self.out.elevator += clamp(0.0 - self.out.elevator, -0.4 * dt, 0.4 * dt)
        self._hold_bank(s, dt, 0.0)
        self._steer_ground(s, self._to_xy(s.lat, s.lon))
        speed = math.hypot(s.ve, s.vn)
        self.out.ground_idle = s.on_ground
        if getattr(self.ac, "reverse", False):
            self.out.reverse = 1.0 if s.on_ground and speed > 10.0 else 0.0
        if s.on_ground and s.t - self._phase_t > (0.4 if self._short else 1.5):
            # Brake harder if the runway is running out.
            left = self._length - self._to_xy(s.lat, s.lon)[0] - 200.0 if self._length else 1e9
            most = 1.0 if speed ** 2 / 2.0 > self.HARD * max(left, 1.0) or self._short and self.ac.reverse else 0.6
            self.out.brake = min(most, self.out.brake + (1.0 if self._short else 0.25) * dt)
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
