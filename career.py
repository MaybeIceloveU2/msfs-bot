"""The Career, played by its owner's rules: look after the aircraft and fill it up before every mission, skip everything
but the take-off and the landing, and begin again as soon as a Mission Step stays open although Enter was pressed for it.

fly.py --career uses this. All of it works on what the game's window shows; prices are in the game's own credits.
"""
import itertools
import math
import re
import time

import inputs
import preflight
from steps import VK_RETURN, Steps, panel

VK_ESCAPE, VK_SPACE, VK_PAGE_UP, VK_PAGE_DOWN, VK_R, VK_MINUS = 0x1B, 0x20, 0x21, 0x22, 0x52, 0x6D
RUNWAY_OUT, RUNWAY_IN = 850.0, 1100.0   # m that a mission's airports must have for the Vision Jet, at sea level
LIKE = {"I": "IL", "1": "IL", "0": "O", "5": "S", "8": "B", "Q": "QO"}
VK_PLUS = 0x6B
VIEW = 35.0             # km, the length of the map's scale: about 1000 km around the aircraft are in sight
ZOOM = 1.2              # one step makes the scale longer or shorter by so much
SHARE = 0.6             # of what a mission offers is about what it pays after the skips
DEAR = 0.2              # of what a mission pays, for moving the aircraft to it
RESTARTS = 3            # in one mission; more than that and something else is wrong


class Trouble(Exception):
    """The aircraft should not fly like this, and the bot cannot put it right."""


class Failed(Exception):
    """The game says that the mission has failed."""


class Again(Exception):
    """The game has put us somewhere else, or back to the start: take over anew from there."""


class Round:
    """What has happened in this mission so far. It outlives each taking over."""
    QUIET = 20.0            # s, to let ATC finish before the skip to the descent

    def __init__(self, restarts=0):
        self.restarts = restarts
        self.skips = 0          # times we asked for the skip to the descent
        self.skipped = False    # we are past it
        self.landed = False     # from then on never Restart: the mission is as good as done
        self.asked = -99.0
        self.quiet = None       # since when the skip is offered and nobody wants an answer
        self.last = None
        self.crashes = 0        # times the game has put us back in the air after one
        self.climb = 0.0        # ft, the last step "Climb to" that we followed
        self.level = None       # since when we fly level with that step still open
        self.higher = 0         # times we went higher for it

    def watch(self, state, pilot, steps, skip, now, log=print):
        """Call in the air with every state. Presses Skip once the climb is done; raises Again when the game has moved us."""
        last, self.last = self.last, state
        if last and self.skips and not self.skipped and _apart(last, state) > 1500.0 + 300.0 * max(0.0, state.t - last.t):
            self.skipped = True
            raise Again("the game has skipped to the descent")
        high = getattr(steps, "climb", 0.0)
        if high and high != self.climb and not self.skipped and pilot.phase in ("CLIMB", "CIRCUIT") and high > pilot.pattern_alt:
            # The game's plan said 14,000 ft, ATC and the Mission Step 15,000: the skip is not offered before that step is ticked.
            self.climb = high
            pilot.assign_altitude(math.ceil((high + 50.0) / 500.0) * 500.0)
        # The game counts flight levels, by air pressure. On a warm day we were at 26,500 ft and "at FL250" for ATC: the step
        # stayed open, no skip was offered, and the flight to Vinh took two hours.
        if not (high and high == self.climb and not self.skipped and self.higher < 5
                and pilot.phase in ("CLIMB", "CIRCUIT") and abs(state.alt - pilot.pattern_alt) < 150.0):
            self.level = None
        else:
            self.level = now if self.level is None else self.level
            if now - self.level > 45.0:
                self.level, self.higher = None, self.higher + 1
                log("  the step to climb stays open: 500 ft higher")
                pilot.assign_altitude(pilot.pattern_alt + 500.0)
        if steps.skip != "descent" or steps.waiting(now):
            self.quiet = None
            return
        self.quiet = now if self.quiet is None else self.quiet
        # On the way to Shenyang ATC gave the IFR clearance while we skipped. After that no Enter could answer it.
        if now - self.quiet < self.QUIET:
            return
        if getattr(skip, "kept_out", False):    # another window was in front of the game: that was no try
            skip.kept_out, self.skips = False, max(0, self.skips - 1)
        if (self.skipped or self.skips >= 3 or now - self.asked < 40.0 or state.on_ground
                or state.agl < 1500 or state.ias < pilot.ac.approach + 10 or abs(state.bank) > 15 or pilot.phase not in ("CLIMB", "CIRCUIT", "CRUISE")):
            return
        if skip():
            self.skips, self.asked = self.skips + 1, now
            log("  bot: holding ALT+N to skip to the descent")


