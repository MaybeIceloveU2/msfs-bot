"""What the bot does with the game's "Mission Steps" panel."""
from atc import Radio
from steps import Steps, panel


def line(text, y, x=1566, h=15, **more):
    return dict(text=text, x=x, y=y, r=x + 9 * len(text), h=h, **more)


# As read from the game before the take-off at San Francisco.
TITLE, PHASE, OTHER = line("@ Mission Steps", 75, 1524, 20), line("Takeoff", 112, 1526), line("Communication", 317, 1428)
CHAT = [line("Press to tell the crew something", 340, radio=True), line("AIRSPEED", 764, 25)]


def shown(green, words=("Press E] to inform passengers", "about take-off via intercom")):
    return [TITLE, PHASE, line(words[0], 146, green=green), line(words[1], 174, green=green),
            line("Enter runway 10L", 215, green=False), OTHER] + CHAT


asked = "Press E] to inform passengers about take-off via intercom"
assert panel(shown(True)) == ("Takeoff", [(asked, True), ("Enter runway 10L", False)]), panel(shown(True))
assert panel([PHASE, OTHER] + CHAT) is None and panel([TITLE, OTHER]) is None


def flight(readings, every=1.0, works=True):
    pressed, said = [], []
    steps = Steps(lambda: pressed.append(1) or works, said.append)
    for n, lines in enumerate(readings):
        steps.step(lines, 100.0 + n * every)
    return len(pressed), said


assert flight([shown(True)] * 30)[0] == 0                       # done already
assert flight([shown(False)])[0] == 0                           # one reading may be wrong
assert flight([shown(False)] * 3 + [shown(True)] * 30)[0] == 1
assert flight([shown(False)] * 150)[0] == Steps.TRIES           # it does not go on for ever,
assert flight([shown(False)] * 170)[0] == Steps.TRIES + 1       # but later ATC may listen
# The same step, however it is read (Kasaoka): not four tries for every way to spell it.
assert flight([[TITLE, PHASE, line(w, 153)] for w in ("Press to accept instructions via radio", "Press to a pt cce instructions via radio", "press C\u00a9 toa pt cce instructions via radio")] * 48)[0] == Steps.TRIES
assert flight([[TITLE, PHASE, line("Climb to 9km", 153), line("Fly to SAHEY", 203)]] * 30)[0] == 0
assert flight([[TITLE, PHASE, line("Press G to raise the gear", 153)]] * 30)[0] == 0        # another key: not ours to press
assert flight([[OTHER] + CHAT] * 30)[0] == 0
# ATC in the Career: Enter as well. Steps for another key never get it.
for text in ("Press E] to request take-off clearance", "Press to contact Los Angeles Tower", "Press to acknowledge ATC", "ress to answer the controller", "ress to accept nstruct onsv a radio"):
    assert flight([[TITLE, PHASE, line(text, 153)]] * 3)[0] == 1, text
for text in ("Press CTRL + o release parking brakes", "Press C@] to retract gears", "Hold + C] to skip to descent", "Press to call for engine start",
             "Fly to KLAX", "Contact tower", "Press ALT + C to contact ATC"):
    assert flight([[TITLE, PHASE, line(text, 153)]] * 30)[0] == 0, text
# "Press" and its key unread in front of a bright sky, on the way to Wakefield. The same step had been there before, and was ticked.
handoff = lambda *words: [TITLE, line("Climb", 112, 1526)] + [line(w, 146 + 28 * n) for n, w in enumerate(words)] + [line("Climb to 8km", 215)]
both = handoff("to acknowledge handoff", "and contact new center via radio")
assert flight([both] * 3 + [handoff()] * 200 + [both] * 3)[0] == 2
assert flight([[TITLE, PHASE, line("to skip to descent", 153)]] * 30)[0] == flight([[TITLE, PHASE, line("to retract gears", 153)]] * 30)[0] == 0
pressed = []
steps = Steps(lambda: pressed.append(1) or True, lambda *_: None)
for now, text in ((10, "MIAMI Pilatus 712 contact Jacksonville Center on 134.0. Good day."), (20, "MIAMI Pilatus 712, please acknowledge."),
                  (25, "MIAMI Pilatus 712, did you hear my last transmission?"), (50, "MIAMI Pilatus 712, please acknowledge.")):
    steps.asked_again(text, now)
