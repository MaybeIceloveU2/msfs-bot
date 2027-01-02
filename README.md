# msfs-bot: a bot that flies Microsoft Flight Simulator 2024

**Version 0.2** · Take-off, route, ATC, landing and taxi to parking, in plain Python over SimConnect.

> Tested in the game on Windows 11 with five aircraft only: Cessna 172 (G1000), Cessna 208B, Boeing 737 Max 8, Cirrus Vision Jet G2 and, for three missions, Pilatus PC-12 NGX. For use in the game only, never for real flying.
> This project is not affiliated with Microsoft or Asobo Studio.

The bot takes off, flies and lands by itself through SimConnect.
It flies the take-off and the landing by hand. In between it uses the aircraft's own autopilot: the bot turns the heading, altitude and vertical speed knobs and sets the power.
If the aircraft has no autopilot, or it does not react, the bot flies by hand all the way.
It needs 64-bit Python 3 and nothing else: no libraries, no SDK.

## What is new

### Version 0.2

- **Flies the Cirrus Vision Jet G2.** Take-offs, climbs, descents and landings, 50 landings in the game so far. Most touch down at about -80 to -120 ft/min, less than a metre from the centreline.
- **Flies the Boeing 737 Max 8.** Engine start, pushback, taxi, take-off, autopilot and landing. Two landings in the game so far (KSEZ and KLAX), so this is much less proven than the Vision Jet.
- **Works with Career mode.** `python fly.py --career` flies a whole mission: fuel and maintenance, skips, take-off, landing, shutdown. With `--until` it picks and flies VIP missions one after another until you have the credits you want. With the Vision Jet it has completed 47 of 53 Career missions. The four failures and their causes are in [TESTS.md](TESTS.md).
- Follows the PAPI lights, checks whether the runway is long enough, and learns how each aircraft answers its controls.
- Leaves the parking spot by itself, and turns round on the runway where all the exits are behind it.

### Version 0.1

- First version: circuits, flight-plan routes, ATC, landing and taxi to parking with the Cessna 172 and 208B.

## How to fly

1. In the game, choose an aircraft (see the tested ones above). Start on the **runway** with the engine running, or at a **parking spot** (see "Leaving the parking spot").
2. You do not have to press Ready to Fly. The bot does, then gets into the cockpit and checks fuel, weight, gear, doors and wind.
3. Turn off the piloting aids in Assistance Options. They may fight the bot for the controls.
4. Check first without touching the controls: `python fly.py --dry-run`
5. Fly a circuit: `python fly.py`
   Or fly the route planned in the game and land at the destination: `python fly.py --mission`
   Or fly a whole Career mission: `python fly.py --career` (see "Career mode")

**To take back control:** press Ctrl+Alt+Q in the game, or Ctrl+C in the window where the bot runs.

## Keyboard and stick lock

While the bot flies, key presses do not reach the game. This holds only while the game window is in front; other programs work as usual. Esc, Alt+Tab and the Windows key still work.
The bot keeps writing over the stick's elevator, aileron, rudder and throttle. The game has no real way to switch a stick off, so its other buttons and the mouse still work.
The lock ends when the bot ends. Use `--no-lock` if you do not want it: holding the stick over then takes back control.

## ATC

- Waits for the take-off clearance where the airport has a tower.
- Opens the game's radio window (the `\` key), reads it, and picks the acknowledgement when ATC talks to us. If you are using another window, the game comes to the front for about half a second while the radio window opens.
- The text is read from the screen by Windows' own text recognition, on this computer. No picture is sent anywhere. Altitudes, runways and clearances also come from the game's variables.
- Follows altitudes, headings, the landing runway, go-around, and "hold" before the take-off.
- With `--mission` it tunes the destination's tower and asks for the landing. If there are several towers, it tries them in turn. In Career the game does the tuning.
- **If the landing clearance does not come, it lands all the same**, unless you use `--wait-to-land`.
- IFR plans: flies the points of the game's plan, changes stations when handed over, and descends as ATC says. If ATC falls silent on the way, the bot cannot put that right.
- Does not call the departure tower again on the way, even if the game's menu still offers it.
- On a flight from San Francisco to Los Angeles the game never handed us over from the departure tower, so the arrival tower offered no menu to ask for the landing or the taxi. The bot landed and parked **without clearance**. The cause is still unknown.
- Switch it off with `--no-atc`.

