# Test status

Last updated: 2027-01-02. **PASS** = did what it should. **PARTIAL** = got there, but with help or with a known flaw. **FAIL** = did not. **NOT TRIED** = only written or only simulated.

## 1. Automated suites (no game needed)

Run with `python test_<name>.py`. All eleven were run on 2027-01-02 and passed.

| Suite | What it checks | Cases printed | Result |
|---|---|---|---|
| `test_pilot.py` | Circuits and landings of propeller aircraft: wind, gusts, slow or quick controls, no levelling off right after take-off, no extra circle after a new altitude, another route from ATC in the air | 31 | PASS |
| `test_jet.py` | Boeing 737 and small jet: landings, speed on final, high-drag approach, arriving too high, a mountain on the circuit, an engine that takes over when slow, an autopilot that weaves in the wind | 41 | PASS (1) |
| `test_fly.py` | Whole flights against a pretend simulator: ATC, missions, parking, service cars in the way, faults, ice protection | 64 | PASS |
| `test_taxi.py` | Way to the stand and to the runway, hold lines, pushback, backtrack, turning round after the landing, traffic on the runway, lining up when already on a crossing runway, leaving the runway when no stand will do, not braking for our own echo | 24 | PASS |
| `test_runway.py` | Landing distance, tailwind, refusing a runway that is too short, landing on a short strip, grass runways, a tailwind that drops low down | 22 | PASS |
| `test_preflight.py` | "Ready to fly", aircraft check before the flight | 7 | PASS |
| `test_atc.py` | Understanding ATC, and what to ignore | 5 | PASS |
| `test_mission.py` | Reading the game's flight plan | 2 | PASS |
| `test_learn.py` | Learning how an aircraft answers its controls | 1 + 24 aircraft | PASS (2) |
| `test_steps.py` | Reading the Mission Steps panel, also when its title cannot be read | - | PASS |
| `test_career.py` | Hangar, fuel, skips, Restart, choosing the next VIP mission, "Mission Failed" | - | PASS |

(1) The case "small jet, much drag" passes on its speed, but touches down at -581 ft/min, which is too hard.

(2) 24 made-up aircraft, compared with and without learning: 21 land well without it, 22 with it. The other two land too hard (-380 and -499 ft/min) either way; the suite prints them but does not count them as a failure.

## 2. Flights in the game (Microsoft Flight Simulator 2024)

