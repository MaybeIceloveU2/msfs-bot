"""Small checks of what the radio module understands."""
from atc import ASK_LANDING, ASK_TAKEOFF, interpret, names_for, paragraphs, radio_window, runway_from, squeeze
import screen
from pilot import wrap

assert interpret("ASXGS, climb and maintain 3,500") == {"altitude": 3500}
assert interpret("descend and maintain 2,O00 feet") == {"altitude": 2000}
assert interpret("turn left heading 270, maintain 2500") == {"heading": 270, "altitude": 2500}
assert interpret("maintain 120 knots until final") == {}
assert interpret("Go around, traffic on the runway") == {"go_around": True}
assert interpret("hold short of runway 20R") == {"hold": True}
assert interpret("cleared to land runway 20R, wind 120 at 3") == {}
assert "XGS" in names_for({"callsign": "ASXGS"}) and squeeze("X-ray Golf Sierra") in names_for({"callsign": "ASXGS"})
assert names_for({"callsign": ""}) == set()
assert paragraphs([dict(text="go around", x=10, y=40, r=90, h=14), dict(text="ASXGS, Tower,", x=10, y=20, r=110, h=14),
                   dict(text="FUEL", x=900, y=30, r=950, h=14)]) == ["ASXGS, Tower, go around", "FUEL"]

# As read from the game: parked at the start of Suvarnabhumi 20R.
v = dict(selected=1, rw_len=4247.137, rw_hdg=194.3456, rw_x=2.417, rw_y=0.03, rw_z=-2102.975, td_z=-313.16,
         lat=13.701, lon=100.73862, alt=8.07)
r = runway_from(v)
north, east = (r.lat - v["lat"]) * 111132, (r.lon - v["lon"]) * 111320 * 0.9715
assert 19 < north < 22 and abs((north ** 2 + east ** 2) ** 0.5 - 20.7) < 0.5, (north, east)
assert abs(r.aim - 333.8) < 0.5 and wrap(r.heading - 194.35) < 0.01 and abs(r.alt - 7.97) < 0.05
assert runway_from({**v, "selected": 0}) is None and runway_from(None) is None

# The game's radio window, as the text reader gave it at Don Mueang.
def line(text, x, y, h=14):
    return dict(text=text, x=x, y=y, r=x + 8 * len(text), h=h, radio=True)
shown = [line("Communication", 1428, 317), line("DON MUEANG - 121.900 MHz", 1394, 389), line("You", 1579, 450),
         line("Ground, Cessna ASXGS, taxi to", 1579, 471, 17), line("parking.", 1579, 492, 18), line("DON MUEANG", 1440, 540),
         line("Cessna ASXGS, taxi to general", 1440, 560), line("aviation parking using taxiway A", 1440, 581),
         line("DON MUEANG", 1440, 671, 13), line("Cessna XGS, acknowledge last", 1440, 691), line("transmission.", 1440, 712),
         line("1 - Acknowledge Taxi Clearance", 1398, 740), line("2 - Say Again", 1398, 773)]
assert radio_window(shown + [dict(text="FLAPS", x=1588, y=919, r=1702, h=12)]) == (
    ["You Ground, Cessna ASXGS, taxi to parking.", "DON MUEANG Cessna ASXGS, taxi to general aviation parking using taxiway A",
     "DON MUEANG Cessna XGS, acknowledge last transmission."], {1: "Acknowledge Taxi Clearance", 2: "Say Again"}), radio_window(shown)
assert radio_window([dict(text="FLAPS", x=1588, y=919, r=1702, h=12)]) is None
assert not any(ASK_LANDING.search(o) for o in ("Request Taxi to Gates", "[ Tune Bangkok ATIS on 118.550 ]", "Request power supply", "Say Again"))
assert ASK_LANDING.search("Request Full Stop Landing") and ASK_TAKEOFF.search("Request Takeoff Clearance")

# Windows may still hold a picture open: the reader must take another file, not go deaf.
held, tries = {"b", "c"}, []
def capture(path, area=None, zoom=1):
    tries.append(path)
    if path in held:
        raise OSError(22, "Invalid argument")
    return 1920, 1080
real, screen.capture = screen.capture, capture
reader = screen.Reader.__new__(screen.Reader)
reader.paths, reader._turn = ["a", "b", "c", "d"], 0
assert reader._picture((0, 0, 9, 9), 2) == ("d", (1920, 1080)) and tries == ["b", "c", "d"], tries
screen.capture = real
print("ok   radio and runway checks")