## Career mode

### Mission Steps

- The bot reads the Mission Steps panel. When a step says "Press Enter ...", it presses Enter, checks for the green tick, and presses again up to 4 times.
- In Career it answers ATC with Enter only, when a Mission Step asks for it. It does not tune the radio or choose from the ATC menu.
- It climbs to the altitude a step asks for ("Climb to 4550m"), and descends by the altitudes of the game's route.
- `python steps.py` runs this part alone.

### A whole mission (`--career`)

- Start from the mission page with the Fly button, or with the aircraft already parked in the mission.
- Before the flight it opens Manage Aircraft. It has any part repaired that is not Good or is close to its next check, and fills up to 1.5 times the fuel the mission needs, paid with in-game credits. If that does not work, it does not fly.
- On the ground it takes the skips (holding ALT+N) to the taxi and to the take-off, after pressing Enter for the steps that ask for it.
- In the air it climbs until the game offers the skip to the descent, takes over from the new place, and lands.
- Clear of the runway it skips to the parking spot and holds Ctrl+Shift+E to shut down. If the game offers no skip, it drives there itself.
- The game takes a share of the pay for the skips. In our flights 40-74 % of the offer was left.
- If a step stays open after 4 presses before the take-off, it tries the skip first, and only then ESC and Restart, at most 3 times. It never restarts in the air or after the landing: that made the mission fail.
- It lands on the runway of the mission's route, not at the position ATC gives, which was once 2 km off after a skip.

### Mission after mission (`--career --until 3000000`)

- Flies VIP missions (Private Transfer, Private Charter and the like) until the in-game credits reach that number.
- Takes the mission that leaves the most after moving the aircraft there, if both runways are long enough and the move costs at most 20 % of the pay. It never buys an aircraft.
- Written for the Vision Jet and a 1920 x 1080 screen with the game in English.

## Leaving the parking spot

- At a parking spot the bot starts the engine, switches on radio, screens and lights, asks ATC for the way, stops at the hold line, asks for the take-off, and enters the runway only when cleared.
- If it stands with its nose to a building, it calls the pushback tractor first, after checking that the space behind is free.
- If it finds no safe way out, it stays where it is with the brake on.
- If the taxiway meets the runway in the middle and too little is left ahead, it drives back to the start and turns round there.
- Tried in the game at Nagasaki and Haneda, but in parts. The whole sequence in one go has only been simulated.
- If the tower keeps us waiting, the bot listens on. After 5 silent minutes it tries another tower (simulated only). Busy airports such as Haneda can take long.

## Routes and landing

- `--mission` with propeller aircraft: NAV follows the GPS route until about 15 km are left, then the bot joins the circuit and lands by hand. Tried in the game.
- `--wait-for-atc` stays at cruising altitude until ATC lets us descend. Tried in the game.
- `--wait-to-land` flies over the airport first, then circles until ATC lets us land. Flying over it was tried in the game, the clearance only in the simulation.
- After a gust near the ground forces a go-around, the bot aims up to 800 m further down the runway, if it is long enough (simulated only). This comes from a flight to Hamamatsu with 30 kt of wind, where the bot could not land and the user did.
- `--near` flies a tight circuit for propeller aircraft: about 7-8 minutes instead of 11.5. Tried with the Cessna 172 at Bastia. Not for `--mission` or jets.

## PAPI lights

- The bot takes the position and angle of the PAPI lights from the game's airport data and flies that angle (two white, two red). This works with every aircraft.
- The colours it prints are calculated from our position, not seen on the screen.
- If the runway has no lights, or their angle is outside 2.5-4 degrees, it flies 3 degrees.

