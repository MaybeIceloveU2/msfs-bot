"""Run fly.py end to end against a pretend simulator that speaks SimConnect's names, units and signs."""
import contextlib
import io
import math
import os
import sys
import tempfile
import types
from concurrent.futures import ProcessPoolExecutor

import atc
from types import SimpleNamespace
import fly
import mission
from flight_model import Plane
from pilot import KT, Aircraft, Controls, Mission, Pilot
from test_pilot import GAME_CARAVAN, wind


def xy(plane, runway):
    """Metres along and to the right of a runway's start."""
    lat, lon, hdg = runway[:3]
    n, e, h = (plane.lat - lat) * 111132, (plane.lon - lon) * 111320 * math.cos(math.radians(lat)), math.radians(hdg)
    return n * math.cos(h) + e * math.sin(h), e * math.cos(h) - n * math.sin(h)


def at(along, right, hdg=70.0, lat=13.9, lon=100.6):
    h = math.radians(hdg)
    return (lat + (along * math.cos(h) - right * math.sin(h)) / 111132,
            lon + (along * math.sin(h) + right * math.cos(h)) / 111320 / math.cos(math.radians(lat)))


LENGTH, ZONE = 3000.0, 330.0
RUNWAYS = {"07L": (13.9, 100.6, 70.0), "07R": (*at(300, 1500), 70.0), "25R": (*at(LENGTH, 0), 250.0),
           "03L": (14.07, 100.42, 29.0)}      # another airport, 27 km to the north-west


