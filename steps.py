"""The game's "Mission Steps" panel: read what it wants, and press Enter when it wants the passengers, the crew or ATC told.

fly.py does this by itself. On its own it works beside a flight that is already under way:  python steps.py
"""
import difflib
import re
import time

import inputs

VK_RETURN = 0x0D
# "Press [Enter] to inform passengers about take-off via intercom". The key is a picture, which reads as anything or nothing.
NEW = re.compile(r"\W*(P?ress|Hold|Fly ?to|Climb|Descend|Land|Taxi|Enter|Contact)\b", re.I)      # how a step begins
TELL = re.compile(r"\bp?ress\b.*\b(inform|tell|announce|notify|intercom|passengers?|cabin|crew)\b", re.I)
# The same for ATC: "Press [Enter] to request take-off clearance", "... to contact Los Angeles Tower".
ANSWER = re.compile(r"\bp?ress\b.*\b(request|contact|call|report|reply|respond|acknowledge|read ?back|confirm|answer|accept|ATC|tower|"
                    r"controller|clearance|instructions?|radio)\b", re.I)
# In front of a bright sky "Press" and its key are not read at all. On the way to Wakefield that left "to acknowledge handoff and
# contact new center via radio", and ATC asked four times in vain.
BARE = re.compile(r"\W*(?:\S{1,3}\W+)?to (?:acknowledge|request|contact|accept|answer|inform|notify|tell|announce|confirm|read ?back)\b", re.I)
# ATC has had no answer.
AGAIN = re.compile(r"\b(?:please acknowledge|acknowledge (?:my )?last transmission|did you hear)\b", re.I)
# Steps for another key, which must never get Enter. The "new control agent" is somebody on the radio.
OTHER_KEY = re.compile(r"\b(ctrl|control(?!\s*(?:agent|cent|tower|zone|area))|alt|shift|tab|gears?|(?:parking )?brakes?|flaps?|engines?|lights?|doors?|camera|retract|release|skip)\b", re.I)

# Steps that send us down. "Hold ALT + N to skip to descent" is always there and is none of them.
DOWN = re.compile(r"\W*(descend|start (?:the|your) descent|begin (?:the|your) descent|land|approach)\b", re.I)
LAND = re.compile(r"\W*land\b", re.I)
ON = re.compile(r"\W*land on (?:the )?runway\s*(\d{1,2})\s*([LRC]?)\b", re.I)
PHASE = re.compile(r"\W*(Preflight|Taxi|Take-?off|Climb|Cruise|Descent|Approach|Landing|Shutdown)\W*")
CLIMB = re.compile(r"\W*(?:climb\s*t[o0]|reach)\s*(\d{1,5}(?:[.,]\d)?)\s*(k)?m\b", re.I)       # "Climb to 4550m", "Reach 8km"
SKIP = re.compile(r"skipto(taxi|takeoff|descent|shutdown)")
SHUTDOWN = re.compile(r"complete\s*shut\s*down", re.I)
# "Press Enter to acknowledge IFR Clearance via radio", but not the one for the take-off or the landing.
CLEARED = re.compile(r"acknowledge\b(?!.*(?:take-?off|landing)).*\bclearance\b", re.I)


def for_enter(text):
    """Does this step want Enter pressed?"""
    return bool(TELL.search(text) or ANSWER.search(text) or BARE.match(text)) and not OTHER_KEY.search(text)


def headless(lines):
    """The panel's title when a bright sky behind it leaves only "Mi i" of it, or nothing: the phase just below it is
    readable then. Believed only with a rest of the title above it, or an offer to skip or a cover to take off below it."""
    for phase in lines:
        if PHASE.fullmatch(phase["text"]) and not phase.get("radio"):
            size = max(phase["h"], 8)
            near = [l for l in lines if l is not phase and abs(l["x"] - phase["x"]) < 6 * size]
            if any(0 < phase["y"] - l["y"] < 3 * size and re.match(r"\W*(?:[O@©]\s+)?Mi", l["text"]) for l in near) \
                    or any(0 < l["y"] - phase["y"] < 25 * size and re.search(r"skip\s*to" + r"|\bR?emove\b.*\b(chocks|cover)" * ("flight" in phase["text"]), l["text"], re.I)
                           for l in near):
                return dict(phase, text="Mission Steps", y=phase["y"] - 2 * size)
    return None


