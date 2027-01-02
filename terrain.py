"""The hills before the runway, from a public map of ground heights (opentopodata.org): only the place of the airport is
sent there. The game tells us the ground below us, never the one ahead, and at Ann the usual way down led into a ridge."""
import json
import math
import time
import urllib.request

FT = 0.3048
MAP = "https://api.opentopodata.org/v1/mapzen?locations="
OVER = 300.0        # ft to stay above the ground, trees included, until close to the runway
USUAL, STEEPEST = 3.0, 5.5      # degrees


def heights(points, timeout=8.0):
    """ft above the sea at each (lat, lon), None where the map has nothing. At most 100 points."""
    url = MAP + "|".join(f"{lat:.5f},{lon:.5f}" for lat, lon in points)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout) as answer:
        found = json.load(answer)["results"]
    return [None if r["elevation"] is None else r["elevation"] / FT for r in found]


def beside(runway, before, right):
    """(lat, lon) this many metres before the start of the runway and to the right of its line."""
    h = math.radians(runway.heading)
    north, east = -before * math.cos(h) - right * math.sin(h), -before * math.sin(h) + right * math.cos(h)
    return runway.lat + north / 111132.0, runway.lon + east / (111320.0 * math.cos(math.radians(runway.lat)))


def slope(runway, ground):
    """(the slope in degrees that clears [(m before the start, ft)], where the ground asks for it or None)."""
    need, where = USUAL, None
    for before, height in ground:
        run = before + runway.aim
        usual = run * math.tan(math.radians(USUAL)) / FT
        angle = math.degrees(math.atan((height + min(OVER, 0.5 * usual) - runway.alt) * FT / run))
        if angle > need:
            need, where = angle, (before, height)
    return need, where


def look(runway, right=False, ask=heights, wait=1.1):
    """(slope for the final, where a hill asks for more than usual, highest ground under the circuit on that side, ft), or
    None if the map cannot be had."""
    final = [(float(d), (0.0, 120.0, -120.0)[d // 100 % 3]) for d in range(300, 10200, 100)]
    side = 1.0 if right else -1.0
    circuit = [(float(d), side * q) for d in range(-2000, 8000, 1000) for q in range(500, 5500, 500)]
    try:
        below = ask([beside(runway, *p) for p in final])
        time.sleep(wait)        # the map answers once a second
        around = ask([beside(runway, *p) for p in circuit])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    need, where = slope(runway, [(d, h) for (d, _), h in zip(final, below) if h is not None])
    return need, where, max((h for h in around + below if h is not None), default=runway.alt)