def _apart(a, b):
    from mission import distance
    return distance(a.lat, a.lon, b.lat, b.lon)


class Screen:
    """The game's pages: read them, and press what is written on them."""

    def __init__(self, reader, click, key, sleep=time.sleep):
        self.reader, self.click, self.key, self.sleep = reader, click, key, sleep
        self.lines, self.size = [], (1920, 1080)
        self.weighed = None     # kg of the aircraft without its fuel, and the most it may weigh: once read

    def look(self, patience=20.0):
        """Read the page as it is now, not as it was before the last press."""
        seen, end = self.reader.latest[0] if self.reader.latest else 0, time.monotonic() + patience
        while time.monotonic() < end:
            if self.reader.latest and self.reader.latest[0] > seen + 1:
                _, self.lines, self.size = self.reader.latest
                return self.lines
            self.sleep(0.1)
        raise Trouble("the game's window cannot be read")

    def spot(self, pattern, low=0.0):
        """The middle of the text that is just this, or None. low: only from this part of the height downwards."""
        for line in self.lines:
            if re.fullmatch(r"\W*(?:" + pattern + r")\W*", line["text"], re.I) and line["y"] >= low * self.size[1]:
                return (line["x"] + line["r"]) / 2, line["y"] + line["h"] / 2
        return None

    def press(self, pattern, low=0.0, wait=3.0):
        """Click it and read the page that follows. False if it is not there."""
        at = self.spot(pattern, low)
        if not at or not self.click(*at):
            return False
        self.sleep(wait)
        self.look()
        return True

    def between(self, left, right, top=0.0, bottom=1.0):
        w, h = self.size
        return [l for l in self.lines if left * w <= l["x"] < right * w and top * h <= l["y"] < bottom * h]


def kilos(lines, unit="kg"):
    """The weights among these texts, from top to bottom: "/ 2,722 kg", also as "41 6 kg"."""
    found = [re.fullmatch(r"\W*([\d ,.]*\d)\s*" + unit + r"\W*", l["text"], re.I) for l in sorted(lines, key=lambda l: l["y"])]
    return [int(re.sub(r"\D", "", m[1])) for m in found if m]


class TooLittle(Trouble):
    """The tank could not be filled far enough."""


def _below_the_name(page):
    """Where "Manage Aircraft" is. In front of the bright windows of one hangar it could not be read at all."""
    name = next((l for l in page.between(0.8, 1.0, 0.18, 0.26) if re.search("cirrus", l["text"], re.I)), None)
    return name and (name["x"] + 80 * page.size[0] / 1920, name["y"] + 109 * page.size[1] / 1080)


_taken = -999.0         # when a mission was accepted: its page may take a minute to come, and without it we would leave without fuel


def look_after(page, log=print):
    """On the page of a mission we have accepted: maintenance, fuel, and then "Fly". False if that page is not shown."""
    page.weighed = None
    for n in itertools.count():
        if n >= 6 and time.monotonic() > _taken + 120.0:
            return False
        page.look()
        manage = page.spot("m?anage aircra(?:ft?)?") or (n > 1 and _below_the_name(page))
        if page.spot("fly", 0.8) and manage:
            break
        if panel(page.lines):
            return False        # we are in the mission already
        page.sleep(1.5)
    needed = 0
    for _ in range(4):          # once read as 0, and then nothing would have been filled up
        needed = (kilos(page.between(0.8, 1.0, 0.7)) or [0])[0]
        if needed:
            break
        page.sleep(1.5)
        page.look()
    page.click(*manage)
    page.sleep(4.0)
    page.look()
    if page.spot(MANAGE_FUEL) and not page.spot("m?aintenance|condition|insurance"):
        log("maintenance: none to order, this is an employer's aircraft")
    else:
        _maintain(page, log)
    _fill_up(page, needed, log)
    page.key(VK_ESCAPE)
    page.sleep(3.0)
    page.look()
    if not page.spot("fly", 0.8):       # the page of an employer's aircraft takes no notice of ESC
        page.press(r"(?:esc\W*)?back", 0.9)
    if not page.press("fly", 0.8, wait=10.0):
        raise Trouble('the button "Fly" is not there any more')
    log('pressed "Fly"')
    return True