class FakeSim:
    def __init__(self, human_at=None, dead_elevator=False, restart_at=None, fade=True, clear_at=0.0,
                 altitude=None, land_on=None, quick=False, talk=(), stick_noise=False, ap="works", gps=(), aloft=None, rotor=None, van=0, stuck=False, key_works=True, taxi_service=False, airport_list=False, cold=None, starts=True, lights=(), icy=False, **plane):
        # Parked as in the game: a little off the centreline, nose a few degrees off the runway.
        lat, lon = at(22, 2.4)
        nose = 74.4
        self.lights = lights        # the PAPI of the runway we start on
        self.cold, self.starts, self.start_at = cold, starts, None      # cold: parked, engine off; "arrows": the game shows its route
        if cold:
            (lat, lon), nose = at(700, -190), 340.0 if cold in ("nose in", "boxed in", "no tug") else 160.0
        self.plane = Plane(**{**GAME_CARAVAN, "lat": lat, "lon": lon, "hdg": nose, **plane})
        self.out_asked = self.off_asked = None      # when the bot asked for the way out, and for the take-off
        self.clear_at, self.altitude, self.land_on, self.talk = clear_at, altitude, land_on, list(talk)
        self.burning, self.map_asked = not cold, 0
        self.stuck = stuck          # two cars that stand at our nose and tail but seem to drive
        self.van, self.van_at, self.began = van, None, (lat, lon)      # stops in front of us on the way out, for so many seconds
        self.rotor = rotor          # (from, to, m along the runway; up to this height, m; deg/s): air that rolls us over
        self.avionics = {f"ELECTRICAL_LINE_AVIONICS_BUS_{n}_TO_PWR_BUS_DISTRIB": 0.0 for n in (1, 2)}
        self.tug_at = None          # since when the tug is there; it pushes after 6 s
        self.pushed = 0.0
        self.named_tower = cold != "own way"        # ground offers the right tower
        self.taxi_service, self.taxi_asked = taxi_service, None
        self.listing = "closed" if airport_list else "done"        # the menu first wants the airport picked
        self.stick_noise, self.heights, self.path = stick_noise, [], []
        self.answers, self.answered, self.window, self.opens, self.mhz = [], set(), False, 0, 118.2
        self.key_works, self.landing_asked = key_works, None
        self.error, self.latest = None, None        # this object is also the screen reader
        self.ice, self.warmed = dict.fromkeys(fly.PROP_ICE, 0.0) if icy else {}, 0
        self.c = Controls()         # what the surfaces really do
        self.asked = Controls()     # what the bot asked for
        self.fade = fade
        self.needle = 0.0
        self.lever = 15.0
        self.pedal = self.written = 0.0
        self.track = []
        self.stick = self.leftover = 0.0
        self.quick = quick      # a light aircraft: the stick acts almost at once
        self.pipe, self.wobble = [0.0] * (8 if quick else 12), []
        self.flying, self.touched = False, None
        self.quit, self.errors, self.app = False, [], "fake"
        self.clock, self.steps = 0.0, 0
        self.human_at, self.dead, self.restart_at = human_at, dead_elevator, restart_at
        self.vars, self.events, self.parking = {}, [], 1.0
        self.wanted = []
        self.ap, self.ap_time = ap, 0.0     # works / absent / deaf / quits
        self.panel = dict(ap_available=float(ap != "absent"), ap_master=0.0, ap_heading=0.0, ap_bug=0.0, ap_level=0.0,
                          ap_alt=0.0, ap_vs=0.0, ap_rate=0.0, ap_yaw=0.0, ap_nav=0.0, gps_route=float(bool(gps)),
                          gps_drives=1.0, gps_off=0.0, gps_course=0.0)
        self.strokes = []
        self.aloft = aloft      # a wind that is only up there
        self.gps, self.off_line = list(gps), []      # the route in the GPS
        if self.ap == "on":         # it already flies when the bot comes
            self.ap = "works"
            self.panel.update(ap_master=1.0, ap_heading=1.0, ap_vs=1.0, ap_bug=float(nose), ap_alt=5000.0)
        self.robot = Pilot(Aircraft(self.plane.vs0, self.plane.vs1, flap_notches=2, calm=0.35 if quick else 1.0), log=lambda text: None)

    # The ground at the mission's destination: runway, one exit, a taxiway and two ramp spots, one taken.
    def airport(self, code):
        if code == "HERE" and (self.cold or self.lights):
            lat, lon = at(LENGTH / 2, 0)
            return dict(lat=lat, lon=lon, runways=[dict(lat=lat, lon=lon, heading=70.0, length=LENGTH, width=50.0,
                                                        ends=((7, 1), (25, 2)), papi=[self.lights, ()])])
        if code != "THERE":
            return None
        lat, lon = at(LENGTH / 2, 0, *RUNWAYS["03L"][2:], *RUNWAYS["03L"][:2])
        return dict(lat=lat, lon=lon, runways=[dict(lat=lat, lon=lon, heading=29.0, length=LENGTH, width=50.0)])

    def taxiways(self, code):
        self.map_asked += 1
        if self.map_asked == 1:
            return None         # as the game does now and then
        a, h = self.airport(code), math.radians(29.0 if code == "THERE" else 70.0)
        def p(along, right):
            along -= LENGTH / 2
            return along * math.sin(h) + right * math.cos(h), along * math.cos(h) - right * math.sin(h)
        if code == "HERE":      # a taxiway beside the runway with an exit at each end, and one spot
            points = [p(0, 0), p(60, 0), p(LENGTH - 60, 0), p(60, -60), p(60, -150), p(700, -150), p(LENGTH - 60, -150), p(LENGTH - 60, -60)]
            paths = [(2, 0, 1), (2, 1, 2), (1, 1, 3), (1, 3, 4), (1, 4, 5), (1, 5, 6), (1, 6, 7), (1, 7, 2), (3, 5, 0)]
            return dict(lat=a["lat"], lon=a["lon"], points=points, holds=[3, 7], paths=paths,
                        parking=[(*p(x, -190), 3, 15.0, 160.0, 1, i + 1)
                                 for i, x in enumerate((700, 670, 730) if self.cold in ("nose in", "boxed in", "no tug") else (700,))])
        self.spots = [p(1600, -205), p(1660, -205), p(1720, -205)]
        points = [p(0, 0), p(1150, 0), p(LENGTH, 0), p(1220, -20), p(1290, -70), p(1320, -100), p(1450, -120), p(1530, -170), p(1600, -170), p(1660, -170), p(1720, -170)]
        paths = [(2, 0, 1), (2, 1, 2), (4, 1, 3), (4, 3, 4), (4, 4, 5), (4, 5, 6), (4, 6, 7), (4, 7, 8), (4, 8, 9), (4, 9, 10), (3, 8, 0), (3, 9, 1), (3, 10, 2)]
        return dict(lat=a["lat"], lon=a["lon"], points=points, holds=[4], paths=paths,       # the line is 70 m from the middle
                    parking=[(*s, 3, 12.0, 299.0, 1, i + 1) for i, s in enumerate(self.spots)])

    around = {}

    def stations(self, code, kind):
        return {5: [122.5, 121.6], 6: [118.1]}[kind] if code == "THERE" else {5: [121.9], 6: [118.5, 118.7]}[kind]

    def tower(self, code):
        return self.stations(code, 6)[0]

    def saved_state(self):
        if self.cold and not self.touched:
            if self.cold != "no radio" and self.out_asked is None:
                return ""           # the game shows its route only once it was asked for
            return "TaxiRouteAirport=HERE\nTaxiRoute.0=8,8,1,0,-1\nTaxiRoute.1=4,5,1,0,-1\nTaxiRoute.2=3,4,1,0,-1\nParkingIndex=-1\n" if self.cold == "arrows" else ""
        if self.taxi_asked is None and self.taxi_service:      # first only off the runway
            return "TaxiRouteAirport=THERE\nTaxiRoute.0=2,1,2,0,-1\nTaxiRoute.1=3,3,2,0,-1\nTaxiRoute.2=4,4,2,0,-1\nParkingIndex=-1\n"
        if self.taxi_asked is None:
            return "ParkingIndex=-1\n"      # no taxi route from the game: the bot must find its own
        route = [(2, 1), (3, 3), (4, 4), (5, 5), (6, 6), (7, 7), (8, 8), (9, 9), (12, 10)]
        return ("TaxiRouteAirport=THERE\n" + "".join(f"TaxiRoute.{i}={p},{n},1,0,-1\n" for i, (p, n) in enumerate(route))
                + "ParkingIndex=2\n")

    def switches(self):
        return set(self.avionics) | set(self.ice) | {"ELECTRICAL_LINE_AVIONICS_BUS_1_TO_AVIONICS_BUS_2"}

    def switch(self, name):
        return self.avionics[name]

    def set_switch(self, name, value):
        if name in self.ice:
            self.ice[name], self.warmed = value, self.warmed + value
            return
        assert name in self.avionics and self.burning
        self.avionics[name] = value

    def look_around(self, radius=3000):
        a = self.airport("THERE")
        if self.cold and not self.touched:
            cars = [(*at(x, y), 0.0, 0.0) for x, y in ((694, -204), (706, -203))] if self.cold in ("boxed in", "no tug") else []
            if self.tug_at is not None:         # as in the game, the tug at our nose is a vehicle like any other
                h = math.radians(self.plane.hdg)
                cars.append((self.plane.lat + 4 * math.cos(h) / 111132, self.plane.lon + 4 * math.sin(h) / 111320, 1.0, 0.0))
            gone = math.hypot((self.plane.lat - self.began[0]) * 111132, (self.plane.lon - self.began[1]) * 108000)
            if self.van and not self.van_at and gone > 60:
                h = math.radians(self.plane.hdg)
                self.van_at = self.clock, self.plane.lat + 25 * math.cos(h) / 111132, self.plane.lon + 25 * math.sin(h) / 108000
            if self.stuck:
                cars += [(*at(60 + r, -67 + f), 20.0, 0.0) for f, r in ((-14, 5), (12, -2))]
            if self.van_at and self.clock < self.van_at[0] + self.van:
                cars.append((*self.van_at[1:], 0.0, 0.0))
            self.around = {2: [(self.plane.lat, self.plane.lon, 0.0, 52.0)], 5: cars}
            return
        x, y = self.spots[0]
        self.around = {2: [(a["lat"] + y / 111132, a["lon"] + x / 111320 / math.cos(math.radians(a["lat"])), 0.0, 40.0),
                           (self.plane.lat, self.plane.lon, 0.0, 52.0)], 5: []}

    def subscribe(self, variables):
        self.wanted.append(variables)
        return len(self.wanted) - 1

    def poll(self):
        self.screen()

    def spot_reached(self):
        a = self.airport("THERE")
        return ((self.plane.lon - a["lon"]) * 111320 * math.cos(math.radians(a["lat"])), (self.plane.lat - a["lat"]) * 111132)

    def tick(self, seconds):
        """Wall clock and physics move together."""
        if self.start_at is not None and self.clock > self.start_at + 6:
            self.burning, self.start_at = True, None
        if not self.burning:
            assert self.plane.v < 0.3 or self.touched, "rolls without an engine"
        self.clock += seconds
        if self.tug_at is not None and self.clock > self.tug_at + 6 and self.cold != "no tug":
            assert not self.parking, "pushed against the parking brake"
            h, d = math.radians(self.plane.hdg), 1.2 * seconds
            self.plane.lat -= d * math.cos(h) / 111132
            self.plane.lon -= d * math.sin(h) / 111320 / math.cos(math.radians(self.plane.lat))
            self.pushed += d
        if self.aloft:
            k = max(0.0, min(1.0, (self.plane.state().agl - 2500) / 4000))
            self.plane.we, self.plane.wn = k * self.aloft[0], k * self.aloft[1]
        while self.steps / 120 < self.clock:
            self.fly_itself(1 / 120)
            # As measured in the game: controls lag 0.14 s, act 0.1 s after that, and fade with speed.
            grip = (100.0 / max(self.plane.v / KT, 1.0)) ** 2 if self.fade else 9.0
            human = self.human_at and self.plane.t > self.human_at
            for name, k in (("elevator", min(1.0, 0.56 * grip)), ("aileron", min(1.0, 0.85 * grip)), ("rudder", 1.0)):
                want = k * (-0.9 if human and name == "aileron" else getattr(self.asked, name))
                if self.stick_noise and self.plane.t > 40 and self.plane.t % 5 < 0.05:
                    want = 0.8          # the pilot's stick, until the bot writes over it
                setattr(self.c, name, getattr(self.c, name) + (want - getattr(self.c, name)) / 120 / (0.06 if self.quick else 0.14))
            self.c.brake = max(self.pedal, self.written)
            self.written = max(0.0, self.written - 0.1)     # springs back, as in the game
            self.pipe.append(self.c.elevator)
            shown, self.c.elevator = self.c.elevator, self.pipe.pop(0)
            if self.plane.h > 30 and not self.panel["ap_master"]:
                self.strokes.append((self.plane.t, shown))
            self.plane.step(self.c, 1 / 120)
            self.c.elevator = shown
            if self.rotor and self.flying and self.plane.h < self.rotor[2] and self.rotor[0] < xy(self.plane, RUNWAYS["07L"])[0] < self.rotor[1]:
                self.plane.p += 14.5 * self.rotor[3] / 120
            self.wobble.append((self.plane.t, self.plane.q, self.plane.h))
            # The game's VERTICAL SPEED is the instrument: one second behind the truth.
            self.needle += (self.plane.state().vs - self.needle) / 120
            self.c.trim = 0
            self.steps += 1
            if self.plane.ground and self.flying:
                self.touched = xy(self.plane, RUNWAYS[self.land_on[1] if self.land_on else "07L"])
            self.flying = not self.plane.ground

    HUNTS = 3.0
    OFFSET = -67.0      # the altimeter against the true altitude, as seen in the game

    def fly_itself(self, dt):
        """The aircraft's own autopilot: a plain heading, vertical speed and altitude hold."""
        p, s = self.panel, self.plane.state()
        if not p["ap_master"]:
            self.robot._last = None
            return
        self.ap_time += dt
        if self.ap_time > 60 and p["ap_level"] and not self.c.flaps:
            self.slowest = min(getattr(self, "slowest", 999.0), s.ias)
        if self.ap == "quits" and self.ap_time > 30:
            p.update(ap_master=0.0, ap_heading=0.0, ap_vs=0.0, ap_level=0.0)
            self.ap_time = 0.0
            return
        r = self.robot
        if r._last is None:
            r._last, r._alpha = s, s.pitch - r._gamma(s)
            r.follow_through(self.c.elevator, self.c.aileron)
        r._rates(s, dt)
        r._alpha += dt / (dt + 1.2) * (s.pitch - r._gamma(s) - r._alpha)
        err = p["ap_alt"] - (s.alt + self.OFFSET)
        if p["ap_vs"] and abs(err) < 0.1 * abs(s.vs) + 20:
            p.update(ap_vs=0.0, ap_level=1.0)
            self.level = p["ap_alt"]
        want = max(-600, min(600, 5 * (self.level - s.alt - self.OFFSET))) if p["ap_level"] else p["ap_rate"] if p["ap_vs"] else 0
        if self.ap == "wanders":        # the G1000 of the game's Cessna 172: it hunts for its altitude, nose up to 14 degrees
            off = max(-60.0, min(60.0, self.level - s.alt - self.OFFSET)) if p["ap_level"] else 0.0
            self.owed = max(-700.0, min(700.0, getattr(self, "owed", 0.0) + self.HUNTS * off * dt)) if p["ap_level"] else 0.0
            want = max(-900.0, min(800.0, want + self.owed))
            self.nose = max(-3.0, min(14.0, getattr(self, "nose", s.pitch) + dt * max(-1.6, min(1.6, (want - s.vs) / 150.0))))
            r._hold_pitch(s, dt, self.nose)
        else:
            r._hold_vs(s, dt, want)
        turn = fly.wrap(p["ap_bug"] - 1.0 - s.hdg) if p["ap_heading"] else 0.0
        if self.gps:
            turn = self.along_gps(s, turn)
        r._hold_bank(s, dt, max(-25, min(25, 1.2 * turn)))
        grip = min(1.0, 0.56 * (100.0 / max(s.ias, 1)) ** 2) if self.fade else 1.0
        self.asked.elevator, self.asked.aileron = max(-1, min(1, r.out.elevator / grip)), r.out.aileron
        self.asked.rudder, r._last = 0.0, s
        self.leftover = max(self.leftover, abs(self.stick))
        self.asked.aileron = max(-1, min(1, self.asked.aileron + self.stick))     # our last word is added on

    def along_gps(self, s, turn):
        """NAV as in the G1000: armed first, and it catches the line when that is near."""
        p, k = self.panel, 111320 * math.cos(math.radians(14.0))
        while True:
            (a, b), (c, d) = self.gps[:2]
            dx, dy, x, y = (d - b) * k, (c - a) * 111132, (s.lon - b) * k, (s.lat - a) * 111132
            long = math.hypot(dx, dy)
            if len(self.gps) == 2 or (x * dx + y * dy) / long < long:
                break
            self.gps.pop(0)
        off = (y * dx - x * dy) / long          # + when the line is on our right
        course = math.degrees(math.atan2(dx, dy))
        p.update(gps_off=off, gps_course=(course + 1.0) % 360)
        if p["ap_nav"] and abs(off) < 1800:
            p["ap_heading"] = 0.0
        if not p["ap_nav"] or p["ap_heading"]:
            return turn
        self.off_line.append(abs(off))
        return fly.wrap(course + max(-30, min(30, off / 25)) - math.degrees(math.atan2(s.ve, s.vn)))

    def shaking(self):
        """Stick travel per second by hand in the air: full strokes."""
        a = [e for t, e in self.strokes]
        return sum(abs(x - y) for x, y in zip(a[1:], a)) / max(len(a) / 120, 1.0)

    def press(self, name, value):
        p = self.panel
        if self.ap in ("absent", "deaf"):
            return
        s = self.plane.state()
        if name in ("AUTOPILOT_ON", "AUTOPILOT_OFF"):
            p["ap_master"] = float(name == "AUTOPILOT_ON")
            if name == "AUTOPILOT_OFF":
                p.update(ap_heading=0.0, ap_vs=0.0, ap_level=0.0, ap_yaw=0.0, ap_nav=0.0)
        elif name == "HEADING_BUG_SET":
            p["ap_bug"] = float(value)
        elif name == "AP_ALT_VAR_SET_ENGLISH":      # one click per event, as in the game
            p["ap_alt"] += max(-100, min(100, value - p["ap_alt"]))
        elif name == "AP_VS_VAR_SET_ENGLISH":
            p["ap_rate"] = float(value)
        elif name == "AP_HDG_HOLD_ON":
            p.update(ap_heading=1.0, ap_nav=0.0)
        elif name == "AP_NAV1_HOLD_ON":
            p["ap_nav"] = float(not p["ap_nav"])        # armed, or not any more
        elif name == "AP_PANEL_VS_ON":              # this panel does not know AP_VS_ON
            p.update(ap_vs=1.0, ap_level=0.0, ap_rate=100.0 * round(s.vs / 100))
        elif name == "YAW_DAMPER_ON":
            p["ap_yaw"] = 1.0

    def screen(self):
        """What the game shows now: some gauges, and ATC's words for eight seconds each."""
        lines = [dict(text="AIRSPEED", x=25, y=766, r=104, h=12), dict(text="RUNWAY 20 R", x=140, y=100, r=200, h=12)]
        t, y = self.plane.t, 300
        if self.window:
            lines += self.radio_lines(t)
        for when, text in self.talk if not self.window else ():
            if when <= t < when + 8 or (when < 0 and t > 0):
                words = text.split()
                for i in range(0, len(words), 6):
                    lines.append(dict(text=" ".join(words[i:i + 6]), x=700, y=y, r=1200, h=16))
                    y += 22
                y += 100
        self.latest = (int(self.clock * 1.5), lines, (1920, 1080))

    def open_radio(self):
        """The bot presses the radio key: opens the window, or closes it."""
        self.opens += 1
        self.window = not self.window if self.key_works else False
        return True

    def to_answer(self):
        """The latest words to us that wait for an answer."""
        said = [(t, x) for t, x in self.talk if t < self.plane.t - 3 and x.startswith("ASXGS") and t not in self.answered]
        return said[-1][0] if said else None

    def menu(self):
        if self.to_answer() is not None:
            return ["Acknowledge Instruction", "Say Again"]
        if self.taxi_service and self.touched and self.plane.ground:
            if abs(xy(self.plane, RUNWAYS["03L"])[1]) < 40 or abs(self.mhz - 121.6) > 0.001:
                return ["[ Tune Elsewhere Ground on 121.900 ]", "[Go back to clearance]"]
            return ["Request Takeoff Clearance", "Request Taxi to Gates", "Request Taxi to Parking"]
        if self.cold and self.plane.ground:
            if abs(self.mhz - 121.9) < 0.001 and self.out_asked is None:
                return ["[ Tune Here ATIS on 127.800 ]", "Request Taxi - Remain in Pattern", "Request Taxi - Depart Straight Out"]
            if abs(self.mhz - 118.7) < 0.001:
                return ["Request Takeoff Clearance", "[ Tune Here Ground on 121.900 ]"] if self.off_asked is None else ["Say Again"]
            if self.named_tower and abs(self.mhz - 121.9) < 0.001:
                return ["[ Tune Here Tower on 118.700 ]", "[ Tune Here ATIS on 127.800 ]"]
            return ["[ Tune Here Ground on 121.900 ]"]
        near = math.hypot(self.plane.lat - RUNWAYS["03L"][0], self.plane.lon - RUNWAYS["03L"][1]) < 0.3
        if near and abs(self.mhz - 118.1) < 0.001 and self.landing_asked is None and not self.plane.ground:
            if self.listing == "closed":
                return ["[ Tune Elsewhere Approach on 119.050 ]", "[ Nearest Airport List ]"]
            if self.listing == "open":
                return ["[ Hospital ( THXX ) ]", "[ There ( TH0E ) ]"]        # O read as 0
            return ["[ Tune Ground on 121.900 ]", "Request Touch and Go", "Request Full Stop Landing"]
        return ["[ Tune Bangkok ATIS on 118.550 ]", "Request Flight Following"]

    def radio_lines(self, t):
        line = lambda text, x, y: dict(text=text, x=x, y=y, r=x + 8 * len(text), h=14, radio=True)
        lines, y = [line("Communication", 1428, 317), line(f"SOMEWHERE - {self.mhz:.3f} MHz", 1394, 389)], 430
        for when, text in [(a, b) for a, b in self.talk if a <= t][-3:]:
            words = text.split()
            lines.append(line("SURVANABHUMI", 1440, y))
            for i in range(0, len(words), 4):
                y += 21
                lines.append(line(" ".join(words[i:i + 4]), 1440, y))
            y += 47
        return lines + [line(f"{i + 1} - {o}", 1398, 800 + 33 * i) for i, o in enumerate(self.menu())]

    def radio(self):
        s, up = self.plane.state(), not self.plane.ground
        name = self.land_on[1] if self.land_on and s.t > self.land_on[0] else "07L"
        x, y = xy(self.plane, RUNWAYS[name])
        z = x - LENGTH / 2
        return dict(lat=s.lat, lon=s.lon, alt=s.alt, magvar=-1.0, towered=1.0,
                    cleared_takeoff=float(self.clock >= self.clear_at if not self.cold or self.cold == "no radio" else
                                         self.off_asked is not None and s.t > self.off_asked + 4), cleared_landing=0.0,
                    altitude=self.altitude[1] if self.altitude and s.t > self.altitude[0] else -1.0,
                    selected=1.0, rw_hdg=RUNWAYS[name][2], rw_len=LENGTH, rw_width=50.0, rw_x=y, rw_y=s.agl * 0.3048,
                    rw_z=z, td_z=x - ZONE, frequency=self.mhz, callsign="ASXGS", airline="", flight="",
                    takeoff_rw="07L", landing_rw=name if up and self.land_on and s.t > self.land_on[0] else "None",
                    station="VTBS", station_type="TWR")

    def read(self, which):
        keys = self.wanted[which]
        if "rw_hdg" in keys:
            return 0.0, self.radio()
        if "ap_bug" in keys:
            alt = self.plane.state().alt
            return 0.0, dict(self.panel, altimeter=alt + self.OFFSET, true_alt=alt, magvar=-1.0)
        if "burning" in keys:
            return 0.0, dict(burning=float(self.burning), n1=60.0 * self.burning)
        if "burning1" in keys:
            return 0.0, dict(burning1=float(self.burning))
        if "avionics" in keys:
            return 0.0, dict(avionics=float("AVIONICS_MASTER_SET" in self.events), com=0.0 if all(self.avionics.values()) else 2.0)
        if "tug" in keys:
            return 0.0, dict(tug=3.0 if self.tug_at is None else 0.0)
        if "direction" in keys:
            return 0.0, dict(direction=100.0, speed=6.0)
        self.screen()
        s, c = self.plane.state(), self.c
        t = s.t if not (self.restart_at and s.t > self.restart_at) else 0.0
        v = dict(t=t, lat=s.lat, lon=s.lon, alt=s.alt, agl=s.agl, pitch=-s.pitch, bank=-s.bank, hdg=s.hdg,
                 ias=s.ias, tas=s.tas, vs=self.needle, climb=s.vs / 60, ve=s.ve, vn=s.vn, on_ground=float(s.on_ground),
                 flaps=float(c.flaps), torque=100 * self.plane.eng, n1=0.0, elevator=c.elevator,
                 aileron=c.aileron, throttle=self.lever, trim_position=self.plane.trim, gear=1.0, parking=self.parking, brake=c.brake, autopilot=self.panel["ap_master"], crashed=0.0, temp=14.0 - 0.01 * s.agl if self.ice else 15.0)
        if s.t - (self.heights[-1][0] if self.heights else -9) > 1:
            self.heights.append((s.t, s.agl, s.hdg))
            along, right = xy(self.plane, RUNWAYS["07L"])
            if -1500 < along < -250 and abs(right) < 10:
                self.path.append((along, s.agl))        # the last kilometre of the final
            self.track.append((s.lat, s.lon))
        return 0.0, {k: v[k] for k in self.wanted[0]}

    def set(self, var, units, value):
        name = var.split(":")[0]
        if self.panel["ap_master"] and name in ("ELEVATOR POSITION", "AILERON POSITION"):
            self.fights = getattr(self, "fights", 0) + 1
        if name == "ELEVATOR POSITION" and not self.dead:
            self.asked.elevator = value
        elif name == "AILERON POSITION":
            self.asked.aileron = self.stick = value
        elif name == "RUDDER POSITION":
            self.asked.rudder = value
        elif name == "GENERAL ENG THROTTLE LEVER POSITION":
            self.lever = value
            # Flight idle still pulls on the ground, as in the game.
            self.c.throttle = max(0.0, (value - 15) / 85) + (0.10 * min(value, 15) / 15 if self.plane.ground else 0.0)
            if self.plane.h > 3:
                assert value > 14.9, "propeller in the braking range in the air"
        elif name == "BRAKE LEFT POSITION":
            self.written = value

    def event(self, name, value=0):
        self.events.append(name)
        self.press(name, value)
        if name.startswith("ATC_MENU_"):
            choice = self.menu()[int(name[-1]) - 1]
            if choice.startswith("Acknowledge"):
                self.answers.append(round(self.plane.t))
                self.answered.update(t for t, _ in self.talk if t < self.plane.t)
            elif choice.startswith("Request Full"):
                self.landing_asked = self.plane.t
            elif choice.startswith("Request Taxi - "):
                assert self.burning
                self.out_asked = self.plane.t
                self.talk.append((self.plane.t + 2, "ASXGS, taxi to and hold short of runway 07L using taxiway A"))
            elif choice == "Request Takeoff Clearance":
                along, right = xy(self.plane, RUNWAYS["07L"])
                assert -90 < right < -40, f"asked for the take-off {right:.0f} m from the runway"
                self.off_asked = self.plane.t
            elif choice == "[ Tune Here Tower on 118.700 ]":
                self.mhz = 118.7
            elif choice == "[ Nearest Airport List ]":
                self.listing = "open"
            elif choice == "[ There ( TH0E ) ]":
                self.listing = "done"
            elif choice == "Request Taxi to Parking":
                right = xy(self.plane, RUNWAYS["03L"])[1]
                assert right < -78, f"asked for the way to parking {right:.0f} m from the runway: our tail is over the line"
                self.taxi_asked = self.plane.t
                self.talk.append((self.plane.t + 2, "ASXGS, taxi to general aviation parking using taxiway A"))
            else:
                raise AssertionError("the bot chose " + choice)
        elif name == "COM_RADIO_SET_HZ":
            self.mhz = value / 1e6
        if name == "PARKING_BRAKE_SET":
            self.parking = float(value)
        elif name == "TOGGLE_PUSHBACK":
            self.tug_at = self.clock if self.tug_at is None else None
        elif name == "ENGINE_AUTO_START":
            assert self.parking and not self.burning
            self.start_at = self.clock if self.starts else None
        elif name == "ENGINE_AUTO_SHUTDOWN":
            assert self.plane.ground and self.parking and self.plane.v < 0.5, "engine cut while moving"
            self.burning = False
        elif name == "AXIS_LEFT_BRAKE_SET":
            self.pedal = max(0.0, (value + 16383) / 32766)
        elif name.startswith("FLAPS"):
            self.c.flaps = max(0, min(2, self.c.flaps + (1 if name == "FLAPS_INCR" else -1)))
        elif name.startswith("ELEV_TRIM"):
            self.c.trim = 1 if name == "ELEV_TRIM_UP" else -1


