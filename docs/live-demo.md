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
**Enter**, switch back to the browser. The run takes 2 minutes and
**everything stays on screen afterwards**, so you never have to keep up with it.

| After Enter | On screen | Say (roughly) |
|---|---|---|
| 0:00-0:36 | 4 trucks leave Brisbane, all green | "Four trucks driving Brisbane to Sydney. Each one plays a scenario. The Telstra APIs are mocked to their documented contracts." |
| ~0:36 | **TRK-004** turns blue: known outage. *False alarms avoided* goes to 1 | "This truck just lost signal, but Telstra reports an outage right there. The network explains it, so nobody is woken up. That's the false alarm today's platforms raise." |
| ~0:51-0:54 | **TRK-002**: medium *location uncertain*, then **high** *GPS spoofing* | "This one's GPS is frozen while the network sees the SIM driving away. Medium first, then high once the evidence adds up." |
| ~1:15 | **TRK-003**: high *jamming suspected* | "This truck went silent with no outage and no dead zone to explain it. That's jamming." |
| ~1:09 and ~1:30 | *Escalated, no ack* counts up | "Nobody acknowledged within 5 minutes, so it's escalated automatically." |
| ~1:45 | TRK-003 reconnects and shows *all good* in the fleet list; its alert stays | (Nothing to say. If asked: the alert stays until a dispatcher acknowledges it.) |
| after the run | Click the **TRK-002** button on its alert: the map flies to it. Open **Steps** under *AI investigation* and **Evidence** | "An AI investigator checks every alert with the network APIs: a fresh network fix, outages, the SIM, nearby trucks. Every step is logged. It can escalate an alert, never silence one." |

Then back to the slides.

**Replay**: Enter in the terminal starts again from zero (only if you need it).
**Quit**: `q` + Enter, or close the terminal. Everything stops.

## If anything goes wrong

Rule: if the demo isn't working **within 15 seconds**, play the backup video and
talk over it. Don't debug in front of the judges. The video shows the same three
moments.
