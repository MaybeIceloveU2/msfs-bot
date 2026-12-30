"""Work the aircraft's own autopilot by its buttons and knobs: NAV along the GPS route, heading bug, selected altitude,
vertical speed.

The bot flies take-off and landing itself; in between it only turns these knobs and sets the power.
Every press is checked against what the panel then shows. If the autopilot does not do as asked, the
bot flies on by hand.
"""
from dataclasses import dataclass

VARS = {
    "ap_available": ("AUTOPILOT AVAILABLE", "bool"),
    "ap_master": ("AUTOPILOT MASTER", "bool"),
    "ap_heading": ("AUTOPILOT HEADING LOCK", "bool"),
    "ap_bug": ("AUTOPILOT HEADING LOCK DIR", "degrees"),
    "ap_level": ("AUTOPILOT ALTITUDE LOCK", "bool"),
    "ap_alt": ("AUTOPILOT ALTITUDE LOCK VAR", "feet"),
    "ap_vs": ("AUTOPILOT VERTICAL HOLD", "bool"),
    "ap_rate": ("AUTOPILOT VERTICAL HOLD VAR", "feet/minute"),
    "ap_yaw": ("AUTOPILOT YAW DAMPER", "bool"),
    "altimeter": ("INDICATED ALTITUDE", "feet"),
    "true_alt": ("PLANE ALTITUDE", "feet"),
    "magvar": ("MAGVAR", "degrees"),
    "ap_nav": ("AUTOPILOT NAV1 LOCK", "bool"),
    "gps_route": ("GPS IS ACTIVE FLIGHT PLAN", "bool"),
    "gps_drives": ("GPS DRIVES NAV1", "bool"),
    "gps_off": ("GPS WP CROSS TRK", "meters"),          # + with the line on our right (seen in the G1000)
    "gps_course": ("GPS WP DESIRED TRACK", "degrees"),  # magnetic
}
# Aircraft differ in which event they listen to: try each in turn until the panel shows the mode.
BUTTONS = {
    "ap_master": ("AUTOPILOT_ON", "AP_MASTER"),
    "ap_heading": ("AP_HDG_HOLD_ON", "AP_PANEL_HEADING_ON", "AP_HDG_HOLD"),
    "ap_vs": ("AP_VS_ON", "AP_PANEL_VS_ON", "AP_VS_HOLD"),
    "ap_level": ("AP_ALT_HOLD_ON", "AP_PANEL_ALTITUDE_ON"),
}
OFF = ("AUTOPILOT_OFF", "AP_MASTER")


@dataclass
class Target:
    heading: float      # true
    alt: float          # true, ft
    up: float = 900.0   # ft/min allowed
    down: float = 700.0
    nav: bool = False   # NAV along the route in the GPS; the heading is for when that is not to be had