OURS = "ASXGS, Suvarnabhumi Tower, "
LANDED = "landed and stopped"
# Fitted from the Cessna 172's final at Hamamatsu: six times as quick on the elevator as the Caravan.
SKYHAWK = dict(vs0=40, vs1=48, mass=1000, area=16.2, power=134e3, thrust=2400, notches=3, lag=0.8, engine_rate=9.0, windmill=0.0,
               measured=dict(speed=66, elev=440, stiff=12.0, power=8.0, bias=4.0, qdamp=2.0, ail=335, pdamp=14.5),
               fade=False, quick=True)
# name: (simulator, bot, text the log must hold, extra check on the finished flight)
CASES = {
    "whole circuit": ({}, {}, LANDED, None),
    "ice": (dict(icy=True), {}, LANDED, lambda s, p: s.warmed == 4 and not any(s.ice.values())),
    "light and quick": (dict(SKYHAWK, wind=wind(75, 15), gust=0.4), {"own": dict(vs0=40, vs1=48, flap_notches=3)}, LANDED,
                        lambda s, p: s.shaking() < 0.1 and p._calm < 0.6),
    "small circuit": (dict(SKYHAWK, wind=wind(75, 15), gust=0.4), {"own": dict(vs0=40, vs1=48, flap_notches=3), "near": True}, LANDED,
                      lambda s, p: p.go_arounds == 0 and s.ap_time < 420),
    "PAPI of 3.5 degrees": (dict(SKYHAWK, lights=(300.0, 3.5)), {"own": dict(vs0=40, vs1=48, flap_notches=3), "near": True}, LANDED,
                            lambda s, p: "PAPI: 2 white, 2 red" in s.log and p._lights == 2 and abs(p.aim - 300.0) < 1
                            and len(s.path) > 20 and all(abs(math.degrees(math.atan2(h * 0.3048, 300.0 - x)) - 3.5) < 0.35 for x, h in s.path)),
    "PAPI too steep to follow": (dict(SKYHAWK, lights=(300.0, 5.5)), {"own": dict(vs0=40, vs1=48, flap_notches=3)}, LANDED,
                                 lambda s, p: "PAPI:" not in s.log),
    "autopilot hunts for its altitude": (dict(SKYHAWK, ap="wanders", gust=0.3), {"own": dict(vs0=40, vs1=48, flap_notches=3)}, LANDED,
                                         lambda s, p: s.slowest > 70),
    "rolled over behind a ridge": (dict(SKYHAWK, rotor=(-1850, -1650, 120, -27)), {"own": dict(vs0=40, vs1=48, flap_notches=3)}, LANDED,
                                   lambda s, p: p.go_arounds == 1 and "m further along the runway" in s.log),
    "nose drops without power": (dict(SKYHAWK, measured=dict(SKYHAWK["measured"], power=86.0)),
                                 {"own": dict(vs0=40, vs1=48, flap_notches=3, calm=0.4)}, LANDED, lambda s, p: p.touchdown[0] > -200),
    "crosswind": ({"wind": wind(160, 10)}, {}, LANDED, None),
    "gusty": ({"wind": wind(30, 12), "gust": 0.8}, {}, LANDED, None),
    "no autopilot in the aircraft": ({"ap": "absent"}, {}, LANDED, lambda s, p: "AUTOPILOT_ON" not in s.events),
    "autopilot does not answer": ({"ap": "deaf"}, {}, LANDED, lambda s, p: "HEADING_BUG_SET" in s.events),
    "autopilot switches itself off": ({"ap": "quits"}, {}, LANDED, None),
    "by hand all the way": ({}, {"autopilot": False}, LANDED, lambda s, p: "AUTOPILOT_ON" not in s.events),
    "no control fade": ({"fade": False}, {}, LANDED, None),
    "strong trim": ({"trim_step": 0.15}, {}, LANDED, None),
    "stick is overridden": ({"stick_noise": True}, {"locked": True}, LANDED, None),
    "waits for clearance": ({"clear_at": 30.0}, {}, LANDED,
                            lambda s, p: all(h < 1 and abs(d - 74.4) < 1 for t, h, d in s.heights if t < 30)),
    "ATC altitude": ({"altitude": (110, 1810.0)}, {}, LANDED,
                     lambda s, p: 1450 < max(h for _, h, _ in s.heights) < 1600),
    "ATC parallel runway": ({"land_on": (100, "07R")}, {}, LANDED, None),
    "ATC opposite runway": ({"land_on": (100, "25R")}, {}, LANDED, None),
    "ATC go around, spoken": ({"talk": [(500, OURS + "go around, I say again, go around")]}, {}, LANDED,
                              lambda s, p: p.go_arounds == 1 and s.answers),
    "ATC heading, spoken": ({"talk": [(160, OURS + "turn left heading 360 for traffic")]}, {}, LANDED,
                            lambda s, p: any(abs(fly.wrap(d - 359)) < 4 for t, _, d in s.heights if 180 < t < 250)),
    "talk for someone else": ({"talk": [(500, "HSABC, Suvarnabhumi Tower, go around immediately")]}, {}, LANDED,
                              lambda s, p: p.go_arounds == 0 and not s.answers),
    "radio window does not open": ({"key_works": False, "talk": [(100, OURS + "continue for west departure")]}, {}, LANDED,
                                   lambda s, p: len(s.answers) == 1 and 1 <= s.opens <= 3),
    "old talk is not obeyed": ({"talk": [(-5, OURS + "go around, turn left heading 360")]}, {}, LANDED,
                               lambda s, p: p.go_arounds == 0 and s.window and "flying ATC's heading" not in s.log),
    "answers once per message": ({"talk": [(100, OURS + "contact departure on 119.1"), 
                                           (130, "You: departure on 119.1, ASXGS")]}, {}, LANDED,
                                 lambda s, p: len(s.answers) == 1 and s.answers[0] < 112 and s.opens == 1),
    "takes over in the air": ({"airborne": (2000, 100), "lat": at(-9000, -2500)[0], "lon": at(-9000, -2500)[1],
                               "hdg": 355.0}, {}, LANDED, None),
    "takes over beyond the field": ({"airborne": (1200, 100), "lat": at(6000, 3000)[0], "lon": at(6000, 3000)[1],
                                     "hdg": 160.0}, {}, LANDED, None),
    "mission to another airport": ({"land_on": (0, "03L")}, {"mission": []}, LANDED, None),
    "mission, asks to land": ({"land_on": (0, "03L"), "talk": [(60, OURS + "leaving my airspace, frequency change approved")]},
                              {"mission": []}, LANDED, lambda s, p: s.landing_asked and len(s.answers) == 1),
    "mission, picks the airport": ({"land_on": (0, "03L"), "airport_list": True}, {"mission": []}, LANDED,
                                   lambda s, p: s.landing_asked and s.events.count("ATC_MENU_2") == 2),
    "mission, crosswind": ({"land_on": (0, "03L"), "wind": wind(110, 12)}, {"mission": []}, LANDED, None),
    "mission with points": ({"land_on": (0, "03L")}, {"mission": [(13.98, 100.60), (14.08, 100.55)]}, LANDED,
                            lambda s, p: all(min(math.hypot(a - q, b - w) for a, b in s.track) < 0.012
                                             for q, w in ((13.98, 100.60), (14.08, 100.55)))),
    "mission, ATC altitudes": ({"land_on": (0, "03L"), "altitude": (60, 1504.0)}, {"mission": []}, LANDED, None),
    "mission from the air": ({"airborne": (2000, 100), "lat": 14.0, "lon": 100.35, "hdg": 80.0, "land_on": (0, "03L")},
                             {"mission": []}, LANDED, None),
    "mission, over hills": ({"land_on": (0, "03L")}, {"mission": [], "cruise": 4000.0}, LANDED,
                            lambda s, p: max(h for _, h, _ in s.heights) > 3400 and "descending to 2304 ft" in s.log),
    "mission, ATC too low": ({"land_on": (0, "03L"), "altitude": (60, 2500.0)}, {"mission": [], "cruise": 4000.0}, LANDED,
                             lambda s, p: max(h for _, h, _ in s.heights) > 3400 and "2500 ft not flown" in s.log),
    "mission, ATC lower but safe": ({"land_on": (0, "03L"), "altitude": (60, 3000.0)}, {"mission": [], "cruise": 4000.0, "safe": 2800.0}, LANDED,
                                    lambda s, p: 2500 < max(h for _, h, _ in s.heights) < 2800 and "flying ATC's altitude, 3000 ft" in s.log),
    "mission, ATC below safe": ({"land_on": (0, "03L"), "altitude": (60, 2500.0)}, {"mission": [], "cruise": 4000.0, "safe": 2800.0}, LANDED,
                                lambda s, p: max(h for _, h, _ in s.heights) > 3400 and "below the safe altitude" in s.log),
    "mission, IFR": ({"airborne": (7000, 100), "lat": 13.45, "lon": 100.30, "hdg": 10.0, "land_on": (0, "03L"), "altitude": (30, 9000.0),
                      "talk": ((400, "ASXGS turn left heading 350"), (520, "ASXGS resume own navigation"), (600, "ASXGS descend and maintain 5,000"))},
                     {"mission": [], "cruise": 7000.0, "ifr": True}, LANDED,
                     lambda s, p: "flying ATC's altitude, 9000 ft" in s.log and "flying ATC's heading" in s.log
                                  and "end of ATC's heading" in s.log and max(h for _, h, _ in s.heights) > 8400),
    "mission, over mountains": ({"airborne": (6000, 100), "lat": 13.45, "lon": 100.30, "hdg": 10.0, "land_on": (0, "03L")},
                                {"mission": [], "cruise": 6000.0}, LANDED,
                                lambda s, p: "descending to 2304 ft" in s.log and all(
                                    h > 5000 for (_, h, _), (a, b) in zip(s.heights, s.track) if a < 13.60)),
    "mission, waits for ATC to come down": ({"airborne": (7000, 100), "lat": 13.45, "lon": 100.30, "hdg": 10.0, "land_on": (0, "03L"),
                                             "talk": ((300, "ASXGS you can cancel IFR. Continue VFR to your destination"), (900, "ASXGS descend and maintain 4,000"))},
                                            {"mission": [], "cruise": 7000.0, "ifr": True, "wait": True}, LANDED,
                                            lambda s, p: "flying ATC's altitude, 4000 ft" in s.log and p.go_arounds == 0
                                                         and min(h for t, h, _ in s.heights if t < 890) > 6600),
    "mission, ATC lets it down late": ({"airborne": (7000, 100), "lat": 13.45, "lon": 100.30, "hdg": 10.0, "land_on": (0, "03L"),
                                        "talk": ((2300, "ASXGS cleared visual approach runway 03L"),)},
                                       {"mission": [], "cruise": 7000.0, "ifr": True, "wait": True}, LANDED,
                                       lambda s, p: "ATC has not let us come down" in s.log and p.go_arounds == 0
                                                    and min(h for t, h, _ in s.heights if t < 2290) > 6600),
    "mission, waits to be cleared": ({"airborne": (2000, 80), "lat": 14.02, "lon": 100.38, "hdg": 70.0, "land_on": (0, "03L"), "ap": "on",
                                      "talk": ((1500, "ASXGS cleared to land runway 03L"),)},
                                     {"mission": [], "cruise": 2300.0, "ifr": True, "to_land": True}, LANDED,
                                     lambda s, p: "ATC has not cleared us to land" in s.log and "ATC lets us land" in s.log and "over the airport at" in s.log
                                                  and s.log.index("FINAL ") > s.log.index("ATC lets us land") and p.go_arounds == 0
                                                  and min(abs(xy(SimpleNamespace(lat=a, lon=b), RUNWAYS["03L"])[1]) + abs(xy(SimpleNamespace(lat=a, lon=b), RUNWAYS["03L"])[0] - LENGTH / 2)
                                                          for a, b in s.track[:600]) < 150),
    "mission, along the GPS": ({"airborne": (5000, 100), "lat": 13.50, "lon": 100.26, "hdg": 10.0, "land_on": (0, "03L"), "ap": "on",
                                "gps": [(13.40, 100.30), (13.70, 100.36), (14.10, 100.50)]},
                               {"mission": [(13.70, 100.36)], "cruise": 5000.0, "gps": True}, LANDED,
                               lambda s, p: "NAV, along the route" in s.log and len(s.off_line) > 120 * 200
                                            and sorted(s.off_line)[len(s.off_line) // 2] < 150
                                            and s.events[:40].count("AUTOPILOT_OFF") == 0),
    "mission, high with a tailwind": ({"airborne": (9000, 100), "lat": 13.05, "lon": 100.10, "hdg": 15.0, "land_on": (0, "03L"), "ap": "on",
                                       "aloft": wind(190, 45)}, {"mission": [(13.75, 100.30)], "cruise": 9000.0, "ifr": True}, LANDED,
                                      lambda s, p: p.go_arounds == 0 and float(s.log.split("next leg, 1 to go")[1].split("alt")[1].split()[0]) < 2500),
    "mission, by hand": ({"land_on": (0, "03L")}, {"mission": [], "autopilot": False}, LANDED, None),
    "mission, then parking": ({"land_on": (0, "03L")}, {"mission": [], "park": True}, "drive over: parked at parking 2",
                              lambda s, p: math.dist(s.spot_reached(), s.spots[1]) < 2 and s.parking == 1.0 and not s.burning
                              and 0 < s.log.find("drive over: clear of the runway") < s.log.find("asking ATC for the way to parking")),
    "mission, then the game's parking": ({"land_on": (0, "03L"), "taxi_service": True}, {"mission": [], "park": True},
                                         "drive over: parked at parking 3",
                                         lambda s, p: math.dist(s.spot_reached(), s.spots[2]) < 2 and s.taxi_asked and not s.burning
                                         and len(s.answers) == 1 and "drive over: clear of the runway" in s.log
                                         and s.log.count("following the game's own taxi route") == 2),
    "from parking": ({"cold": "own way", "land_on": (0, "03L")}, {"mission": []}, LANDED,
                     lambda s, p: s.out_asked and s.off_asked and "finding our own to runway 07L" in s.log and "AVIONICS_MASTER_SET" in s.events),
    "from parking, blue arrows": ({"cold": "arrows", "land_on": (0, "03L"), "taxi_service": True}, {"mission": [], "park": True},
                                  "drive over: parked at parking 3",
                                  lambda s, p: "following the game's own taxi route to runway 07L" in s.log and not s.burning),
    "from parking, nose in": ({"cold": "nose in", "land_on": (0, "03L")}, {"mission": []}, LANDED, None),
    "from parking, boxed in": ({"cold": "boxed in", "land_on": (0, "03L")}, {"mission": []}, LANDED,
                               lambda s, p: 10 < s.pushed < 45 and s.tug_at is None),
    "from parking, no tug": ({"cold": "no tug"}, {"mission": []}, "staying here: no way to the runway from here",
                             lambda s, p: s.pushed == 0 and s.parking == 1.0 and s.tug_at is None),
    "from parking, van in the way": ({"cold": "own way", "land_on": (0, "03L"), "van": 250}, {"mission": []}, LANDED,
                                     lambda s, p: s.van_at and "looking for another way" in s.log),
    "from the hold line": ({"cold": "own way", "land_on": (0, "03L"), "lat": at(60, -67)[0], "lon": at(60, -67)[1], "hdg": 160.0},
                           {"mission": []}, LANDED, lambda s, p: s.out_asked is None and s.off_asked and s.pushed == 0),
    "from the hold line, cars in the way": ({"cold": "own way", "land_on": (0, "03L"), "lat": at(60, -67)[0], "lon": at(60, -67)[1], "hdg": 160.0, "stuck": True},
                                            {"mission": []}, LANDED, lambda s, p: s.off_asked and "not counting them" in s.log),
    "from parking, no radio": ({"cold": "no radio", "land_on": (0, "03L")}, {"talk": False, "mission": []}, LANDED, lambda s, p: s.out_asked is None),
    "engine does not start": ({"cold": "own way", "starts": False}, {}, "the engine does not start", None),
    "human grabs the stick": ({"human_at": 60}, {}, "moved by someone else", None),
    "elevator does not answer": ({"dead_elevator": True}, {}, "control check failed", None),
    "flight restarted": ({"restart_at": 50}, {}, "flight was restarted", None),
}


def run(name):
    setup, bot, expected, check = CASES[name]
    sim = FakeSim(**setup)
    fly.time = types.SimpleNamespace(monotonic=lambda: sim.clock, sleep=sim.tick, strftime=lambda f: "flight-test.csv")
    fly.print = print
    info = dict(engines=1, title="fake", engine_type=fly.TURBOPROP, retractable=0, vs1=68, span=15.9, running=float(sim.burning), on_runway=float(not sim.cold))
    bot = dict(bot)
    talk = bot.pop("talk", True)
    safe, ifr = bot.pop("safe", 0.0), bot.pop("ifr", False)
    own, near = bot.pop("own", None), bot.pop("near", False)
    gps, wait = bot.pop("gps", False), bot.pop("wait", False)
    to_land = bot.pop("to_land", False)
    points, park, cruise = bot.pop("mission", None), bot.pop("park", False), bot.pop("cruise", 0.0)
    mission.newest_plan, mission.read_plan = lambda: "", lambda path: mission.Plan("HERE", "THERE")
    cockpit = fly.Cockpit(sim, info, **bot)
    log = lambda text: print(text)
    radio = atc.Radio(sim, sim, sim.open_radio, log)
    radio.tower = (118.1, *RUNWAYS["03L"][:2]) if points is not None else None
    radio.destination = "THOE"
    pilot = Pilot(Aircraft(**own) if own else Aircraft(50, 68, flap_notches=2, turboprop=True), Mission(near=near))
    if points is not None:
        pilot.m.destination = atc.Runway(*RUNWAYS["03L"], sim.plane.field + 4.0, LENGTH, ZONE)
        pilot.m.waypoints, pilot.m.land, pilot.m.cruise_alt, pilot.m.safe_alt = points, True, cruise, safe
        pilot.m.ifr, pilot.m.gps, pilot.m.wait_for_atc = ifr, gps, wait
        pilot.m.wait_to_land = to_land
        radio.ifr = ifr
        if "airborne" in setup:
            sim.parking = 0.0
    elif "airborne" in setup:
        pilot.m.land, sim.parking = True, 0.0
        pilot.m.runway = atc.Runway(*RUNWAYS["07L"], sim.plane.field + 4.0, LENGTH, ZONE)
    out = io.StringIO()
    os.chdir(tempfile.mkdtemp())
    with contextlib.redirect_stdout(out):
        try:
            fly.fly(sim, cockpit, pilot, radio, talk=talk, park=park)
            if park:
                cockpit.let_go()
        except fly.Handover as e:
            print("handover:", e)
            cockpit.let_go()
    text = sim.log = out.getvalue()
    ok = expected in text
    if ok and park:
        ok = check(sim, pilot)
    elif ok and expected == LANDED:
        # The autopilot must have flown the middle part, and be off for the landing.
        flown = sim.ap_time
        used = flown > 120 if sim.ap == "works" and bot.get("autopilot", True) else True
        # Judged against the real runway, not against what the bot believes.
        runway = RUNWAYS[sim.land_on[1] if sim.land_on else "07L"]
        vs = pilot.touchdown[0]
        x, y = sim.touched[0], sim.touched[1]
        stop = xy(sim.plane, runway)
        # How restless the nose is in the air: pitch rate, rms, degrees per second.
        rates = [q for t, q, h in sim.wobble if h > 30]
        restless = (sum(q * q for q in rates) / len(rates)) ** 0.5
        ok = (used and sim.leftover < 0.02 and not sim.panel["ap_master"] and vs > -300 and restless < (2.0 if name in ("gusty", "stick is overridden") else 1.5)      # these two are shaken on purpose
              and abs(y) < 8 and 100 < x < 1200 and abs(stop[1]) < 12 and sim.burning and stop[0] < x + 800     # brakes that hold
              and sim.parking == 0 and sim.plane.max_bank < (45 if sim.rotor else 32) and bool(check is None or check(sim, pilot)))
        expected += (f", {vs:.0f} ft/min, {x:.0f} m along, {y:+.1f} m off, bank {sim.plane.max_bank:.0f}, "
                     f"stopped after {stop[0] - x:.0f} m, {pilot.go_arounds} go-arounds, pitch rate {restless:.1f} deg/s, autopilot {flown:.0f} s, both on the controls {getattr(sim, 'fights', 0)}x, answers at {sim.answers}")
    return name, ok, expected, text


if __name__ == "__main__":
    names = sys.argv[1:] or list(CASES)
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        results = list(pool.map(run, names))
    for name, ok, expected, text in results:
        print("ok  " if ok else "FAIL", name, "->", expected)
        if not ok:
            print(text[-1100:])
    sys.exit(not all(r[1] for r in results))
