"""Before the flight: press the game's "Ready to fly", get into the cockpit, and look the aircraft over."""
import math
import re
import time

READY = re.compile(r"\W*ready to fly\W*", re.I)
OUTSIDE = (30.0, 16.0)    # CAMERA STATE at the "Ready to fly" button (16 at the hold line of Bastia), and while the pilot walks around the aircraft

CHECKS = {
    "fuel": ("FUEL TOTAL QUANTITY WEIGHT", "kilograms"),
    "weight": ("TOTAL WEIGHT", "kilograms"),
    "most": ("MAX GROSS WEIGHT", "kilograms"),
    "gear": ("GEAR HANDLE POSITION", "bool"), "folds": ("IS GEAR RETRACTABLE", "bool"),
    "on_ground": ("SIM ON GROUND", "bool"),
    "door": ("INTERACTIVE POINT OPEN:0", "percent over 100"),
    "wind": ("AMBIENT WIND VELOCITY", "knots"),
    "from": ("AMBIENT WIND DIRECTION", "degrees"),
    "sight": ("AMBIENT VISIBILITY", "meters"),
}


def find_button(lines, size):
    """The middle of the "Ready to fly" button, given the text on the screen, or None. It sits in the lower right."""
    for line in lines:
        x, y = (line["x"] + line["r"]) / 2, line["y"] + line["h"] / 2
        if READY.fullmatch(line["text"]) and x > 0.6 * size[0] and y > 0.8 * size[1]:
            return x, y
    return None


def one_look(sim, variables, patience=5.0):
    did, end = sim.subscribe(variables), time.monotonic() + patience
    while time.monotonic() < end:
        sim.poll()
        values = sim.read(did)[1]
        if values:
            return values
        time.sleep(0.02)
    return None


def get_in(sim, new_reader, click, in_or_out, log=print, patience=90.0):
    """From the "Ready to fly" button or from outside the aircraft into the cockpit. True once we sit in it.
    The button only counts while it can be read on the screen: the camera is the same outside and at the button."""
    look = {"camera": ("CAMERA STATE", "number")}
    if (one_look(sim, look) or {}).get("camera") not in OUTSIDE:
        return True
    did, reader = sim.subscribe(look), new_reader()
    try:
        seen, presses, steps, without, last, end = 0, 0, 0, 0, -99.0, time.monotonic() + patience
        while time.monotonic() < end:
            sim.poll()
            time.sleep(0.1)
            v = sim.read(did)[1]
            if v and v["camera"] not in OUTSIDE:
                log("in the cockpit")
                return True
            if not reader.latest or reader.latest[0] == seen or time.monotonic() - last < 6.0:
                continue
            seen, lines, size = reader.latest
            button = find_button(lines, size)
            without = 0 if button else without + 1
            if button and presses < 3 and click(*button):
                presses, last = presses + 1, time.monotonic()
                log('pressed "Ready to fly"')
            elif without >= 3 and steps < 2 and in_or_out():
                steps, last, without = steps + 1, time.monotonic(), 0
                log("getting into the cockpit")
    finally:
        reader.close()
    log('still not in the cockpit; press "Ready to fly" and Shift+C yourself')
    return False


def look_over(sim, log=print, course=None, over=1.01):
    """Says how the aircraft is, and returns what speaks against flying it. course: of the runway we take off from, degrees true."""
    v = one_look(sim, CHECKS)
    if not v:
        return ["the simulator does not say how the aircraft is"]
    log(f"checked: fuel {v['fuel']:.0f} kg, weight {v['weight']:.0f} of at most {v['most']:.0f} kg, "
        f"wind {v['from']:03.0f} at {v['wind']:.0f} kt, one sees {v['sight'] / 1000:.0f} km")
    bad = []
    if v["fuel"] < 0.008 * v["weight"]:
        bad.append(f"only {v['fuel']:.0f} kg of fuel")
    if v["weight"] > over * v["most"] > 0:
        bad.append(f"{v['weight'] - v['most']:.0f} kg too heavy")
    elif v["weight"] > 1.01 * v["most"] > 0:
        log(f"  {v['weight'] - v['most']:.0f} kg too heavy; going all the same")
    if v["on_ground"] and v["folds"] and v["gear"] < 0.5:         # a fixed gear has no lever: it reads as up
        bad.append("the gear lever is up")
    if v["on_ground"] and v["door"] > 0.05:
        bad.append("the door is open")
    if v["on_ground"] and course is None and v["wind"] > 30:
        bad.append(f"{v['wind']:.0f} kt of wind")
    elif v["on_ground"] and course is not None:         # 36 kt straight from ahead at Fukushima do no harm
        off = math.radians(v["from"] - course)
        side, behind = v["wind"] * abs(math.sin(off)), -v["wind"] * math.cos(off)
        if v["wind"] > 45 or side > 30 or behind > 18:
            bad.append(f"{v['wind']:.0f} kt of wind, {side:.0f} of it from the side" + (f" and {behind:.0f} from behind" if behind > 1 else ""))
    return bad
