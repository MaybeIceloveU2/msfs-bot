"""A small stand-in aircraft for testing the bot without the game. Not a copy of any MSFS model."""
import math
import random

from pilot import FT, G, KT, State, clamp

RHO = 1.225


class Plane:
    def __init__(self, vs0=48.0, vs1=55.0, mass=1100.0, area=16.2, power=120e3, thrust=2600.0,
                 notches=3, wind=(0.0, 0.0), gust=0.0, response=1.0, lag=0.8, hdg=70.0, field=300.0,
                 lat=13.9, lon=100.6, seed=1, airborne=None, measured=None, engine_rate=9.0, windmill=0.0,
                 trim_step=0.12):
        # measured: pitch and roll response fitted from a real flight log (see test_pilot.GAME_CARAVAN)
        self.fit, self.engine_rate, self.windmill, self.trim_step = measured, engine_rate, windmill, trim_step
        self.m, self.area, self.power, self.tmax, self.notches = mass, area, power, thrust, notches
        self.we, self.wn, self.gust, self.resp, self.lag = wind[0], wind[1], gust, response, lag
        q1, q0 = (0.5 * RHO * (v * KT) ** 2 * area for v in (vs1, vs0))
        self.clmax, self.clmax_full = mass * G / q1, mass * G / q0
        self.cla = 5.0 / 57.3                       # per degree
        self.cl0 = 0.30
        self.vref = 1.5 * vs1 * KT
        self.trim_alpha = (mass * G / (0.5 * RHO * self.vref ** 2 * area) - self.cl0) / self.cla
        self.rng = random.Random(seed)
        self.t, self.lat, self.lon, self.field = 0.0, lat, lon, field
        self.h = 0.0                                # wheels above ground, m
        self.v = 0.0                                # true airspeed, m/s (ground: along the nose)
        self.gamma = self.p = self.q = self.r = self.pitch = self.bank = 0.0
        self.hdg = hdg
        self.eng = self.trim = self.flap = 0.0
        self.ge = self.gn = self.ve = self.vn = 0.0
        self.ground = True
        if airborne:
            self.h, self.v = airborne[0] * FT, airborne[1] * KT
            self.ground, self.eng, self.pitch = False, 0.5, self.trim_alpha
        else:
            self.v = max(0.0, self._headwind())
        self.max_bank = self.min_margin = 0.0
        self.vs1, self.vs0 = vs1, vs0
        self.min_ratio = 9.0

    def _headwind(self):
        a = math.radians(self.hdg)
        return -(self.we * math.sin(a) + self.wn * math.cos(a))

    def state(self):
        vs = 0.0 if self.ground else self.v * math.sin(math.radians(self.gamma))
        ias = self.v / KT
        return State(self.t, self.lat, self.lon, self.field + self.h / FT + 4.0, self.h / FT,
                     self.pitch, self.bank, self.hdg % 360, ias, ias, vs / FT * 60, self.ve, self.vn,
                     self.ground, round(self.flap), 0.0)

    def step(self, c, dt):
        self.t += dt
        self.eng += clamp((c.throttle - self.eng) / self.lag, -self.engine_rate, self.engine_rate) * dt
        self.flap += clamp(c.flaps - self.flap, -0.35 * dt, 0.35 * dt)
        self.trim = clamp(self.trim + self.trim_step * c.trim, -8, 8)
        f = self.flap / self.notches
        for name in ("ge", "gn"):
            old = getattr(self, name)
            setattr(self, name, old + (-old / 3.0) * dt + self.gust * math.sqrt(2 * dt / 3.0) * self.rng.gauss(0, 1))
        alpha = self.pitch - self.gamma if not self.ground else self.pitch
        qbar = 0.5 * RHO * self.v ** 2
        ratio = (self.v / self.vref) ** 2
        clmax = self.clmax + f * (self.clmax_full - self.clmax)
        cl = self.cl0 + 0.45 * f + self.cla * alpha
        if cl > clmax:
            cl = max(0.4, clmax - 0.15 * (cl - clmax))
        cd = 0.030 + 0.045 * f + 0.055 * cl ** 2
        if not self.ground and self.h < 8:
            cd -= 0.02 * cl ** 2
        lift, drag = qbar * self.area * cl, qbar * self.area * cd
        thrust = self.eng * min(self.tmax, 0.8 * self.power / max(self.v, 1.0)) - 60.0 * (1 - self.eng)
        thrust -= self.windmill * (1 - self.eng) * self.v ** 2

        # pitch: short-period dynamics around a trimmed angle of attack
        want = self.trim_alpha + self.trim - 1.5 * f + 15.0 * self.resp * c.elevator + 2.0 * self.eng - 1.0
        qdot = ratio * 9.0 * (want - alpha) - (1.0 + 4.0 * math.sqrt(ratio)) * self.q
        if self.fit:
            m, r2 = self.fit, (self.v / KT / self.fit["speed"]) ** 2
            qdot = r2 * (m["elev"] * c.elevator + m["stiff"] * (self.trim - 1.5 * f - alpha)
                         + m["power"] * self.eng + m["bias"]) - m["qdamp"] * math.sqrt(r2) * self.q
        if self.ground:
            self.q = max(0.0, self.q + qdot * dt) if self.pitch <= 0 else self.q + (qdot - 3.0) * dt
            self.pitch = max(0.0, self.pitch + self.q * dt)
            if self.pitch == 0.0:
                self.q = 0.0
        else:
            self.q += qdot * dt
            self.pitch += self.q * dt

        # roll, with a small built-in imbalance and gust upsets
        roll = 70.0 * self.resp * c.aileron + 2.0 + 4.0 * self.gust * self.rng.gauss(0, 1)
        if self.fit:
            self.p += (r2 * (m["ail"] * c.aileron + 5.0 + 60.0 * self.gust * self.rng.gauss(0, 1))
                       - m["pdamp"] * math.sqrt(r2) * self.p) * dt
        else:
            self.p += (ratio * 4.0 * roll - 4.0 * math.sqrt(ratio) * self.p) * dt
        if self.ground:
            self.p = self.bank = 0.0
        self.bank += self.p * dt

        a = math.radians(self.hdg)
        if self.ground:
            along = self.ve * math.sin(a) + self.vn * math.cos(a)       # ground speed
            cross = self.we * math.cos(a) - self.wn * math.sin(a)       # wind from the left is +
            # Taxiing: 5.3 degrees per metre at full rudder, as measured in the game's Caravan.
            steer = max(3.3 * min(along, 6.0) * clamp((12.0 - along) / 6.0, 0.0, 1.0), 0.9 * along if along < 12 else 11.0)
            yaw = steer * c.rudder * 1.6 - 0.12 * cross * min(along, 25) / 10 - 1.2 * self.eng * (along > 2)
            self.r += (yaw - self.r) * dt / 0.3
            self.hdg += self.r * dt
            weight = max(0.0, self.m * G - lift)
            force = thrust - drag - (0.03 + 0.4 * c.brake) * weight
            along = max(0.0, along + force / self.m * dt)
            a = math.radians(self.hdg)
            self.ve, self.vn = along * math.sin(a), along * math.cos(a)
            self.v = max(0.0, along + self._headwind())
            if lift > self.m * G * 1.01:
                self.ground, self.gamma, self.h = False, 0.0, 0.05
        else:
            g = math.radians(self.gamma)
            b = math.radians(self.bank)
            self.v = max(5.0, self.v + ((thrust - drag) / self.m - G * math.sin(g)) * dt)
            self.gamma += math.degrees((lift * math.cos(b) - self.m * G * math.cos(g)) / (self.m * self.v)) * dt
            turn = math.degrees(lift * math.sin(b) / (self.m * self.v * math.cos(g)))
            self.hdg += (turn + 4.0 * c.rudder) * dt
            horiz = self.v * math.cos(g)
            self.ve = horiz * math.sin(a) + self.we + self.ge
            self.vn = horiz * math.cos(a) + self.wn + self.gn
            self.h += self.v * math.sin(g) * dt
            self.max_bank = max(self.max_bank, abs(self.bank))
            stall = self.vs1 + f * (self.vs0 - self.vs1)
            if self.h > 15:
                self.min_ratio = min(self.min_ratio, self.v / KT / stall)
            if self.h <= 0.0:
                self.h, self.ground = 0.0, True
                self.pitch = max(0.0, self.pitch)
        self.lat += self.vn * dt / 111132.0
        self.lon += self.ve * dt / (111320.0 * math.cos(math.radians(self.lat)))