assert len(pressed) == 2, pressed
other = ("Press to inform passengers", "about the descent via intercom")
assert flight([shown(False)] * 3 + [shown(True)] * 3 + [shown(False, other)] * 3 + [shown(True, other)] * 9)[0] == 2
a, b = [TITLE, PHASE, line("Climb to 9km", 153)], [TITLE, PHASE, line("Climbt09km", 153)]
assert len(flight([a, b] * 10)[1]) == 1                         # said once, however it is read

hold = lambda text: [TITLE, PHASE, line("Fly to FEKIL", 153), line(text, 203)]
assert len(flight([hold("Hold + to skip to descent"), hold("Hold + C] to skip to descent"), hold("Hold A"), hold("to skip to descent")] * 9)[1]) <= 2
assert len(flight([hold("Hold + to skip to descent"), [TITLE, PHASE, line("Fly to KLAX", 153)]])[1]) == 2      # another point is news


# The cruise: two such steps close under each other, each on two lines.
def cruise(one, two):
    return [TITLE, line("Cruise", 112, 1526), line("Press to notify cabin crew to serve", 146, green=one), line("meals via intercom", 174, green=one),
            line("Press to inform passengers of", 206, green=two), line("cruise status via intercom", 234, green=two), line("Hold + C] to skip to descent", 270)]
assert [done for _, done in panel(cruise(True, False))[1]] == [True, False, False], panel(cruise(True, False))
assert flight([cruise(False, False)] * 3 + [cruise(True, False)] * 5 + [cruise(True, True)] * 9)[0] == 2
assert len(flight([cruise(False, False)] * 3 + [cruise(True, False)] * 3)[1]) == 4      # both lists, and both keys we pressed


# The radio passes on what it reads.
class Sim:
    def subscribe(self, _): return 1
class Reader:
    error, latest = None, (1, shown(False), (1920, 1080))
radio, got = Radio(Sim(), Reader(), lambda: True), []
radio.steps = type("S", (), dict(step=lambda _, lines, now: got.append(len(lines))))()
radio._read_screen(type("P", (), dict(phase=None))(), 5.0, dict(towered=0, cleared_takeoff=0, callsign="RAW5810"))
assert got == [len(shown(False))]

# In the Career a step to descend or to land is the permission for it, even if ATC says nothing.
def sent_down(text, times=3, green=False, career=True):
    told = []
    radio = Radio(Sim(), Reader(), lambda: True)
    radio.career, radio.steps = career, Steps(lambda: True, lambda *_: None)
    pilot = type("P", (), dict(phase="CIRCUIT", allow_descent=lambda _: told.append("down"), allow_landing=lambda _: told.append("land")))()
    for n in range(times):
        radio.reader.latest = (n, [TITLE, line("Descent", 112, 1526), line(text, 153, green=green), line("Hold + to skip to descent", 203)], (1920, 1080))
        radio._read_screen(pilot, 5.0 + n, dict(towered=0, cleared_takeoff=0, callsign="RAW5810"))
    return set(told)
assert sent_down("Descend to 600m") == {"down"} and sent_down("Land on runway 34R") == {"down", "land"}
assert not sent_down("Fly to CAMEL") and not sent_down("Descend to 600m", times=1) and not sent_down("Descend to 600m", green=True)
assert not sent_down("Descend to 600m", career=False)

# The step names the runway to land on, and the pilot is told; one reading is not enough.
def sent_to(text, times=3, phase="CIRCUIT"):
    told = []
    radio = Radio(Sim(), Reader(), lambda: True)
    radio.career, radio.runways, radio.steps = True, {"20": "south", "02": "north"}, Steps(lambda: True, lambda *_: None)
    pilot = type("P", (), dict(phase=phase, allow_descent=lambda _: None, allow_landing=lambda _: None, assign_runway=lambda _, r, name: told.append((r, name))))()
    for n in range(times):
        radio.reader.latest = (n, [TITLE, line("Landing", 112, 1526), line(text, 153)], (1920, 1080))
        radio._read_screen(pilot, 5.0 + n, dict(towered=0, cleared_takeoff=0, callsign="RAW5810"))
    return set(told)