class Autopilot:
    PRESS = 0.8         # s between presses of a button, to see what the last one did
    TURN = 0.12         # s between turns of a knob
    PATIENCE = 12.0     # s to get every mode on
    BY_ALTIMETER = 9900.0       # ft: from here up the selected altitude is what the altimeter shows
    TRANSITION = 18000.0        # ft: above it every altimeter is set to 1013 hPa, below to the pressure around

    def __init__(self, sim, log=print, own_window=False):
        """own_window: like the 737, whose autopilot goes by an altitude window that no event reaches."""
        self.sim, self.log = sim, log
        self.data = sim.subscribe(VARS)
        self.window = sim.subscribe({f"window{n}": (f"AUTOPILOT ALTITUDE LOCK VAR:{n}", "feet") for n in (2, 3)}) if own_window else None
        self.failed = None      # why we gave up on it
        self.flying = False
        self.release = False    # let go of the stick now: the autopilot is about to take it
        self._asked = None      # when we first wanted it on
        self._pressed, self._turned, self._tries = -9.0, -9.0, {}
        self._released, self._let_go = None, -9.0
        self._high, self._dialled = None, -999.0

        self._first = None      # when we were first called
        self._nav_tries, self._nav_pressed, self.nav_failed = 0, -99.0, False

    def panel(self):
        p = self.sim.read(self.data)[1]
        if p is None:
            return None
        # The G1000 shows NAV as soon as it is armed, together with HDG; it flies NAV once HDG has gone.
        return dict(p, ap_nav=p["ap_nav"] and not p["ap_heading"], armed=p["ap_nav"] and p["ap_heading"])

    def _press(self, button, now, events=None):
        if now - self._pressed >= self.PRESS:
            events = events or BUTTONS[button]
            n = self._tries.get(button, 0)
            self.sim.event(events[n % len(events)])
            self._tries[button], self._pressed = n + 1, now

    def _give_up(self, why):
        self.failed, self.flying = why, False
        self._pressed = -9.0        # switch it off at once: until then there are two of us on the controls
        self.log(f"  autopilot not used: {why}; flying by hand")

    def step(self, target, on, state, now):
        """target None = off. `on` = the master switch as the game shows it. True while it has the controls."""
        p = self.panel()
        self.release = False
        if p is not None:
            self._altimeter(p, now)
        self._first = now if self._first is None else self._first
        if on and target is None and p is not None and now - self._first < 6.0 and state.agl > 400 and not state.on_ground:
            return True         # we take over in the air from an autopilot that flies: leave it on until we know the way
        if target is None or self.failed or p is None or not p["ap_available"]:
            self.flying, self._asked = False, None
            if on:
                self._press("off", now, OFF)
                return now - self._let_go < 1.0     # it still flies: keep off the stick until it has gone
            else:
                self._tries.clear()
            return False
        if self._asked is None:
            self._asked = now
        if self.flying and not on:
            self._asked, self.flying = now, False
            self._tries["dropped"] = self._tries.get("dropped", 0) + 1
            if self._tries["dropped"] > 2:
                self._give_up("it keeps switching itself off")
                return False
        if on and (abs(state.bank) > 45 or abs(state.pitch) > 20):
            self._give_up(f"bank {state.bank:.0f}, pitch {state.pitch:.0f}")
            return False
        ready = self._knobs(p, target, now)
        if not self.flying and now - self._asked > self.PATIENCE:
            missing = [k[3:] for k in ("ap_master", "ap_heading") if not (p[k] or k == "ap_heading" and p["ap_nav"])]
            if not (p["ap_vs"] or p["ap_level"]):
                missing.append("vertical speed")
            self._give_up("no " + ", ".join(missing or ["selected altitude"]))
            self._let_go = now
            return bool(on)
        if not on:
            # The game keeps adding our last stick position to what the autopilot does, enough to roll the
            # aircraft past 45 degrees. So centre the stick first, wings level, and only then press the button.
            if ready and (abs(state.bank) < 8 or now - self._asked > 0.6 * self.PATIENCE):
                self.release = True
                self._released = self._released or now
                if now - self._released > 0.25:
                    self._press("ap_master", now)
            else:
                self._released = None
            return False
        self._released = None
        self._modes(p, now, self._nav_wanted(p, target))
        if not self.flying and (p["ap_heading"] or p["ap_nav"]) and (p["ap_vs"] or p["ap_level"]):
            self.flying = True
            self.log(f"  autopilot on: heading {p['ap_bug']:.0f}, altitude {p['ap_alt']:.0f} ft")
        return True

    def _nav_wanted(self, p, target):
        """The GPS has a route, it leads where we want to go, and its line is near enough."""
        if not target.nav or self.nav_failed or not p["gps_route"] or not p["gps_drives"]:
            return False
        other = (p["gps_course"] - (target.heading - p["magvar"]) + 180) % 360 - 180
        return abs(other) < 75 and abs(p["gps_off"]) < (3000.0 if p["ap_nav"] else 15000.0)

    def _altimeter(self, p, now):
        """Set the altimeter, as ATC expects it: when we cross the transition altitude, and now and then below it."""
        high = p["altimeter"] > self.TRANSITION - (300.0 if self._high else 0.0)
        if high != self._high or (not high and now - self._dialled > 300.0):
            self._high, self._dialled = high, now
            self.sim.event(*(("KOHLSMAN_SET", 16212) if high else ("BAROMETRIC", 0)))      # sixteenths of a hPa

    def _knobs(self, p, target, now):
        """Turn the knobs towards the target. True once the altitude is selected."""
        # The autopilot goes by the altimeter, which reads a little off the true altitude.
        # High up everyone flies by the altimeter, ATC too, and hills do not matter.
        off = 0.0 if target.alt >= self.BY_ALTIMETER else p["altimeter"] - p["true_alt"]
        self.select = 100.0 * round((target.alt + off) / 100.0)
        if abs(self.select - p["ap_alt"]) > 100 or not self.flying or now - getattr(self, "_chosen", -99) > 20:
            self._goal, self._chosen = self.select, now     # do not dither between two hundreds
        self.select = self._goal
        self.err = self.select - p["altimeter"]
        ready = abs(p["ap_alt"] - self.select) < 50
        if now - self._turned < self.TURN:
            return ready
        self._turned = now
        want = target.heading - p["magvar"]
        if self._nav_wanted(p, target) and not p["ap_nav"]:     # first over to the line, at 30 degrees or less
            want = p["gps_course"] + max(-30.0, min(30.0, p["gps_off"] / 40.0))
        bug = round(want) % 360
        # One degree is left alone, or the bug and the autopilot chase each other and the wings rock.
        if abs((want - p["ap_bug"] + 180) % 360 - 180) >= (1.6 if self.flying else 0.6):
            self.sim.event("HEADING_BUG_SET", bug)
        if not ready:           # some panels move one click (100 ft) per event, whatever value we send
            self.sim.event("AP_ALT_VAR_SET_ENGLISH", int(self.select))
        if self.window is not None:
            shown = self.sim.read(self.window)[1]
            for n in (3, 2):
                if shown is None or abs(shown[f"window{n}"] - self.select) >= 50:
                    self.sim.set(f"AUTOPILOT ALTITUDE LOCK VAR:{n}", "feet", float(self.select))
                    ready = False       # not before the panel shows it: it would climb to another altitude
        if p["ap_vs"] and not p["ap_level"]:
            limit = target.up if self.err > 0 else -target.down
            near = 6.0 * self.err       # ease off, in case it does not level off by itself
            rate = 100 * round((min(limit, max(near, 100.0)) if self.err > 0 else max(limit, min(near, -100.0))) / 100)
            if abs(rate - p["ap_rate"]) >= 50:
                self.sim.event("AP_VS_VAR_SET_ENGLISH", int(rate))
        return ready

    def _nav(self, p, now):
        """NAV near the line. One press arms it, a second one would disarm it: so wait for it to catch the line."""
        if p["armed"]:
            return
        if abs(p["gps_off"]) > 1500.0 or now - self._nav_pressed < 45.0 or now - self._pressed < self.PRESS:
            return
        if self._nav_tries >= 4:
            self.nav_failed = True
            return self.log("  autopilot: NAV does not catch the route; flying it by heading")
        self.sim.event(("AP_NAV1_HOLD_ON", "AP_NAV1_HOLD")[self._nav_tries % 2])
        self._nav_tries, self._nav_pressed, self._pressed = self._nav_tries + 1, now, now

    def _modes(self, p, now, nav=False):
        if nav and not p["ap_nav"] and p["ap_heading"]:
            self._nav(p, now)
        if p["ap_nav"] and self._nav_tries and nav:
            self._nav_tries = 0
            self.log("  autopilot: NAV, along the route in the GPS")
        if p["ap_nav"] and not nav:
            self._press("ap_heading", now)
            self._nav_pressed = -99.0
        elif not p["ap_heading"] and not p["ap_nav"]:
            self._press("ap_heading", now)
        elif p["ap_level"]:
            if abs(self.err) > 150:
                self._press("ap_vs", now)
        elif not p["ap_vs"]:
            self._press("ap_vs", now)
        elif abs(self.err) < 30:
            self._press("ap_level", now)
        elif not p["ap_yaw"] and not self._tries.get("yaw"):
            self._press("yaw", now, ("YAW_DAMPER_ON",))