def _condition(page):
    """What is not good about the aircraft, and whether a check-up is due."""
    head = page.spot("condition")
    if not head:
        raise Trouble("the maintenance page cannot be read")
    words = [re.sub(r"[^a-z ]", "", l["text"].lower()).strip() for l in page.between(0.68, 0.8, (head[1] + 20) / page.size[1])]
    left = next((re.search(r"\bin (\d+) ?(\w+)", l["text"], re.I) for l in page.lines if re.search(r"\bin \d+ ?\w+", l["text"], re.I)), None)
    due = bool(left) and (left[2].lower().startswith("m") or left[2].lower().startswith("h") and int(left[1]) < 3)
    return [w for w in words if w and w not in ("good", "new")], due, len(words)


def _maintain(page, log):
    bad, due, seen = _condition(page)
    if seen < 4:
        raise Trouble("the maintenance page cannot be read")
    if bad or due:
        log("maintenance: " + (", ".join(bad) or "the check-up is due"))
        page.press("delegated maintenance" if bad else "update check ?up")
        page.press("pay|check ?up|m?aintain")       # the buttons are called "Check up" and "Maintain"
        page.sleep(3.0)
        page.look()
        bad, due, _ = _condition(page)
        if bad:
            raise Trouble("the aircraft needs maintenance that the bot could not order: " + ", ".join(bad))
        if due:
            raise Trouble("the check-up is due, and the bot could not order it")
    log("maintenance: every part is good")


MANAGE_FUEL = "(?:m?a)?nage fuel"        # its first letters are not always read


def _fill_up(page, needed, log):
    """Three times at most: when a figure cannot be read, it stops with too little in the tank."""
    for left in (2, 1, 0):
        try:
            return _fill(page, needed, log)
        except TooLittle:
            if not left:
                raise
            log("  that is too little: filling up once more")
            page.sleep(3.0)
            page.look()


def _fill(page, needed, log):
    """Half as much again as the mission needs, as long as there is weight left for the passengers."""
    if not page.spot(MANAGE_FUEL) and not page.press("f?uel and payload"):
        raise Trouble("the fuel page is not there")

    def tank():
        fuel, mass = (kilos(page.between(left, right, 0.5, 0.7), "(?:kg|k|g)?") for left, right in ((0.15, 0.4), (0.6, 0.8)))
        if len(fuel) != 2 or fuel[0] > fuel[1]:
            return None
        if len(mass) == 2 and mass[0] <= mass[1]:
            page.weighed = mass[0] - fuel[0], mass[1]
        elif page.weighed:          # the fuel was in, but its mass could not be read: the bot went by the old figure, and gave up
            mass = [page.weighed[0] + fuel[0], page.weighed[1]]
        else:
            return None
        return fuel + mass

    def patiently():
        """The picture behind the figures moves, so what cannot be read now may be readable soon."""
        for _ in range(8):
            now = tank()
            if now:
                return now
            page.sleep(1.0)
            page.look()
        # The fuel alone: a fifth more than the mission needs, not half as much again, as we do not know how heavy we get.
        fuel = kilos(page.between(0.15, 0.4, 0.5, 0.7), "(?:kg|k|g)?")
        if not page.weighed and needed and len(fuel) == 2 and fuel[0] <= fuel[1]:
            log("  the whole weight cannot be read: going by the fuel alone")
            page.weighed = 0, max(fuel[0], 1.2 * needed) / 0.85
            return tank()
        return None

    now, managing = patiently(), False
    if not now:         # too little fuel is shown white on red; while managing it, it is dark on green
        managing = page.press(MANAGE_FUEL)
        now = managing and patiently()
    if not now:
        raise Trouble("the fuel page cannot be read")
    have, full, mass, most = now
    want = min(full, 1.5 * needed or full, have + most * 0.85 - mass)
    if have >= want and managing:
        page.key(VK_ESCAPE)     # nothing to add
        page.sleep(2.0)
        page.look()
    if have < want and (managing or page.press(MANAGE_FUEL)):
        key, level, idle = VK_PAGE_UP, have, 0
        for _ in range(34):
            page.key(key)
            page.look()
            more = patiently()      # unread, it went on to a full tank: 650 kg too heavy
            if not more or more[0] >= want:
                break
            idle, level = idle + 1 if more[0] <= level else 0, more[0]
            if idle >= 2 and key == VK_PAGE_UP:     # with other aircraft PAGE DOWN is the one that fills, and PAGE UP did nothing
                key = VK_PAGE_DOWN
        if page.press("refuel", 0.8) and not page.press("pay") and not page.spot(MANAGE_FUEL):   # an employer pays by itself
            raise Trouble("the fuel could not be paid")
        for _ in range(5):          # until the page shows it
            now = tank() or now
            if now[0] >= needed:
                break
            page.sleep(1.5)
            page.look()
    log(f"fuel: {now[0]} of {full} kg, the mission needs {needed}, wanted {want:.0f}; weight {now[2]} of {most} kg")
    if now[0] < needed:
        raise TooLittle(f"only {now[0]} kg of fuel for a mission that needs {needed}")