def panel(lines):
    """(phase, [(text, done)]) from the text lines on the screen, or None if the panel is not shown."""
    title = next((l for l in lines if re.fullmatch(r"\W*(?:[O@©]\s+)?Mission Steps?\W*", l["text"], re.I)), None)
    title = title or headless(lines)
    if not title:
        return None
    size = max(title["h"], 8)
    below = sorted((l for l in lines if l["y"] > title["y"] + size and title["x"] - 4 * size < l["x"] < title["x"] + 20 * size
                    and not l.get("radio")), key=lambda l: l["y"])
    rows, last = [], title
    for line in below:
        if line["y"] - last["y"] > 5 * size or re.search(r"Communication", line["text"]):
            break                       # the panel ends here
        if len(rows) > 1 and line["y"] - last["y"] < 1.7 * size and not NEW.match(line["text"]):     # the same step goes on
            rows[-1] = (rows[-1][0] + " " + line["text"], rows[-1][1] or bool(line.get("green")))
        else:
            rows.append((line["text"], bool(line.get("green"))))
        last = line
    return (rows[0][0], rows[1:]) if rows else None


class Steps:
    AGAIN = 12.0        # s before pressing once more for a step that is still open
    TRIES = 4
    LATER = 120.0       # s after which the same step may be tried again

    def __init__(self, press, log=print):
        self.press, self.log = press, log
        self._shown = []        # what was said lately
        self._asked = {}        # step: (presses, when)
        self._seen = {}         # step: readings in a row that show it open
        self._when = {}         # step: when it was last read as open
        self.pressed = -99.0    # when we last pressed Enter for one
        self._down = self._land = 0             # readings in a row that send us down, that have us land
        self.phase = ""                         # the panel's heading
        self._runway = (None, 0)                # the runway it wants us to land on, and for how many readings in a row
        self._skip = (None, 0)                  # where ALT+N would take us, and for how many readings in a row
        self.landed = False     # "Taxi" comes twice in a mission
        self.low = False        # just above the runway, or rolling along it
        self.cleared = None     # when we last answered a route clearance: the game may have drawn another route since
        self._climb = (0.0, 0)  # ft the mission wants us to climb to, and for how many readings
        self._off = 0           # readings in a row with the last step, to shut everything down
        self._open = False      # a step for Enter, or one that has us wait, is still open
        self._open_since = None

    def _same(self, phase, words):
        """The key of a step. The screen reader mixes up its words now and then; that must not make it a new one."""
        for old in list(self._seen) + list(self._asked):
            if old[0] == phase and difflib.SequenceMatcher(None, words, old[1], autojunk=False).ratio() > 0.86:
                return old
        return phase, words

    @property
    def down(self):
        """The mission wants us lower."""
        return self._down > 1

    @property
    def land(self):
        return self._land > 1

    @property
    def runway(self):
        """"20" or "07L" if the open steps name the runway to land on, else None."""
        return self._runway[0] if self._runway[1] > 1 else None

    @property
    def climb(self):
        """The altitude in feet that the open steps want us to climb to, or 0."""
        return self._climb[0] if self._climb[1] > 1 else 0.0

    @property
    def skip(self):
        """"taxi", "takeoff", "descent" or "shutdown" if the panel offers to skip there, else None."""
        return self._skip[0] if self._skip[1] > 1 else None

    @property
    def shutdown(self):
        """The last step of the mission is open: hold CTRL + SHIFT + E."""
        return self._off > 1

    def waiting(self, now, patience=90.0):
        """Something is still to be said or heard first. Not for ever."""
        return self._open and now - self._open_since < patience

    def asked_again(self, text, now):
        """ATC said this. When it has waited for us in vain, the step was there and could not be read: press Enter for it."""
        if AGAIN.search(text) and not (self.low and self._land > 0) and now - self.pressed > self.AGAIN and self.press():
            self.pressed = now
            self.log("  bot: pressed Enter, as ATC is waiting for an answer")

    def stuck(self, now):
        """Enter was pressed as often as makes sense, and the step is still open."""
        return any(self._seen.get(key, 0) > 1 and tries >= self.TRIES and self.AGAIN < now - when < self.LATER and now - self._when.get(key, -99.0) < 6.0
                   for key, (tries, when) in self._asked.items())

    def half_said(self, now, patience=150.0):
        """We asked ATC for the way to the runway and have not yet read back the answer. Skipped at that point at Haikou, the
        radio stayed with the ground, and nobody ever cleared us for take-off. At Okadama it had not come after 90 s, with the same end."""
        asked = [when for (_, words), (_, when) in self._asked.items() if "request" in words and "taxi" in words]
        answered = [when for (_, words), (_, when) in self._asked.items() if "acknowledge" in words]
        return bool(asked) and (now - max(asked) < patience and max(answered, default=-1.0) < max(asked) or now - self.pressed < 6.0)

    def step(self, lines, now):
        """Call with every new reading of the screen."""
        found = panel(lines)
        if not found:
            return
        phase, rows = found
        self.phase = phase.strip()
        still = [text for text, done in rows if not done]
        self._down = self._down + 1 if any(DOWN.match(text) for text in still) else 0
        self._land = self._land + 1 if any(LAND.match(text) for text in still) else 0
        on = next((f"{int(m[1]):02d}{m[2].upper()}" for text in still if (m := ON.match(text)) and 1 <= int(m[1]) <= 36), None)
        self._runway = (on, self._runway[1] + 1 if on == self._runway[0] else 1)
        high = next((float(m[1].replace(",", ".")) * (1000.0 if m[2] else 1.0) / 0.3048 for text in still if (m := CLIMB.match(text))), 0.0)
        self._climb = (high, self._climb[1] + 1 if high == self._climb[0] else 1)
        self._off = self._off + 1 if any(SHUTDOWN.search(text) for text in still) else 0
        offer = SKIP.search(re.sub(r"[^a-z|]", "", "|".join([phase] + [text for text, _ in rows]).lower().replace("0", "o")))
        offer = offer and offer[1]
        if not offer and any(re.match(r"\W*hold\s*alt\b", text, re.I) for text, _ in rows):     # white on blue; often no more than that is read
            offer = {"preflight": "taxi", "taxi": "shutdown" if self.landed else "takeoff", "climb": "descent", "cruise": "descent"}.get(phase.strip().lower())
        if not offer and re.fullmatch(r"\W*preflight\W*", phase, re.I) and any(re.search(r"\bR?emove\b.*\b(chocks|cover)", text) for text in still):
            offer = "taxi"          # always offered there, but in front of a bright sky not even "Hold" is read
        self._skip = (offer, self._skip[1] + 1 if offer == self._skip[0] else 1)
        waits = any(for_enter(text) or re.match(r"\W*wait\b", text, re.I) for text in still)
        if waits and not self._open:
            self._open_since = now
        self._open = waits
        flat = str([phase] + [(text, done) for text, done in rows]).lower().translate(str.maketrans("01|", "oll"))
        flat = re.sub(r"[^a-z2-9]", "", flat)
        flat = re.sub(r"(hold)?a?l?t?c?(to)?skiptodescent", "", flat)        # always there, and its key is read anyhow
        # Spaces, letters and digits change from reading to reading: say only what is really another list.
        ticks = sum(done for _, done in rows)
        if flat and not any(ticks == old[1] and difflib.SequenceMatcher(None, flat, old[0], autojunk=False).ratio() > 0.93 for old in self._shown):
            self._shown = self._shown[-5:] + [(flat, ticks)]
            self.log(f"  mission step: {phase}: " + "; ".join(text + (" (done)" if done else "") for text, done in rows))
        for text, done in rows:
            if not for_enter(text):
                continue
            key = self._same(phase, re.sub(r"[^a-z]", "", re.split(r"\bto", text.lower(), maxsplit=1)[-1]))
            if done:
                self._seen.pop(key, None)
                continue
            self._seen[key] = self._seen.get(key, 0) + 1
            self._when[key] = now
            tries, when = self._asked.get(key, (0, -99.0))
            if now - when > self.LATER:         # ATC may have said something new since: the same step, another answer
                tries = 0
            if self._seen[key] < 2 or tries >= self.TRIES or now - when < self.AGAIN:
                continue
            # At Battambang "contact tower" came 38 ft above the runway. After Enter the mission went back from "Land on runway"
            # to "Approach", and the landing did not count.
            if self.low and self._land > 0:
                continue
            if self.press():
                self._asked[key] = (tries + 1, now)
                self.pressed = now
                if CLEARED.search(text):
                    self.cleared = now
                self.log(f"  bot: pressed Enter for: {text}")
            return


def main():
    from screen import Reader
    reader, steps, serial = Reader(every=1.5), Steps(inputs.GameKey(VK_RETURN)), None
    try:
        while not reader.error or "minimised" in reader.error:
            if reader.latest and reader.latest[0] != serial:
                serial = reader.latest[0]
                steps.step(reader.latest[1], time.monotonic())
            time.sleep(0.2)
        print(reader.error)
    except KeyboardInterrupt:
        pass
    finally:
        reader.close()


if __name__ == "__main__":
    main()