## Boeing 737 Max 8

- Tried in the game at Los Angeles in Free Flight, in parts: engine start, pushback, taxi to the hold line, ATC, take-off, autopilot.
- Landed at Sedona (KSEZ runway 03, 1,558 m): -79 ft/min, 0.7 m from the centreline. A tailwind of 10-16 kt made it stop at the very end of the runway.
- Flew San Francisco to Los Angeles in Career at 29,000 ft and landed on 07L: -208 ft/min, 0.4 m from the centreline. The bot was restarted once in the air, the speedbrake was helped from outside, and **the mission itself did not complete**.
- After the landing it stops on the runway. `python fly.py --park` drives on to the gate. Tried once: 4 km to Gate 12B, where a catering truck stood in the way 26 m before the end.
- Switches the anti-ice on below 10 °C and off again when it is warmer or on the ground.
- Puts the speedbrake out half way if it is too high to come down at idle (simulated only).
- The 737 ignores some of the game's standard commands, so the bot uses this aircraft's own levers. Other airliners may need changes.
- On runways shorter than 2,200 m it touches down earlier and slower and brakes fully.
- If the game gives two different heights for the runway, it flies over it first to measure.

## Cirrus Vision Jet G2

- The bot flies jets of up to 8 tonnes like light aircraft with a jet engine: no reverse, no speedbrake, rudder steering on the ground.
- This is the most tested aircraft: two flights in Free Flight (Suvarnabhumi to Don Mueang) and 53 Career missions.
- It ignores the game's standard parking brake command, so the bot uses the switch in the cockpit.
- Below about 77 kt it can give full power by itself, which upsets the approach. When the bot sees that, it lands about 10 kt faster (simulated only; tried by hand once, at Gimpo).
- Taxiing after the landing was tried in the game. Starting the engine at the parking spot was not: Career skips it.

## Is the runway long enough?

- The bot works out the distance it needs from speed, altitude, slope and wind, and adds 15 %. Tailwind counts 1.5 times, headwind half.
- Before the flight: if the destination's runway is too short even without wind, it does not take off.
- On the approach it keeps measuring the wind. If the runway is too short, it goes around and tries once more. After that it circles and does not land until ATC gives another runway or you take over with Ctrl+Alt+Q. **It does not look for another airport, and does not watch the fuel while circling.**
- If the wind changes after the touchdown, all it can do is brake fully.
- Cargo missions: four flown. Cessna 208B from Arezzo to a 497 m runway at Rheine (grade S); PC-12 from Tournon to Pajares de los Oteros (grade C: it crashed on the first take-off) and from Stadtlohn to Hniezdne (grade A, but it came down with the wheels up; the wheels came down on the next flights), and from Cape Canaveral to Wakefield (failed: "You landed in the wrong place", see TESTS.md). The bot does not choose cargo missions by itself; accept one in the game and start `python fly.py --career` on its page.
- The braking figures of the Cessna 208 and the 737 come from landings in the game. Those of piston aircraft are estimates.
- `--force` skips this check.

## Learning an aircraft

- While flying by hand the bot learns how strongly the aircraft answers elevator and ailerons, and adjusts its own hand. After landings it also adjusts the flare.
- It does not learn while the autopilot flies. To learn the most, fly circuits with `--no-autopilot`.
- What it has learnt is kept in `learned/`, one file per aircraft type. Delete the file to start again, or use `--no-learning`.
- It is a small model learnt from the bot's own flights, not a large neural network.
- With 72 made-up aircraft it landed 63 well without learning and 67 on the third flight with it. Some very slow propeller aircraft still land too hard.

## Parking

- After the landing the bot leaves the runway, stops when the whole aircraft is behind the hold line, and asks ATC for the way to parking.
- If all the exits are behind it, it turns round on the runway first (runways at least 27 m wide, not airliners).
- If the game shows its blue arrows, the bot follows them. It reads them from the game's saved state, not from the picture.
- Without them after about 100 seconds, it goes to the spot of the flight plan, or to another free one on the same side of the runways.
- Once parked it sets the brake and shuts the engine down. The battery stays on.
- It stops for vehicles and aircraft in the way, and before a runway someone is using.