def cut_scene(lines, size):
    """The game shows a film; its only text is "Skip" in the lower left corner."""
    return any(re.fullmatch(r"\W*(space)?\W*skip\W*", l["text"], re.I) and l["x"] < 0.15 * size[0] and l["y"] > 0.9 * size[1] for l in lines)


def to_the_runway(sim, reader, click, key, skip, log=print, patience=300.0):
    """From the walk around the aircraft to the line before the runway by the game's own skips, with Enter for the
    steps on the way. True once there; False if a step stays open and no skip leads past it."""
    steps, seen, acted, began, plain = Steps(lambda: key(VK_RETURN) or True, log), 0, -99.0, time.monotonic(), 0
    phase, end, passed, passed_at = None, began + patience, 0, -99.0
    while time.monotonic() < end:
        sim.poll()
        time.sleep(0.1)
        now = time.monotonic()
        if not reader.latest or reader.latest[0] == seen:
            continue
        seen, lines, size = reader.latest
        steps.step(lines, now)
        if steps.stuck(now):        # first past it by a skip, if there is one; Restart only if the game does not go on
            if steps.skip in ("taxi", "takeoff") and passed < 2:
                if now - passed_at > 20.0 and skip():
                    passed, passed_at, acted = passed + 1, now, now + 4.0
                    log(f"  bot: a step stays open; holding ALT+N to skip to the {steps.skip}")
                continue
            if now - passed_at > 20.0:
                return False
            continue
        if now - acted < 9.0:
            continue
        button = preflight.find_button(lines, size)
        if button or cut_scene(lines, size):
            acted = now
            if button:
                click(*button)
            else:
                key(VK_SPACE)
            continue
        found = panel(lines)
        if not found:
            continue
        if phase is None:
            end = now + patience        # the game is there now; loading it may have taken most of the time
        if found[0] != phase:
            phase, began, plain = found[0], now, 0
        if steps.skip in ("taxi", "takeoff"):
            plain = 0
            if (not steps.waiting(now) or now - began > 90.0) and not steps.half_said(now) and skip():
                acted = now + 4.0
                log(f"  bot: holding ALT+N to skip to the {steps.skip}")
        elif not re.search("flight", phase, re.I):
            plain += 1
            if plain > (40 if re.search("taxi", phase, re.I) else 4):       # nothing to skip any more; "skip to takeoff" may be misread for a while
                return True
    raise Trouble("the game does not get us to the runway")


