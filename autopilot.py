"""Work the aircraft's own autopilot by its buttons and knobs: heading bug, selected altitude, vertical speed.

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


class Autopilot:
    PRESS = 0.8         # s between presses of a button, to see what the last one did
    TURN = 0.12         # s between turns of a knob
    PATIENCE = 12.0     # s to get every mode on

    def __init__(self, sim, log=print):
        self.sim, self.log = sim, log
        self.data = sim.subscribe(VARS)
        self.failed = None      # why we gave up on it
        self.flying = False
        self.release = False    # let go of the stick now: the autopilot is about to take it
        self._asked = None      # when we first wanted it on
        self._pressed, self._turned, self._tries = -9.0, -9.0, {}
        self._released = None

    def panel(self):
        return self.sim.read(self.data)[1]

    def _press(self, button, now, events=None):
        if now - self._pressed >= self.PRESS:
            events = events or BUTTONS[button]
            n = self._tries.get(button, 0)
            self.sim.event(events[n % len(events)])
            self._tries[button], self._pressed = n + 1, now

    def _give_up(self, why):
        self.failed, self.flying = why, False
        self.log(f"  autopilot not used: {why}; flying by hand")

    def step(self, target, on, state, now):
        """target None = off. `on` = the master switch as the game shows it. True while it has the controls."""
        p = self.panel()
        self.release = False
        if target is None or self.failed or p is None or not p["ap_available"]:
            self.flying, self._asked = False, None
            if on:
                self._press("off", now, OFF)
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
            missing = [k[3:] for k in ("ap_master", "ap_heading") if not p[k]]
            if not (p["ap_vs"] or p["ap_level"]):
                missing.append("vertical speed")
            self._give_up("no " + ", ".join(missing or ["selected altitude"]))
            return False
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
        self._modes(p, now)
        if not self.flying and p["ap_heading"] and (p["ap_vs"] or p["ap_level"]):
            self.flying = True
            self.log(f"  autopilot on: heading {p['ap_bug']:.0f}, altitude {p['ap_alt']:.0f} ft")
        return True

    def _knobs(self, p, target, now):
        """Turn the knobs towards the target. True once the altitude is selected."""
        # The autopilot goes by the altimeter, which reads a little off the true altitude.
        self.select = 100.0 * round((target.alt - p["true_alt"] + p["altimeter"]) / 100.0)
        if abs(self.select - p["ap_alt"]) > 100 or not self.flying or now - getattr(self, "_chosen", -99) > 20:
            self._goal, self._chosen = self.select, now     # do not dither between two hundreds
        self.select = self._goal
        self.err = self.select - p["altimeter"]
        ready = abs(p["ap_alt"] - self.select) < 50
        if now - self._turned < self.TURN:
            return ready
        self._turned = now
        bug = round(target.heading - p["magvar"]) % 360
        # One degree is left alone, or the bug and the autopilot chase each other and the wings rock.
        if abs((target.heading - p["magvar"] - p["ap_bug"] + 180) % 360 - 180) >= (1.6 if self.flying else 0.6):
            self.sim.event("HEADING_BUG_SET", bug)
        if not ready:           # some panels move one click (100 ft) per event, whatever value we send
            self.sim.event("AP_ALT_VAR_SET_ENGLISH", int(self.select))
        if p["ap_vs"] and not p["ap_level"]:
            limit = target.up if self.err > 0 else -target.down
            near = 6.0 * self.err       # ease off, in case it does not level off by itself
            rate = 100 * round((min(limit, max(near, 100.0)) if self.err > 0 else max(limit, min(near, -100.0))) / 100)
            if abs(rate - p["ap_rate"]) >= 50:
                self.sim.event("AP_VS_VAR_SET_ENGLISH", int(rate))
        return ready

    def _modes(self, p, now):
        if not p["ap_heading"]:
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
