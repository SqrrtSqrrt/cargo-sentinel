# Demo video script (about 2 min 30)

Recorded on the local demo: simulator, mocked Telstra APIs, dashboard. Nothing
needs a network connection except the map tiles.

## Before recording

```bash
make setup          # once
make run            # terminal 1: API on :8000
make dashboard      # terminal 2: dashboard on http://localhost:8080
```

Open http://localhost:8080 full screen in the browser, zoomed to 110-125% so
the alert text reads well in the video. On macOS, record with
`Cmd + Shift + 5` (record the whole screen or a selected area).

## Shot list

| Time | On screen | Say (roughly) |
|---|---|---|
| 0:00-0:15 | README, top: the problem | "Cargo thieves blind a truck's tracker first: they spoof its GPS or jam its signal. Fleet platforms only see what the tracker says." |
| 0:15-0:35 | `docs/architecture.svg` | "CargoSentinel checks every report against what the Telstra network sees, from Signal to Insight to Decision to Action. Four Telstra APIs: location verification and retrieval, network availability, loss of connectivity." |
| 0:35-0:45 | Terminal 3: `make sim` | "Four trucks drive from Brisbane to Sydney. Each one plays a scenario." |
| 0:45-1:00 | Dashboard: TRK-004's blue "known outage" | "This truck loses signal inside a Telstra outage. The network explains it, so nobody is woken up. That's the false alarm we avoid." |
| 1:00-1:25 | TRK-002: "location uncertain", then "GPS spoofing". Point at the red network trail on the map | "This one's GPS is frozen while the network sees it driving away. Medium alert first, then high once it is corroborated. The red line is where the network really saw the truck." |
| 1:25-1:45 | Open the AI investigation and the evidence of TRK-002's alert | "An AI investigator takes the alert: it asks the network for a fresh fix, checks the SIM and nearby trucks, and confirms. Every step is logged, and it can escalate but never silence an alert." |
| 1:45-1:55 | TRK-003 "jamming suspected" with its actions; click **Acknowledge** | "This truck went silent with no outage or dead zone to explain it: jamming. The dispatcher gets what to do, and if nobody acknowledges within 5 minutes it is escalated." |
| 1:55-2:15 | Terminal: `make attacks` and the report table | "Beyond the demo: 18 attack scenarios, from slow GPS drift to forged reports and a SIM moved to the thieves' own device. 15 are caught. The 3 that aren't are small lies inside the network's accuracy and a tracker moved to another vehicle, and we show them on purpose." |
| 2:15-2:30 | `docs/pitch-slide.md` table, or the honest-fleet line | "And on 200 hours of honest driving on a noisy network: zero false high alerts. We also say what we can't catch, like a tracker moved to another vehicle." |
| 2:30-2:40 | Title card | "CargoSentinel: the tracker can lie, the network bounds the lie." |

## Tips

- `make sim` runs one tick per second (one simulated minute). Escalations
  come 5 ticks after an alert, so click **Acknowledge** on TRK-003 quickly,
  or leave it to show the escalation counter going up.
- To replay: stop `make sim`; it resets the backend when it starts again.
- Without internet the dashboard shows its built-in offline map (Natural Earth) instead of the OpenStreetMap tiles; everything else works.
- Keep the video under 3 minutes, and make the first 20 seconds about the
  problem.