def to_the_end(sim, reader, steps, skip, end, still, log=print, offered=60.0, patience=150.0, calm=None):
    """Clear of the runway: skip to the stand and shut the aircraft down, as the last Mission Steps want it. False if the
    game does not offer that, and we have to drive there. steps: those of the flight; end: holds CTRL + SHIFT + E;
    calm: what to do if the engine, once off, does not come to rest."""
    began, seen, acted, tries, moved, ended = time.monotonic(), 0, -99.0, 0, False, False
    turning = None
    steps.landed = True
    while time.monotonic() - began < (patience if moved else offered):
        sim.poll()
        time.sleep(0.1)
        now = time.monotonic()
        if not ended:
            still()
        if not reader.latest or reader.latest[0] == seen:
            continue
        seen, lines, _ = reader.latest
        steps.step(lines, now)
        found = panel(lines)
        waits = found and any(re.search(r"engine\s*shut|to\s*parking", t, re.I) for t, _ in found[1])
        if ended and waits:
            turning = turning or now
            if calm and now - turning > 30.0:
                calm()
                calm, began = None, time.monotonic()
            continue
        if ended and not steps.shutdown and found or any(re.fullmatch(r"\W*(Mission Performances|Next)\W*", l["text"], re.I) for l in lines):
            log("the mission is complete")
            return True
        if now - acted < 12.0 or tries >= 6:
            continue
        if steps.shutdown:
            moved = True
            if end():
                acted, tries, ended = now, tries + 1, True
                log("  bot: holding CTRL+SHIFT+E to shut everything down")
        elif (steps.skip == "shutdown" or steps.skip is None and now - began > 30.0 and re.search("taxi", steps.phase, re.I)
              ) and (not steps.waiting(now, 12.0) or now - began > 15.0) and skip():      # "cancel IFR" may stay open for good
            acted, tries, moved = now, tries + 1, True
            log("  bot: holding ALT+N to skip to the shutdown")
    return ended


def credits(text):
    """"181,320 Cr." as a number, or None."""
    found = re.search(r"(?<!\d)(\d{1,3}(?:\s?[,.]\s?\d{3})*)\s*cr\b", text, re.I)
    return int(re.sub(r"\D", "", found[1])) if found else None


def balance(text):
    """What we have, from the bar at the top. A number read without its commas has gaps, or not: "1 024806 cr."."""
    found = re.search(r"(?<!\d)(\d{1,3}(?:[\s,.]*\d{3})*)\s*cr\b", re.sub(r"^.*#\s?\d+(\s|$)", "", text), re.I)
    return int(re.sub(r"\D", "", found[1])) if found else None


def failed(latest):
    """Why the mission has failed, if the game's page says so. latest: what the screen reader has read last."""
    lines = latest[1] if latest else []
    title = next((l for l in lines if re.fullmatch(r"\W*Mission Failed\W*", l["text"], re.I)), None)
    return title and (next((l["text"] for l in sorted(lines, key=lambda l: l["y"]) if l["y"] > title["y"] + title["h"] / 2), "") or "no reason given")


def at_headquarters(page):
    page.look()
    # Read as "Certificatio" and "Specializatio" after Kunming: the bot stood there and waited for the page it was on.
    return bool(page.spot("missions", 0.5) and page.spot(r"(?:certificat|specializat)\w*", 0.5))


def back_to_headquarters(page):
    """ESC, from the map or the pages of a mission not begun yet. False if that does not lead there."""
    for _ in range(6):
        if at_headquarters(page):
            return True
        if page.spot(".*main menu", 0.9) or page.spot("resume"):
            return False
        page.key(VK_ESCAPE)
        page.sleep(6.0)
    return at_headquarters(page)


def headquarters(page, log=print):
    """Through the pages after a mission, back to the headquarters. Returns the credits we have."""
    for _ in range(40):
        if at_headquarters(page):
            for line in page.between(0.6, 1.0, 0.0, 0.06):
                if balance(line["text"]):
                    return balance(line["text"])
        elif not page.press("next|continue", 0.55, wait=4.0):
            page.sleep(3.0)
    raise Trouble("the game does not get back to the headquarters")


def offers(page):
    """The missions with the VIP sign in the opened list, the best paid first: [(credits, title, x, y)]."""
    found = []
    for line in page.between(0.0, 0.24, 0.29, 0.93):
        if re.search(r"private\s*(transfer|charter)|\bv[il1]p\b|#\s?[A-Z]{3}\d{3}", line["text"], re.I):     # freight has no flight number
            pay = [credits(l["text"]) for l in page.between(0.0, 0.22) if 15 < l["y"] - line["y"] < 50 and credits(l["text"])]
            if pay:
                found.append((pay[0], line["text"], (line["x"] + line["r"]) / 2, line["y"] + line["h"] / 2))
    return sorted(found, reverse=True)


def moving_cost(page):
    """What the page of a mission asks for moving the aircraft there; 0 if it is there."""
    return next((credits(l["text"]) for l in page.lines if re.search("transfer cost", l["text"], re.I)), None) or 0


