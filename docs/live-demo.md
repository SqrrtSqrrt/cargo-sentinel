# Live demo: the presenter's sheet

One page for pitching the demo live. Everything technical is done by one command;
the presenter only presses **Enter** and talks.

## The day before (10 minutes, once)

```bash
git pull
make demo          # macOS / Linux
py scripts\demo.py # Windows
```

The first run installs everything (1 to 2 minutes, needs internet). Then press
**Enter** once, watch the run to the end, and press **q** + Enter. If that worked,
nothing else is needed on the day.

Copy the backup video (`CargoSentinel-video-sans-son.mp4`, no sound so you can
talk over it) to the laptop's desktop **and** a USB stick.

## Before your slot (2 minutes)

1. Laptop on power, notifications off (macOS: Focus / Do Not Disturb; Windows:
   Focus assist).
2. Run `make demo` (or `py scripts\demo.py`). Every line must say **OK**. It frees
   the ports, ignores whatever `.env` says, and runs offline on the mocked APIs.
   - `!! no internet`: the dashboard shows its built-in offline map (coast,
     roads, towns) instead of the detailed one. Everything else works the same.
     Switch to the phone's hotspot only if you want the detailed map.
   - `PROBLEM:` on screen: don't debug. Use the backup video (below).
3. The browser opens the dashboard, empty. Put it full screen (macOS
   `Ctrl+Cmd+F`, Windows `F11`) and zoom to 125% (`Cmd/Ctrl` and `+`).
4. Leave the terminal open behind the browser. Optional: click **Sound off** to
   turn the alert chime on.

## During the pitch

When you reach the demo: switch to the terminal (`Cmd+Tab` / `Alt+Tab`), press
**Enter**, switch back to the browser. Then **you don't touch anything**: the
dashboard runs in presentation mode. A caption tells each moment as it happens,
and the map flies to the truck concerned. The trucks pause about 8 seconds on
each moment so the judges can read it. The run takes 2 minutes and ends on a
summary card that stays on screen.

The captions come from the real alerts, not a timer, so they can't get out of
step. Talk over them in your own words; don't read them.

| After Enter | On screen (caption + camera) | Say (roughly) |
|---|---|---|
| 0:00-0:14 | 4 trucks on the Pacific Highway, all green. Banner: *LIVE PROTOTYPE, Telstra APIs mocked* | "Four trucks driving Brisbane to Sydney. Each one plays a scenario." |
| ~0:14 | Zoom on **TRK-004**, blue. *FALSE ALARM AVOIDED* | "This truck just lost signal, but Telstra reports an outage right there. The network explains it, so nobody is woken up. That's the false alarm today's platforms raise." |
| ~0:32 | Zoom on **TRK-002**. *WATCH · MEDIUM*, with the AI's first verdict | "This one's GPS stopped moving while the network sees the SIM driving on." |
| ~0:42 | Closer on TRK-002, red, dashed trail. *HIGH ALERT · GPS SPOOFING: the network puts it 5 km from its GPS* | "Now it's certain: the tracker is lying, and the dashed line is where the truck really went. The AI investigator asked the network for a fresh fix and confirmed." |
| ~1:02 | *ESCALATED*: nobody acknowledged TRK-002's alert | "Nobody acknowledged it in 5 minutes, so it went up the chain on its own." |
| ~1:12 | Zoom on **TRK-003**, red. *HIGH ALERT · JAMMING* | "This one went silent with no outage and no dead zone to explain it. That's jamming. The dispatcher gets what to do now." |
| ~1:32 | *ESCALATED*: TRK-003 | (Let it play, or: "Same here.") |
| ~2:10 | Back to the whole fleet. *RUN COMPLETE: The tracker can lie. The network bounds the lie.* 2 attacks caught, 1 false alarm avoided, 3 AI investigations, 2 escalations | "Two attacks caught, one false alarm avoided, every alert investigated, and nobody touched a thing." |

Then back to the slides. If a judge asks, the sidebar has everything: click an
alert's truck name to fly to it, open **Steps** under *AI investigation*, or
**Evidence**.

**Replay**: Enter in the terminal starts again from zero (only if you need it).
**Quit**: `q` + Enter, or close the terminal. Everything stops.

## If anything goes wrong

Rule: if the demo isn't working **within 15 seconds**, play the backup video and
talk over it. Don't debug in front of the judges. The video shows the same three
moments.