assert sent_to("Land on runway 20") == {("south", "20")} and sent_to("Land on runway 2") == {("north", "02")}
assert not sent_to("Land on runway 20", times=1) and not sent_to("Land on runway") and not sent_to("Land on runway 31") and not sent_to("Land on runway 20", phase="FINAL")

# Landed, but the mission still has us arriving: off again without a clearance. Not before the first take-off.
for phase, goes in (("Approach", True), ("Taxi", False)):
    radio = Radio(Sim(), Reader(), lambda: True)
    radio.career, radio.steps, radio.poll = True, Steps(lambda: True, lambda *_: None), lambda: dict(towered=1, cleared_takeoff=0)
    radio.steps.phase = phase
    assert radio.may_take_off() is goes

# A bright sky behind the title leaves only "Mi i" of it, or nothing.
for title, offer in (("Mi i", "Hold +@to skip to Taxi"), ("nn", "Hold ALT + N toskiptoTaxi"), ("Mission", "nn")):
    got = panel([line(title, 78, 1558), line("Preflight", 112, 1527), line("Remove chocks", 154), line(offer, 298, 1527)])
    assert got and got[0] == "Preflight" and got[1][0] == ("Remove chocks", False), (title, got)
assert not panel([line("Takeoff", 500, 700), line("Remove chocks", 540, 700)])
# Or neither the title nor the offer, as at Daegu: only the phase and the covers to take off.
bare = [line("Preflight", 58, 1557), line("emove chocks", 103, 1607), line("Remove engine cover", 150, 1597), line("Remove pitot cover", 200, 1597)]
steps = Steps(lambda: 1 / 0, lambda *_: None)
for n in range(3):
    steps.step(bare, 0.8 * n)
assert steps.skip == "taxi" and not steps.waiting(3.0)
assert not panel([line("Climb", 58, 1557), line("Fly to CAMEL", 103, 1607)])
# Just above the runway the landing comes first: Enter for the tower took the mission back to "Approach" at Battambang.
final = [TITLE, line("Landing", 112, 1526), line("Press to contact tower via radio", 146), line("Land on runway 07", 200)]
for low, presses in ((True, 0), (False, 1)):
    pressed = []
    steps = Steps(lambda: pressed.append(1) or True, lambda *_: None)
    steps.low = low
    for n in range(5):
        steps.step(final, 1.0 * n)
    steps.asked_again("PHNOM PENH Pilatus DGV, please acknowledge.", 6.0)
    assert len(pressed) == presses, (low, pressed)
steps.low = True
for n in range(5):      # landed: that step is gone, and the tower may have its answer
    steps.step([TITLE, line("Landing", 112, 1526), line("Press to contact tower via radio", 146), line("Reduce speed", 200)], 60.0 + n)
assert len(pressed) == 2, pressed
# After a clearance for the route the game may have drawn another one. The one for the take-off has nothing to do with it.
for text, route in (("ress to acknowledge IF; Clearance via radio", True), ("Press to acknowledge takeoff clearance via radio", False),
                    ("Press to acknowledge handoff and contact new center via radio", False)):
    steps = Steps(lambda: True, lambda *_: None)
    for n in range(3):
        steps.step([TITLE, line("Climb", 112, 1526), line(text, 146), line("Climb to 3050m", 200)], 10.0 + n)
    assert (steps.cleared is not None) == route, text
# The screen reader runs words together, and the jet stayed at 4,000 ft under an open "Climb to 1500m".
for text in ("Climb to 1500m", "Climbto 1500m", "Climb t0 1500m", "Reach 1500m"):
    steps = Steps(lambda: True, lambda *_: None)
    for n in range(3):
        steps.step([TITLE, line("Climb", 112, 1526), line(text, 146)], 10.0 + n)
    assert abs(steps.climb - 1500 / 0.3048) < 1, (text, steps.climb)
# "control" was taken for the key beside Enter: nobody called the centre after the take-off from ZUYI.
import steps as module
for text, wanted in (("Press to contact the new control agent via radio", True), ("Press to contact the control tower via radio", True),
                     ("Press Control + E to shut down", False), ("Press CTRL + SHIFT + E to confirm", False), ("Press to retract gears", False)):
    assert module.for_enter(text) == wanted, text
print("mission steps: all passed")
