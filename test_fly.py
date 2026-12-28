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
                 altitude=None, land_on=None, talk=(), stick_noise=False, ap="works", key_works=True, taxi_service=False, **plane):
        # Parked as in the game: a little off the centreline, nose a few degrees off the runway.
        lat, lon = at(22, 2.4)
        self.plane = Plane(**{**GAME_CARAVAN, "lat": lat, "lon": lon, "hdg": 74.4, **plane})
        self.clear_at, self.altitude, self.land_on, self.talk = clear_at, altitude, land_on, list(talk)
        self.burning, self.map_asked = True, 0
        self.taxi_service, self.taxi_asked = taxi_service, None
        self.stick_noise, self.heights = stick_noise, []
        self.answers, self.answered, self.window, self.opens, self.mhz = [], set(), False, 0, 118.2
        self.key_works, self.landing_asked = key_works, None
        self.error, self.latest = None, None        # this object is also the screen reader
        self.c = Controls()         # what the surfaces really do
        self.asked = Controls()     # what the bot asked for
        self.fade = fade
        self.needle = 0.0
        self.lever = 15.0
        self.pedal = self.written = 0.0
        self.track = []
        self.stick = self.leftover = 0.0
        self.pipe, self.wobble = [0.0] * 12, []
        self.flying, self.touched = False, None
        self.quit, self.errors, self.app = False, [], "fake"
        self.clock, self.steps = 0.0, 0
        self.human_at, self.dead, self.restart_at = human_at, dead_elevator, restart_at
        self.vars, self.events, self.parking = {}, [], 1.0
        self.wanted = []
        self.ap, self.ap_time = ap, 0.0     # works / absent / deaf / quits
        self.panel = dict(ap_available=float(ap != "absent"), ap_master=0.0, ap_heading=0.0, ap_bug=0.0, ap_level=0.0,
                          ap_alt=0.0, ap_vs=0.0, ap_rate=0.0, ap_yaw=0.0)
        self.robot = Pilot(Aircraft(50, 68, flap_notches=2), log=lambda text: None)

    # The ground at the mission's destination: runway, one exit, a taxiway and two ramp spots, one taken.
    def airport(self, code):
        if code != "THERE":
            return None
        lat, lon = at(LENGTH / 2, 0, *RUNWAYS["03L"][2:], *RUNWAYS["03L"][:2])
        return dict(lat=lat, lon=lon, runways=[dict(lat=lat, lon=lon, heading=29.0, length=LENGTH, width=50.0)])

    def taxiways(self, code):
        self.map_asked += 1
        if self.map_asked == 1:
            return None         # as the game does now and then
        a, h = self.airport(code), math.radians(29.0)
        def p(along, right):
            along -= LENGTH / 2
            return along * math.sin(h) + right * math.cos(h), along * math.cos(h) - right * math.sin(h)
        self.spots = [p(1600, -205), p(1660, -205), p(1720, -205)]
        points = [p(0, 0), p(1150, 0), p(LENGTH, 0), p(1220, -20), p(1290, -70), p(1320, -100), p(1450, -120), p(1530, -170), p(1600, -170), p(1660, -170), p(1720, -170)]
        paths = [(2, 0, 1), (2, 1, 2), (4, 1, 3), (4, 3, 4), (4, 4, 5), (4, 5, 6), (4, 6, 7), (4, 7, 8), (4, 8, 9), (4, 9, 10), (3, 8, 0), (3, 9, 1), (3, 10, 2)]
        return dict(lat=a["lat"], lon=a["lon"], points=points, paths=paths,
                    parking=[(*s, 3, 12.0, 299.0, 1, i + 1) for i, s in enumerate(self.spots)])

    around = {}

    def saved_state(self):
        if self.taxi_asked is None:
            return "ParkingIndex=-1\n"      # no taxi route from the game: the bot must find its own
        route = [(2, 1), (3, 3), (4, 4), (5, 5), (6, 6), (7, 7), (8, 8), (9, 9), (12, 10)]
        return ("TaxiRouteAirport=THERE\n" + "".join(f"TaxiRoute.{i}={p},{n},1,0,-1\n" for i, (p, n) in enumerate(route))
                + "ParkingIndex=2\n")

    def look_around(self, radius=3000):
        a = self.airport("THERE")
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
        self.clock += seconds
        while self.steps / 120 < self.clock:
            self.fly_itself(1 / 120)
            # As measured in the game: controls lag 0.14 s, act 0.1 s after that, and fade with speed.
            grip = (100.0 / max(self.plane.v / KT, 1.0)) ** 2 if self.fade else 9.0
            human = self.human_at and self.plane.t > self.human_at
            for name, k in (("elevator", min(1.0, 0.56 * grip)), ("aileron", min(1.0, 0.85 * grip)), ("rudder", 1.0)):
                want = k * (-0.9 if human and name == "aileron" else getattr(self.asked, name))
                if self.stick_noise and self.plane.t > 40 and self.plane.t % 5 < 0.05:
                    want = 0.8          # the pilot's stick, until the bot writes over it
                setattr(self.c, name, getattr(self.c, name) + (want - getattr(self.c, name)) / 120 / 0.14)
            self.c.brake = max(self.pedal, self.written)
            self.written = max(0.0, self.written - 0.1)     # springs back, as in the game
            self.pipe.append(self.c.elevator)
            shown, self.c.elevator = self.c.elevator, self.pipe.pop(0)
            self.plane.step(self.c, 1 / 120)
            self.c.elevator = shown
            self.wobble.append((self.plane.t, self.plane.q, self.plane.h))
            # The game's VERTICAL SPEED is the instrument: one second behind the truth.
            self.needle += (self.plane.state().vs - self.needle) / 120
            self.c.trim = 0
            self.steps += 1
            if self.plane.ground and self.flying:
                self.touched = xy(self.plane, RUNWAYS[self.land_on[1] if self.land_on else "07L"])
            self.flying = not self.plane.ground

    OFFSET = -67.0      # the altimeter against the true altitude, as seen in the game

    def fly_itself(self, dt):
        """The aircraft's own autopilot: a plain heading, vertical speed and altitude hold."""
        p, s = self.panel, self.plane.state()
        if not p["ap_master"]:
            self.robot._last = None
            return
        self.ap_time += dt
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
        r._hold_vs(s, dt, want)
        turn = fly.wrap(p["ap_bug"] - 1.0 - s.hdg) if p["ap_heading"] else 0.0
        r._hold_bank(s, dt, max(-25, min(25, 1.2 * turn)))
        grip = min(1.0, 0.56 * (100.0 / max(s.ias, 1)) ** 2) if self.fade else 1.0
        self.asked.elevator, self.asked.aileron = max(-1, min(1, r.out.elevator / grip)), r.out.aileron
        self.asked.rudder, r._last = 0.0, s
        self.leftover = max(self.leftover, abs(self.stick))
        self.asked.aileron = max(-1, min(1, self.asked.aileron + self.stick))     # our last word is added on

    def press(self, name, value):
        p = self.panel
        if self.ap in ("absent", "deaf"):
            return
        s = self.plane.state()
        if name in ("AUTOPILOT_ON", "AUTOPILOT_OFF"):
            p["ap_master"] = float(name == "AUTOPILOT_ON")
            if name == "AUTOPILOT_OFF":
                p.update(ap_heading=0.0, ap_vs=0.0, ap_level=0.0, ap_yaw=0.0)
        elif name == "HEADING_BUG_SET":
            p["ap_bug"] = float(value)
        elif name == "AP_ALT_VAR_SET_ENGLISH":      # one click per event, as in the game
            p["ap_alt"] += max(-100, min(100, value - p["ap_alt"]))
        elif name == "AP_VS_VAR_SET_ENGLISH":
            p["ap_rate"] = float(value)
        elif name == "AP_HDG_HOLD_ON":
            p["ap_heading"] = 1.0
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
            if abs(self.mhz - 121.9) > 0.001:
                return ["[Go back to clearance]", "[ Tune  Ground on 121.900 ]"]
            return ["Request Takeoff Clearance", "Request Taxi to Gates", "Request Taxi to Parking"]
        near = math.hypot(self.plane.lat - RUNWAYS["03L"][0], self.plane.lon - RUNWAYS["03L"][1]) < 0.3
        if near and abs(self.mhz - 118.1) < 0.001 and self.landing_asked is None and not self.plane.ground:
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
                    cleared_takeoff=float(self.clock >= self.clear_at), cleared_landing=0.0,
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
            return 0.0, dict(burning=float(self.burning))
        self.screen()
        s, c = self.plane.state(), self.c
        t = s.t if not (self.restart_at and s.t > self.restart_at) else 0.0
        v = dict(t=t, lat=s.lat, lon=s.lon, alt=s.alt, agl=s.agl, pitch=-s.pitch, bank=-s.bank, hdg=s.hdg,
                 ias=s.ias, tas=s.tas, vs=self.needle, climb=s.vs / 60, ve=s.ve, vn=s.vn, on_ground=float(s.on_ground),
                 flaps=float(c.flaps), torque=100 * self.plane.eng, elevator=c.elevator,
                 aileron=c.aileron, throttle=self.lever, trim_position=self.plane.trim, gear=1.0, parking=self.parking, brake=c.brake, autopilot=self.panel["ap_master"], crashed=0.0)
        if s.t - (self.heights[-1][0] if self.heights else -9) > 1:
            self.heights.append((s.t, s.agl, s.hdg))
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
            elif choice.startswith("[ Tune  Ground"):
                self.mhz = 121.9
            elif choice == "Request Taxi to Parking":
                self.taxi_asked = self.plane.t
                self.talk.append((self.plane.t + 2, "ASXGS, taxi to general aviation parking using taxiway A"))
            else:
                raise AssertionError("the bot chose " + choice)
        elif name == "COM_RADIO_SET_HZ":
            self.mhz = value / 1e6
        if name == "PARKING_BRAKE_SET":
            self.parking = float(value)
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
# name: (simulator, bot, text the log must hold, extra check on the finished flight)
CASES = {
    "whole circuit": ({}, {}, LANDED, None),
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
    "mission, over mountains": ({"airborne": (6000, 100), "lat": 13.45, "lon": 100.30, "hdg": 10.0, "land_on": (0, "03L")},
                                {"mission": [], "cruise": 6000.0}, LANDED,
                                lambda s, p: "descending to 2304 ft" in s.log and all(
                                    h > 5000 for (_, h, _), (a, b) in zip(s.heights, s.track) if a < 13.60)),
    "mission, by hand": ({"land_on": (0, "03L")}, {"mission": [], "autopilot": False}, LANDED, None),
    "mission, then parking": ({"land_on": (0, "03L")}, {"mission": [], "park": True}, "drive over: parked at parking 2",
                              lambda s, p: math.dist(s.spot_reached(), s.spots[1]) < 2 and s.parking == 1.0 and not s.burning),
    "mission, then the game's parking": ({"land_on": (0, "03L"), "taxi_service": True}, {"mission": [], "park": True},
                                         "drive over: parked at parking 3",
                                         lambda s, p: math.dist(s.spot_reached(), s.spots[2]) < 2 and s.taxi_asked and not s.burning
                                         and len(s.answers) == 1 and "following the game's own taxi route" in s.log),
    "human grabs the stick": ({"human_at": 60}, {}, "moved by someone else", None),
    "elevator does not answer": ({"dead_elevator": True}, {}, "control check failed", None),
    "flight restarted": ({"restart_at": 50}, {}, "flight was restarted", None),
}


