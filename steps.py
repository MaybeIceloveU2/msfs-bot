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
# Steps for another key, which must never get Enter.
OTHER_KEY = re.compile(r"\b(ctrl|control|alt|shift|tab|gears?|(?:parking )?brakes?|flaps?|engines?|lights?|doors?|camera|retract|release|skip)\b", re.I)

# Steps that send us down. "Hold ALT + N to skip to descent" is always there and is none of them.
DOWN = re.compile(r"\W*(descend|start (?:the|your) descent|begin (?:the|your) descent|land|approach)\b", re.I)
LAND = re.compile(r"\W*land\b", re.I)


def for_enter(text):
    """Does this step want Enter pressed?"""
    return bool(TELL.search(text) or ANSWER.search(text)) and not OTHER_KEY.search(text)


def panel(lines):
    """(phase, [(text, done)]) from the text lines on the screen, or None if the panel is not shown."""
    title = next((l for l in lines if re.fullmatch(r"\W*(?:[O@©]\s+)?Mission Steps?\W*", l["text"], re.I)), None)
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
        self.pressed = -99.0    # when we last pressed Enter for one
        self._down = self._land = 0             # readings in a row that send us down, that have us land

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

    def step(self, lines, now):
        """Call with every new reading of the screen."""
        found = panel(lines)
        if not found:
            return
        phase, rows = found
        still = [text for text, done in rows if not done]
        self._down = self._down + 1 if any(DOWN.match(text) for text in still) else 0
        self._land = self._land + 1 if any(LAND.match(text) for text in still) else 0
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
            tries, when = self._asked.get(key, (0, -99.0))
            if now - when > self.LATER:         # ATC may have said something new since: the same step, another answer
                tries = 0
            if self._seen[key] < 2 or tries >= self.TRIES or now - when < self.AGAIN:
                continue
            if self.press():
                self._asked[key] = (tries + 1, now)
                self.pressed = now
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