## Options

| Option | Meaning |
|---|---|
| `--mission` | Fly the game's flight plan to the destination. Also works when started in the air |
| `--career` | Like `--mission`, by the rules of Career: check the aircraft and fuel, skip all but take-off and landing, Restart if a step is stuck |
| `--until CREDITS` | With `--career`: go on with VIP missions until the in-game credits reach this number |
| `--park` | On the ground already: only drive to parking |
| `--stay` | Stop on the runway after the landing, do not drive to parking |
| `--land` | Started in the air: go back and land on the runway we used last |
| `--no-learning` | Do not learn from this flight, nor use what was learnt |
| `--no-autopilot` | Fly by hand all the way |
| `--waypoint 13.95,100.70` | Fly over this point before landing (repeatable) |
| `--glide 4.5` | Come down to the runway more steeply than 3 degrees, over a ridge before it |
| `--other-end` | With `--mission` or `--career`: land on the same runway from its other end, when the wind is behind you on the planned one |
| `--cruise-alt 3000` | Altitude for the waypoints, feet above sea level |
| `--safe-alt 6800` | Do not go below this even if ATC says so, feet above sea level |
| `--safe-until 33.22,131.70` | `--safe-alt` no longer counts past this point |
| `--pattern-height 1000` | Circuit height above the airport, feet |
| `--near` | Tight circuit, for propeller aircraft |
| `--right` | Right-hand circuit instead of left |
| `--aim 200` | Touchdown point, metres from the start. Only used if the game gives no runway data |
| `--wait-for-atc` | Stay at cruising altitude until ATC lets us descend |
| `--wait-to-land` | Fly over the airport first, then circle until ATC lets us land |
| `--on-route` | With `--waypoint`: the points lie on the route in the aircraft's GPS, so NAV may fly them |
| `--landing-flaps 2` | Land with at most this many notches of flap, for strong wind |
| `--rotate` `--climb` `--approach` | Set the speeds yourself, in knots |
| `--pitch-gain` `--roll-gain` | Lower them if the aircraft wobbles, raise them if it is lazy (normally 1.0) |

Started in the air, the bot flies the waypoints and then holds course and altitude. Add `--land` if it should land as well.

## Limits

- **The bot has no map of the mountains.** Near the destination it stays 1,000 to 2,000 ft above the highest ground it has flown over, unless ATC has given an altitude. That is not enough everywhere: it once flew into a mountain, and the fix has only been simulated. Prefer airports in flat country.
- If there are mountains on the way, set `--cruise-alt` above them. The bot descends by itself before the airport.
- `--mission` flies 2,000 ft above the destination if neither the plan nor `--cruise-alt` gives an altitude.
- It does not avoid other aircraft in the air.
- No helicopters, no tail-wheel aircraft. Runways should be longer than 1,000 m.

## Files

- `fly.py` the main program, `pilot.py` the bot's flying, `jet.py` the part for jets, `autopilot.py` the aircraft's autopilot, `simconnect.py` the link to the game
- `mission.py` reads the game's flight plan, `atc.py` the radio, `screen.py` reads text from the screen, `inputs.py` locks the keyboard, `taxi.py` drives on the ground
- `preflight.py` Ready to Fly and the check before the flight, `learn.py` the learning, `steps.py` the Mission Steps, `career.py` the rules of Career
- `terrain.py` looks for hills before the runway on a public map (opentopodata.org), to which only the position of the airport is sent
- `probe.py` only reads the state of the aircraft
- [TESTS.md](TESTS.md) what passed and what did not, in the simulation and in the game
- `test_*.py` and `flight_model.py` the tests, which need no game
- `logs/` a CSV file of every flight, and the radio messages that were read
