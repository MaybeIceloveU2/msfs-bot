"""Read-only check: connect to the simulator and print the aircraft state. Touches no controls."""
import time

from simconnect import SimConnect

VARS = {
    "title": ("TITLE", None),
    "camera state": ("CAMERA STATE", "enum"),
    "sim disabled": ("SIM DISABLED", "bool"),
    "on ground": ("SIM ON GROUND", "bool"),
    "on runway": ("ON ANY RUNWAY", "bool"),
    "latitude": ("PLANE LATITUDE", "degrees"),
    "longitude": ("PLANE LONGITUDE", "degrees"),
    "altitude ft": ("PLANE ALTITUDE", "feet"),
    "height above ground ft": ("PLANE ALT ABOVE GROUND MINUS CG", "feet"),
    "true heading": ("PLANE HEADING DEGREES TRUE", "degrees"),
    "airspeed kt": ("AIRSPEED INDICATED", "knots"),
    "engine type": ("ENGINE TYPE", "enum"),
    "engines": ("NUMBER OF ENGINES", "number"),
    "engine 1 running": ("GENERAL ENG COMBUSTION:1", "bool"),
    "throttle 1 %": ("GENERAL ENG THROTTLE LEVER POSITION:1", "percent"),
    "parking brake": ("BRAKE PARKING POSITION", "bool"),
    "flap positions": ("FLAPS NUM HANDLE POSITIONS", "number"),
    "retractable gear": ("IS GEAR RETRACTABLE", "bool"),
    "stall speed landing kt": ("DESIGN SPEED VS0", "knots"),
    "stall speed clean kt": ("DESIGN SPEED VS1", "knots"),
    "cruise speed kt": ("DESIGN SPEED VC", "knots"),
    "climb speed kt": ("DESIGN SPEED CLIMB", "knots"),
    "takeoff speed kt": ("DESIGN TAKEOFF SPEED", "knots"),
    "weight lb": ("TOTAL WEIGHT", "pounds"),
    "autopilot on": ("AUTOPILOT MASTER", "bool"),
    "wind kt": ("AMBIENT WIND VELOCITY", "knots"),
    "wind from": ("AMBIENT WIND DIRECTION", "degrees"),
}


def main():
    sim = SimConnect("msfs-bot probe")
    try:
        print("connected:", sim.app)
        did = sim.subscribe(VARS)
        end = time.monotonic() + 5
        values = None
        while values is None and time.monotonic() < end:
            sim.poll()
            values = sim.read(did)[1]
            time.sleep(0.02)
        for error in sim.errors:
            print("error:", error)
        if values is None:
            print("no aircraft data: load into a flight first")
            return
        for key, value in values.items():
            print(f"{key:24} {value if isinstance(value, str) else round(value, 5)}")
    finally:
        sim.close()


if __name__ == "__main__":
    main()