def airports(text):
    """The codes in a line of the schedule. ZNAA is read as "Z NAA o": torn apart, and with the round button next to it."""
    text = re.sub(r"(?i)(?<=\w)[Il1]-J(?=\w)", "U", text)      # ZUAS was read as "ZI-JAS", and a good mission passed over
    alone = re.fullmatch(r"\W*(?:[oO0] )?([A-Za-z][A-Za-z0-9]{3})(?: [oO0])?\W*", text)
    if alone:       # ZSWZ was read as "zswz"
        return [alone[1].upper()]
    words = [re.sub(r"[^A-Z0-9]", "", w) for w in text.split()]
    whole = [w for w in words if re.fullmatch(r"[A-Z][A-Z0-9]{3}", w)]
    if whole or re.search("[a-z]{2}", text):         # "Runway 03R" is none
        return whole
    joined = "".join(w for w in words if w not in ("O", "0", "Q"))
    return [joined] if re.fullmatch(r"[A-Z][A-Z0-9]{3}", joined) else []


def why_not(page, airport, pay):
    """The page of a mission: why our aircraft should not take it, or None. airport: SimConnect.airport."""
    codes = [c for l in sorted(page.between(0.0, 0.3, 0.6, 0.67), key=lambda l: l["x"]) for c in airports(l["text"])]
    if len(codes) != 2:
        seen = [l["text"] for l in page.between(0.0, 0.3, 0.6, 0.67)]
        return f"its airports cannot be read {codes} in {seen}"
    for code, enough in zip(codes, (RUNWAY_OUT, RUNWAY_IN)):
        # the screen reader takes one letter for another: ZLUU was read as ZIUU
        spelt = ["".join(c) for c in itertools.product(*(LIKE.get(c, c) for c in code))][:12]
        there = next((a for a in map(airport, spelt + [code]) if a and a["runways"]), None)
        if not there or not there["runways"]:
            return f"the game knows no runway of {code}"
        long = max(r["length"] for r in there["runways"])
        if long < enough * (1.0 + there["alt"] / 3000.0):
            return f"{code} has only {long:.0f} m of runway"
    cost = moving_cost(page)
    if cost and cost > pay * DEAR:
        return f"moving the aircraft there costs {cost:,} credits"
    if not page.spot("accept mission", 0.9):
        return "it cannot be accepted"
    return None


def only_vip(page):
    """The game's own filter, so that the list holds nothing but charter flights. Without it we go on: the titles tell too."""
    if any(re.search(r"ilters\s*\(", l["text"], re.I) for l in page.between(0.0, 0.24, 0.24, 0.31)) or not page.press(".{0,2}[il]ters", 0.24):
        return
    page.sleep(3.0)
    page.look()
    if page.press("specializations", 0.3, wait=6.0):
        kind = page.spot("charter service.{1,3}private", 0.3)
        if kind:
            page.click(435 * page.size[0] / 1920, kind[1])      # the box at the end of its line
            page.sleep(3.0)
            page.look()
    for _ in range(3):              # left open, it covers the list, and there seemed to be no missions at all
        if not page.spot("reset filters|specializations|payout|aircraft (model|gear)|departure", 0.3):
            break
        page.click(150 * page.size[0] / 1920, 300 * page.size[1] / 1080)
        page.sleep(4.0)
        page.look()


def zooming(page):
    """The keys that bring the map to VIEW. It keeps its last zoom, and with the whole globe in sight the list stays empty."""
    now = next((float(m[1]) for l in page.between(0.9, 1.0, 0.93, 1.0) if (m := re.search(r"(\d+(?:\.\d+)?)\s*km", l["text"]))), None)
    steps = round(math.log(VIEW / now) / math.log(ZOOM)) if now else 9
    return [VK_MINUS if steps > 0 else VK_PLUS] * min(abs(steps), 25)


