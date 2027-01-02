"""The look at the hills before the runway, with made-up ground. Run: python test_terrain.py"""
import math

import fly
import terrain
from atc import Runway
from pilot import Mission

ann = Runway(19.7786, 94.0266, 181.9, 59.0, 2327.0, 300.0)


def asked(ground):
    """What the map answers: ground(m before the start, m to the right)."""
    def heights(points):
        h, found = math.radians(ann.heading), []
        for lat, lon in points:
            north, east = (lat - ann.lat) * 111132.0, (lon - ann.lon) * 111320.0 * math.cos(math.radians(ann.lat))
            found.append(ground(-north * math.cos(h) - east * math.sin(h), east * math.cos(h) - north * math.sin(h)))
        assert len(points) <= 100
        return found
    return heights


look = lambda ground, **how: terrain.look(ann, ask=asked(ground), wait=0.0, **how)

# Flat, or nothing known: the usual way down.
assert look(lambda b, r: 59.0) == (3.0, None, 59.0)
assert look(lambda b, r: None) == (3.0, None, 59.0)
# The ridge of Ann: seen where it stands, and cleared by what was asked for.
ridge = lambda b, r: 696.0 if 3900 < b < 4100 else 250.0 if b > 2500 else 59.0
need, where, top = look(ridge)
assert where[0] == 4000.0 and where[1] == 696.0 and top == 696.0 and 3.6 < need < 4.0, (need, where, top)
over = ann.alt + (4000 + ann.aim) * math.tan(math.radians(need)) / terrain.FT - 696.0
assert abs(over - terrain.OVER) < 1.0, over
# The circuit: only the side where we fly it.
east = lambda b, r: 1500.0 if r < -2000 else 59.0        # heading south, the left is the east
assert look(east)[2] == 1500.0 and look(east, right=True)[2] == 59.0


def no_map(points):
    raise OSError("offline")
assert terrain.look(ann, ask=no_map, wait=0.0) is None


def minded(found, asked=False, firm=True, glide=0.0):
    m = Mission(pattern_height=1500.0, firm_circuit=firm, destination=ann, glide=glide)
    fly.mind_the_hills(m, asked=asked, look=lambda there, right: found)
    return round(m.glide, 2), round(m.pattern_height)


assert minded(None) == (0.0, 1500) and minded((3.0, None, 300.0)) == (0.0, 1500)
assert minded((3.6, (4000.0, 696.0), 850.0)) == (3.8, 1941)
assert minded((3.6, (4000.0, 696.0), 850.0), asked=True, glide=5.0) == (5.0, 1941)
assert minded((7.0, (4000.0, 1700.0), 5000.0)) == (5.5, 3000)
assert minded((3.0, None, 850.0), firm=False) == (0.0, 1500)
print("terrain: all passed")