| Date | Aircraft | Flight | Mode | Touchdown | Result | Notes |
|---|---|---|---|---|---|---|
| 12-29 | Cessna 208B | RJFM - RJFO | Free Flight | -109 ft/min, 0.7 m off | PARTIAL | Parked, engine off. Restarted three times after landing |
| 12-29 | Cessna 208B | RJFU - RJFS | Free Flight | -124 ft/min, 0.5 m off | PARTIAL | Parked. Engine start and one ATC call by hand |
| 12-29 | Cessna 208B | RJFK - RJOA (IFR) | Free Flight | -105 ft/min, 0.0 m off | PARTIAL | Parked. Some radio changes by hand |
| 12-29 | Boeing 737 Max 8 | KLAX - KSEZ | Free Flight | -79 ft/min, 0.7 m off | PARTIAL | Stopped at the very end of a 1,558 m runway |
| 12-29 | Boeing 737 Max 8 | KSFO - KLAX | Career | -208 ft/min, 0.4 m off | FAIL | Landed and parked, but the mission never completed |
| 12-30 | Cessna 172 | RJKS - RJNH | Career | by the user | FAIL | Two go-arounds, then the user landed. Mission not completed |
| 12-30 | Cessna 172 | RJTT circuit | Free Flight | -255 ft/min, 4.2 m off | PARTIAL | A firm landing. Parked, engine off |
| 12-30 | Cessna 172 | LFKB circuits (5) | Free Flight | -140 to -209 ft/min | PASS | Four good landings in a row, within 2 m |
| 12-30 | Cessna 172 | RJAZ - RJTT | Career | none | FAIL | "You took off without receiving take-off clearance" |
| 12-30 | Cessna 172 | RJOC - RJBT | Career | -223 ft/min, 0.3 m off | FAIL | Landed and parked. Skipping from the ground then crashed the mission |
| 12-30 | Vision Jet | VTBS - VTBD (2) | Free Flight | -67 and -116 ft/min, 0.1 m off | PASS | Each in one run |
| 12-31 | Vision Jet | VVVH - ZGBH | Career | -80 ft/min | PARTIAL | **Mission completed**, grade B, 134,940 Cr. Hangar, ground skips and shutdown by hand; bot restarted twice in the air |
| 12-31 | Vision Jet | VVPO - VVGL | Career | none | FAIL | Bot pressed Restart in the air: "You landed in the wrong place" |
| 12-31 | Vision Jet | ZGBH - ZLUU | Career | -93 ft/min, 0.1 m off | FAIL | Landed well, then "You crashed your aircraft" while taxiing to the stand |
| 12-31 | Vision Jet | ZGGG - ZJHK | Career | -79 ft/min, 0.4 m off | PARTIAL | **Mission completed**, +86,084 Cr. One go-around (came in too high; fixed). Bot restarted by hand on the ground |
| 12-31 | Vision Jet | ZSUU - ZGZH | Career | -97 ft/min, 0.0 m off | PARTIAL | **Mission completed**, +75,252 Cr in 31 min. Bot restarted once in the air (altitude step not ticked; fixed) |
| 12-31 | Vision Jet | ZGUU - ZGUL | Career | -83 ft/min, 0.0 m off | PASS | **Mission completed**, +44,371 Cr |
| 12-31 | Vision Jet | ZGZH - VVGL | Career | -93 ft/min, 0.0 m off | PASS | **Mission completed**, +122,917 Cr |
| 12-31 | Vision Jet | VVCO - ZGZJ | Career | -94 ft/min, 0.0 m off | PASS | **Mission completed**, +134,451 Cr. By itself from the headquarters to the pay |
| 12-31 | Vision Jet | ZJHK - ZWUU | Career | none | FAIL | Skipped before the taxi clearance was read back; take-off clearance never came, Restart hung the game. Lost 28,017 Cr. Fixed |
| 12-31 | Vision Jet | VVKP - VVVH | Career | -87 ft/min, 0.0 m off | PARTIAL | **Mission completed**, +76,568 Cr. Bot restarted once in the air (it had learnt wrong controls; fixed) |
| 12-31 | Vision Jet | ZGSZ - ZWAI | Career | -79 ft/min, 0.0 m off | PASS | **Mission completed**, +40,106 Cr |
| 12-31 | Vision Jet | ZGUL - ZUAS | Career | -80 ft/min, 0.2 m off | PASS | **Mission completed**, +119,330 Cr |
| 12-31 | Vision Jet | VHSK - ZSQZ | Career | -117 ft/min, 0.0 m off | PASS | **Mission completed**, +172,600 Cr |
| 12-31 | Vision Jet | RJOI - RKSW | Career | -90 ft/min, 0.0 m off | PASS | **Mission completed**, +87,839 Cr |
| 12-31 | Vision Jet | RKTP - ZYTL | Career | -80 ft/min, 0.1 m off | PARTIAL | **Mission completed**, +132,261 Cr. Missed ATC's second altitude order and stayed 15 min at 5,900 ft until the bot was restarted (fixed); the hold-short stop was not counted at first (fixed) |
| 12-31 | Vision Jet | ZKCH - ZYYY | Career | -147 ft/min, 0.5 m off | PASS | **Mission completed**, +129,383 Cr |
| 12-31 | Vision Jet | RKPU - RJBT | Career | -98 ft/min, 0.0 m off | PARTIAL | **Mission completed**, +94,266 Cr. One go-around; all exits were behind the aircraft, so the bot stopped on the runway (it now turns round and drives back, seen in the game) |
| 12-31 | Vision Jet | RJOB - RKCH | Career | crashed | FAIL | After the skip the bot flew its own circuit at 1,500 ft and hit a mountain. It now stays 2,000 ft above the highest hills it has seen (tested in the simulation only) |
| 12-31 | Vision Jet | RKES - RJOC | Career | -72 ft/min, 0.1 m off | PASS | **Mission completed**, +126,431 Cr |
| 12-31 | Vision Jet | RJOC - RJAF | Career | -82 ft/min, 0.0 m off | PARTIAL | **Mission completed**, +76,325 Cr. The radio window covered the offer to skip to the shutdown, so the bot parked and stopped there (fixed) |
| 12-31 | Vision Jet | RJNF - RJOM | Career | -81 ft/min, 0.2 m off | PASS | **Mission completed**, +111,246 Cr |
| 12-31 | Vision Jet | RJOM - RJBT | Career | -86 ft/min, 0.3 m off | PARTIAL | **Mission completed**, +88,216 Cr. Stayed at 14,000 ft although ATC and the Mission Step wanted 15,000 (fixed in the air). Turned round on the runway by itself |
| 12-31 | Vision Jet | RKPU - RKSS | Career | -93 ft/min, 0.1 m off | PARTIAL | **Mission completed**, +198,066 Cr. One go-around: at 77 kt the aircraft kept giving full power by itself, which upset the approach. Bot restarted in the air to land at 88 kt. It now does so by itself (tested in the simulation only) |
| 12-31 | Vision Jet | ZKSK - ZLIY | Career | -101 ft/min, 0.4 m off | PARTIAL | **Mission completed**, +111,714 Cr. Skipped while ATC was still talking, so one step stayed open; on the base leg the autopilot weaved 25 degrees to either side in the wind. Both changed since |
| 12-31 | Vision Jet | ZFEC - RKNW | Career | -63 ft/min, 0.2 m off | PARTIAL | **Mission completed**, +132,752 Cr. Filled up too little and did not start until run again (fixed); could not read the screen for 90 s after the take-off, so the Mission Steps then were not answered by the bot |
| 12-31 | Vision Jet | RKCH - RJOM | Career | -92 ft/min, 0.3 m off | PASS | **Mission completed**, +87,735 Cr. By itself from the headquarters to the pay |
| 12-31 | Vision Jet | RKCH - RJOM | Career | -81 ft/min, 0.1 m off | PASS | **Mission completed**, about +71,000 Cr. after the fuel. Before it the bot waited twice in the hangar: a button in front of a bright window could not be read (fixed); from there to the pay by itself |
| 12-31 | Vision Jet | RKTA - ZYTL | Career | -68 ft/min, 0.0 m off | PASS | **Mission completed**, about +70,000 Cr. after the move and the fuel. By itself from the headquarters to the pay; slow to leave the long runway (8 kt over about 2 km) |
| 12-31 | Vision Jet | RKTP - RKNN | Career | -88 ft/min, 0.5 m off | PASS | **Mission completed**, about +95,000 Cr. after the move and the fuel. By itself from the headquarters to the pay |
| 12-31 | Vision Jet | RKCH - RKSS | Career | -79 ft/min, 0.7 m off | PARTIAL | **Mission completed**, about +76,000 Cr. after the move and the fuel. First with the faster taxi (19 kt on the runway). Stopped in front of the hold line instead of behind it (fixed), so the last steps stayed open; driven on with a one-off script until the game counted it |
| 12-31 | Vision Jet | RKTN - RJOM | Career | -94 ft/min, 0.0 m off | PASS | **Mission completed**, about +155,000 Cr. after the move. Stopped behind the hold line by itself. Too slow: a hill far from the field made the circuit higher and longer, up to the next hills, and it went round again and again, 40 minutes lost (fixed since) |
| 01-01 | Vision Jet | RJOM - RKCH | Career | -88 ft/min, 0.4 m off | PARTIAL | **Mission completed**, about +95,000 Cr. after the fuel. One circuit only, 22 minutes from the skip to the touchdown. The only exit was behind us and the stands right behind its hold line: the bot stayed on the runway (fixed); started again, it turned round and drove to the stand |
| 01-01 | Vision Jet | RJNK - RJSN | Career | -77 ft/min, 0.1 m off | PASS | **Mission completed**, +104,030 Cr. before the move and the fuel. 18 minutes from the skip to the touchdown, one circuit, down by ATC's altitudes. The game itself crashed after the shutdown; opened again, it still paid |
| 01-01 | Vision Jet | RJSD - RJBT | Career | -99 ft/min, 0.5 m off | PARTIAL | **Mission completed**, about +182,000 Cr. after the move and the fuel. The bot stopped before the take-off: runway 28 of Sado had to be taken from its far end, and is only 25 m wide (fixed; it turned round there and was off the ground after 447 m). First approach too fast, without flaps: went around by itself (fixed since), landed on the second |
| 01-01 | Vision Jet | RKTN - RJBT | Career | -101 ft/min, 0.5 m off | PARTIAL | **Mission completed**, about +112,000 Cr. after the moves and the fuel. The bot stopped twice before the flight: the whole weight on the fuel page could not be read, nor the title of the Mission Steps in front of a bright sky (both fixed). Above the hills first, then down again; landed on the first approach, with the flaps out |
| 01-01 | Vision Jet | ZJIH - RKSD | Career | -84 ft/min, 0.0 m off | PARTIAL | **Mission completed**, about +270,000 Cr. after the move and the fuel: the most so far. The bot stopped before the take-off: the game gives runway 12 of ZJIH the wrong way round (fixed). Took off with 18 to 31 kt of wind from behind and the left, at most half a metre beside the middle until it was off the ground |
| 01-01 | Vision Jet | RJSC - RJTA | Career | -63 ft/min, 0.0 m off | PASS | **Mission completed** without a stop, about +68,000 Cr. after the moves and the fuel |
| 01-01 | Vision Jet | RJSN - RJCY | Career | -79 ft/min, 0.1 m off | PASS | **Mission completed** without a stop, about +98,000 Cr. after the move and the fuel |
| 01-01 | Vision Jet | RJCO - RJSA | Career | did not take off | FAIL | The ground controller did not answer, the bot skipped to the runway, and the request for the take-off never went through. Restart as it should, but the game then loaded for more than 5 minutes: closed and opened again, the mission was gone. It waits longer for the answer now |
| 01-01 | Vision Jet | RJSF - RJAF | Career | did not take off | FAIL | First 36 kt of wind, straight from ahead, which the bot refused (it judges the wind by the runway now). Then the same as at Okadama: our call to the ground stayed at "Queued for sending", so no clearance; the Restart loaded for more than 5 minutes. The game's ATC, not the bot, as far as we can tell |
| 01-01 | Vision Jet | RJSC - RJAF | Career | -89 ft/min, 0.1 m off | PASS | **Mission completed**. ATC answered again, without any change on our side. Before it the tank was empty and the bot did not find "Manage Fuel", whose first letter was not read: fixed. Down between mountains to 2,160 ft, slowly: 28 minutes from the skip to the stop |
| 01-01 | Vision Jet | RJNF - RJBK | Career | -186 ft/min, 0.6 m off | PASS | **Mission completed**. Started far too high on the final, on the glide path at 2,300 ft; firmer than usual. ATC complained once that we were 500 ft low, when we were already on the final |
| 01-01 | Vision Jet | RJOI - RKRN | Career | -95 ft/min, 0.1 m off | PASS | **Mission completed**. "Fly to RKRN" stayed open to the end, which did not matter |
| 01-01 | Vision Jet | RKTA - ZYTL | Career | -78 ft/min, 0.0 m off | PASS | **Mission completed**. "Press to cancel IFR" never ticked, however often Enter was pressed; the mission ended well all the same. The mission that did not show our aircraft twice before (#TAH8310) did this time |
| 01-01 | Vision Jet | ZBCZ - ZCAN | Career | -95 ft/min, 0.3 m off | PASS | **Mission completed**. Airport codes with a Z, which the text recognition tears apart ("Z NAA"), are read since this flight; such missions were passed over before. ATC kept asking for FL250 during the approach |
| 01-01 | Vision Jet | ZBNY - ZBHH | Career | -88 ft/min, 0.2 m off | PASS | **Mission completed**. 52 kt of wind at the height of the descent, and 27 minutes from the skip to the stop |
| 01-01 | Vision Jet | ZBHH - ZBBB | Career | -105 ft/min, 8.9 m off | PASS | **Mission completed**. Rolled 11 degrees to either side between 120 and 40 ft, and came down 9 m beside the centreline |
| 01-01 | Vision Jet | ZSWH - ZBTJ | Career | -79 ft/min, 0.0 m off | PASS | **Mission completed**. The game had crashed while the aircraft was being moved there. The bot orders the check-up itself since this flight: it found 21 worn parts, which were maintained before take-off. 9 minutes on final at 95 kt |
| 01-01 | Vision Jet | ZHEE - ZSYN | Career | -97 ft/min, 0.0 m off | PASS | **Mission completed**. 18 minutes from the choice to the pay |
| 01-01 | Vision Jet | ZWAI - RCSS | Career | -154 ft/min, 0.2 m off | PASS | **Mission completed**. First mission found by reading the airports enlarged, and the first flown in at 150 kt while the last turn was far away |
| 01-01 | Vision Jet | ZSUU - VVVH | Career | -95 ft/min, 0.1 m off | PASS | **Mission completed**, flown all the way in 2 h 6 min: at 26,500 ft ATC saw us at FL250, the climb step stayed open and no skip was offered. It paid more than a skipped flight. Now the bot climbs on while that step is open |
| 01-01 | Vision Jet | ZGBH - ZGGG | Career | -111 ft/min, 0.1 m off | PASS | **Mission completed**. The step "cancel IFR" was never ticked after the landing; the skip to the shutdown led past it |
| 01-01 | Vision Jet | ZGMX - RCSS | Career | -119 ft/min, 0.1 m off | PASS | **Mission completed** |
| 01-01 | Cessna 208B Cargo | LIQB - ETHE | Career | -157 ft/min, 0.2 m off | PARTIAL | **Mission completed**, grade S, +446,710 Cr.: the first cargo mission and the first with the Caravan. The cargo made it 420 kg too heavy; off the ground after 261 m of 660 m, after a backtrack and a U-turn. On the 497 m runway it touched down only 3 m behind the start (it aims 50 m further in since then, which has only been simulated) and stood after 239 m. Started again three times: the hangar page was taken for a flight, the weight was refused, and once in the air for a faster approach. Mission chosen and aircraft moved by the user |
| 01-01 | Pilatus PC-12 NGX | LFKA - LEOS | Career | -82 ft/min, 0.4 m off | PARTIAL | **Mission completed**, grade C only, +2,660 Cr. (an employer's aircraft: 95% commission). First flight with the PC-12. **The first take-off ended in a crash behind the runway**: the PC-12 writes its own power lever over ours, so it ran the whole 797 m idling; the game put it back at the hold line. Since then the lever goes by its axis, and a turboprop that gives under 45% after 12 s rejects the take-off. Not refuelled before the flight: 43 kg left at the end. Restarted six times in all. The sink rate swung between -200 and -900 ft/min on the final, and after the landing it missed the turn off the runway and ended in the grass |
| 01-01 | Pilatus PC-12 NGX | EDLS - LZSR | Career | on its belly | PARTIAL | **Mission completed**, grade A, +2,840 Cr. Runway of 546 m behind a ridge: 4.7 degree approach, reverse thrust and a stronger hand on the elevator were added on the way (five restarts of the bot in the air). First approach broken off without need, over the ridge. The second floated along the falling runway; the go-around came too late and took the gear in, so it sank onto the runway with the **wheels up**. Since then the flare follows the ground, and the gear stays out until 150 ft |
| 01-01 | Pilatus PC-12 | KXMR - KAKQ | Career, cargo | -51 ft/min, 0.5 m off; then -100 ft/min, 0.5 m off | FAIL | **Mission failed: "You landed in the wrong place"**. After the skip the bot flew a wide circuit (11 minutes) and landed on runway 02 as planned, but the game had changed to runway 20 a few seconds before the touchdown and still wanted "Fly to KAKQ". Took off again and landed on 20; the step stayed open. On that final the power lever jumped to 80-99 % although the bot asked for none (probably another lever on the desk), 97 kt at the touchdown, and the aircraft left the runway to the left |
| 01-02 | Pilatus PC-12 | EGBK - ESFI | Career, cargo | -87 ft/min, 0.1 m off | PARTIAL | **Mission completed**, grade S (99 %, 100 %, 99 %; aviator 100 %). Took off from runway 31 instead of 21R, because the hold line lies on the crossing runway (fixed, simulated only). After the landing the bot found no stand it fits into and stopped on the runway; now it drives back and off the runway behind the hold line, seen in the game |
| 01-02 | Pilatus PC-12 | EPSB - LUBL | Career, cargo | -191 ft/min, 0.1 m off | PARTIAL | **Mission completed**, grade A (99 %, 100 %, 98 %), +2,340 Cr. Backtracked and lined up on the ordered runway 04 by itself. After the skip to the descent the radio window showed the orders of the climb again and the bot turned to an old heading: started again once in the air; within reach of the destination it no longer follows such headings. Ice protection was switched on by hand in the climb; the bot does it itself since then, seen once at 8 degrees. Two presses of Enter did not reach the game because another window was in front |
| 01-02 | Cessna 208B | ESMA - EGSJ | Career, cargo | -9 ft/min, 1.0 m off | PARTIAL | **Mission completed**, grade S (97 %, 100 %, 98 %; aviator 100 %). Two approaches broken off: 19 to 23 kt of tailwind high up on a runway of 799 m, 13 kt on the ground; a light aircraft now decides at 300 ft. After the skip an old order of ATC made it climb away from the field (ignored now); started again in the air for each of these. The runway is 18 m wide with its exits behind us: turned round by a hand-made script; the bot can do it itself since then, simulated only. The tank was not topped up: the mission needed 663 kg and had 682; the bot pressed PAGE UP, and with the cargo aircraft PAGE DOWN is the key that fills (it finds that out now: 818 kg at WIBB) |
| 01-02 | Pilatus PC-12 | VIAH - VGRJ | Career, cargo | -95 ft/min, 0.2 m off | PARTIAL | **Mission completed**, grade A (99 %, airline procedures 75 %, 98 %; aviator 100 %), +2,660 Cr. At the hold line two service cars that stood still, but that the game gave 20 kt, kept the bot off the runway: it gave up once and was started again three times until it ignored them (fixed, seen in the game). Another window lay over the game when the skip to the descent was offered, and the bot used up its three tries; the skip was pressed by hand (such tries no longer count, simulated only) |
| 01-02 | Pilatus PC-12 | VTX5 - WMKN | Career, cargo | - | FAIL | **Mission lost, no grade.** After take-off the bot lowered the nose to gain speed, flew level at 50 to 70 ft for ten seconds and hit an obstacle. The game put the aircraft back in the air, where nobody flew it for about a minute, until the bot was started again. At 13,600 ft the game stopped the mission with its own "Unexpected error" (308-1006-00000); whether the crash had to do with it is not known. Since changed: near the ground height comes before speed (seen in the game at WIBB, 1,000 to 1,300 ft/min), and the bot flies on by itself when it is put back (simulated only) |
| 01-02 | Pilatus PC-12 | WIBB - VDBG | Career, cargo | -71 ft/min, 0.1 m off | PARTIAL | **Paid in full (+2,170 Cr.), but only after a restart of the game, and no grade was shown.** "Press to contact tower" came 38 ft above the runway, the bot pressed Enter, and the panel went back from "Land on runway 07" to "Approach: Fly to VDBG". The same had happened at KAKQ. Two more landings there (-46 and -86 ft/min), and a pass 26 m from the middle of the field did not help. After the shutdown with Ctrl+Shift+E the panel stayed as it was and the pause menu no longer opened; the game was restarted, and then showed the payout. Since changed: no Enter below 150 ft on the final while the landing step is open (simulated only; that the Enter was the cause is likely, not proven). A new altitude from ATC on the downwind leg cost a whole extra circle (fixed, simulated only). Before, "acknowledge handoff" was never ticked despite many tries |
| 01-02 | Pilatus PC-12 | RJOW - ZBTL | Career, cargo | -116 ft/min, 0.0 m off | PASS | **Mission completed** in one run, nothing by hand in the air, grade A (99 %, airline procedures 75 %, 99 %; aviator 100 %), +2,850 Cr. "Announce Final" came at about 480 ft above the ground and had to be answered, so the height below which the bot no longer presses Enter was lowered from 500 to 150 ft |
| 01-02 | Cessna 208B Cargo | RJTF - RJNH | Career, cargo | -120 ft/min, 0.3 m off | PARTIAL | **Mission completed**, grade A (95 %, airline procedures 68 %, 98 %; aviator 100 %), +2,500 Cr. The game had hung on the fuel page and was restarted first. Took off from 788 m with some 10 kt of tailwind: off the ground after 323 m, 50 ft high after 634 m. Leaving without a flight plan, the bot knew only the last two points of the route; the game drew the others after the clearance in the air, so it was started again to read them (it now does that by itself, simulated only). After the skip ATC sent it back up to 2,100 ft each time it came down, which cost a circle; after the skip it no longer climbs for ATC (seen in the game, after another restart of the bot). "Cancel IFR" was never ticked, which did no harm |

## 3. Career features

| Feature | Simulated | In the game | Notes |
|---|---|---|---|
| Choose the next VIP mission, move the aircraft there | PASS | PASS | |
| Maintenance check and refuelling | PASS | PASS | |
| Skip Preflight and Taxi | PASS | PASS | Failed once when the panel title was unreadable; fixed |
| Grass runways: surface read from the game, 30 % more take-off run asked for, brakes counted at 60 % | PASS | not flown yet | The two figures are estimates, not measured |
| Ice protection of the PC-12 (airframe, propeller, windshield) | PASS | partly | Switched on by itself on the way to LUBL; icing itself went from 2 % to 0 after switching it on by hand |
| Backtrack on the runway and U-turn | PASS | PASS | VVPO runway 18; LIQB runway 30, only 21.5 m wide |
| Short strip with a turboprop: touch down early, brake at once | PASS | PARTIAL | ETHE, 497 m: stood after 239 m, but touched down 3 m behind the start |
| Take-off, climb on NAV, skip to the descent | PASS | PASS | |
| Steady speed on final | PASS | PASS | ZLUU: 80 to 82 kt from about 1,700 ft down |
| "Cancel IFR" step after the skip | - | FAIL | The game keeps the radio on the departure airport, so Enter does nothing. The bot flies on |
| Taxi to a military stand | PASS | FAIL | Followed the line within 0.5 m, but hit something not on the map. Cause not proven |
| Skip to shutdown, then Ctrl+Shift+E | PASS | PASS | Twice, by the bot itself |
| Brake with the gear when too high after the skip | PASS | PASS | VVGL, VVVH, ZSQZ |
| Filter the mission list for VIP and take the best paid within about 1000 km | PASS | PASS | |
| Count the cost of moving the aircraft before choosing | PASS | PASS | |
| Read a balance above a million | PARTIAL | PASS | Windows OCR skips "1,024,806"; the commas are wiped out first |
| "Reach ... m" ticked by the altimeter, not the true altitude | - | PASS | |
| Skip first, then Restart, when a step is stuck before take-off | PASS | NOT TRIED | |
| Press buttons when the game has left full screen | - | PASS | ALT+Enter had been sent by accident (Enter during a skip); now one key at a time |
| Go on by itself after "Mission Failed" | PARTIAL | NOT TRIED | Only the reading of the page is tested |
| Fly missions until a credit goal (`--until`) | PARTIAL | PASS | Goes from one mission to the next by itself |