def next_mission(page, airport, aircraft="vision jet", log=print):
    """From the headquarters to the page of an accepted mission with the VIP sign, with our aircraft on the spot."""
    global _taken
    if not page.press("missions", 0.5, wait=15.0):
        raise Trouble("the headquarters cannot be read")
    refused, wide, left = set(), False, {}      # left: what is left of an offer after the move, once its page was seen
    worth = lambda pay: left.get(pay, SHARE * pay)
    for _ in range(16):
        w, h = page.size
        if not wide:                    # the other tab, "Employee", has flights in borrowed aircraft for a tenth of the pay
            page.click(338 * w / 1920, 208 * h / 1080)
            page.sleep(3.0)
            page.look()
        if not any(re.search(r"filters|\bcr\b", l["text"], re.I) for l in page.between(0.0, 0.24, 0.25, 0.93)):
            page.click(449 * w / 1920, 258 * h / 1080)          # opens the list
            page.sleep(4.0)
            page.look()
        if not wide:                    # moving the aircraft costs little, and the next town may pay twice as much
            only_vip(page)
            for step in zooming(page):
                page.key(step)
                page.sleep(1.5)
            page.sleep(5.0)
            page.look()
            wide = True
        best = max((o for o in offers(page) if o[1] not in refused), key=lambda o: worth(o[0]), default=None)
        if not best:                    # a wider map shows more of them
            page.key(VK_MINUS)
            page.sleep(6.0)
            page.look()
            continue
        seen = offers(page)
        pay, title, x, y = best
        page.click(x, y)
        page.sleep(10.0)
        page.look()
        why = why_not(page, airport, pay)
        for _ in range(4):          # clouds move behind the text: the best paid one was refused for that
            if not why or "read" not in why:
                break
            page.sleep(2.0)
            page.look()
            why = why_not(page, airport, pay)
        if not why and pay not in left and len(left) < 4:
            others = [worth(o[0]) for o in seen if o[1] not in refused and o[0] != pay]
            left[pay] = SHARE * pay - moving_cost(page)
            if others and left[pay] < max(others):      # come back to it if the others are no better
                log(f"{title}, {pay:,} credits, but {moving_cost(page):,} for moving there: looking at the next")
                page.key(VK_ESCAPE)
                page.sleep(6.0)
                page.key(VK_R)
                page.sleep(5.0)
                page.look()
                wide = False
                continue
        if not why:
            log(f"next mission: {title}, {pay:,} credits")
            page.press("accept mission", 0.9, wait=12.0)
            _taken = time.monotonic()
            for _ in range(8):      # the next page may take a while
                moving = page.spot(".{0,3}transfer closest aircraft.{0,3}")
                if moving or page.spot("fly", 0.8):
                    break
                page.sleep(3.0)
                page.look()
            if moving:
                for _ in range(6):      # it slides in: read too early, the lines are not yet in their places
                    ours = [l for l in page.between(0.0, 0.37, 0.4, 0.85) if re.search(aircraft, l["text"], re.I)]
                    price = next((l for l in page.between(0.1, 0.37, 0.7, 0.85) if credits(l["text"])), None)
                    if ours and price:
                        break
                    page.sleep(2.0)
                    page.look()
                if not ours or not price or credits(price["text"]) > pay * DEAR:
                    raise Trouble("the game offers to move another aircraft, or at another price")
                log(f"moving the aircraft there for {credits(price['text']):,} credits")
                page.click((price["x"] + price["r"]) / 2, price["y"] + price["h"] / 2)
                _taken = time.monotonic()
                page.sleep(10.0)
                page.look()
                for _ in range(8):
                    if page.spot("fly", 0.8):
                        break
                    page.sleep(3.0)
                    page.look()
            for _ in range(10):         # one bad reading, and the paid move was for nothing
                ready = page.spot("fly", 0.8) and any(re.search(aircraft, l["text"], re.I) for l in page.between(0.75, 1.0, 0.0, 0.4))
                if ready:
                    break
                page.sleep(2.0)
                page.look()
            if not ready:
                there = "; ".join(l["text"] for l in page.between(0.75, 1.0))       # twice at Shenyang, after a paid move
                raise Trouble(f"the accepted mission does not show our aircraft, but: {there}")
            return True
        log(f"not {title}: {why}")
        refused.add(title)
        page.key(VK_ESCAPE)
        page.sleep(6.0)
        page.key(VK_R)          # the map now shows the middle of that route: back to where we are
        page.sleep(5.0)
        page.look()
        wide = False
    raise Trouble("no mission here that our aircraft can fly")


def restart(page, log=print):
    """ESC, Restart, and yes. The game then loads the mission again."""
    page.look()
    if not page.spot("restart.*"):
        page.key(VK_ESCAPE)
        page.sleep(3.0)
        page.look()
    if not page.press("restart.*"):
        raise Trouble("the game's menu offers no Restart")
    page.press("yes|ok|confirm|restart")
    log("the mission starts again")


def press_key(vk):
    """One key in the game, and wait until it was pressed. True if it was."""
    key = inputs.GameKey(vk)
    key()
    key.wait()
    return key.pressed > 0