def run(name):
    setup, bot, expected, check = CASES[name]
    sim = FakeSim(**setup)
    fly.time = types.SimpleNamespace(monotonic=lambda: sim.clock, sleep=sim.tick, strftime=lambda f: "flight-test.csv")
    fly.print = print
    info = dict(engines=1, engine_type=fly.TURBOPROP, retractable=0, vs1=68, span=15.9)
    bot = dict(bot)
    points, park, cruise = bot.pop("mission", None), bot.pop("park", False), bot.pop("cruise", 0.0)
    mission.newest_plan, mission.read_plan = lambda: "", lambda path: mission.Plan("HERE", "THERE")
    cockpit = fly.Cockpit(sim, info, **bot)
    log = lambda text: print(text)
    radio = atc.Radio(sim, sim, sim.open_radio, log)
    radio.tower = (118.1, *RUNWAYS["03L"][:2]) if points is not None else None
    pilot = Pilot(Aircraft(50, 68, flap_notches=2, turboprop=True), Mission())
    if points is not None:
        pilot.m.destination = atc.Runway(*RUNWAYS["03L"], sim.plane.field + 4.0, LENGTH, ZONE)
        pilot.m.waypoints, pilot.m.land, pilot.m.cruise_alt = points, True, cruise
        if "airborne" in setup:
            sim.parking = 0.0
    elif "airborne" in setup:
        pilot.m.land, sim.parking = True, 0.0
        pilot.m.runway = atc.Runway(*RUNWAYS["07L"], sim.plane.field + 4.0, LENGTH, ZONE)
    out = io.StringIO()
    os.chdir(tempfile.mkdtemp())
    with contextlib.redirect_stdout(out):
        try:
            fly.fly(sim, cockpit, pilot, radio, park=park)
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
              and sim.parking == 0 and sim.plane.max_bank < 32 and bool(check is None or check(sim, pilot)))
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
