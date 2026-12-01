<p align="center">
  <img src="docs/architecture.svg" alt="CargoSentinel architecture: tracker reports and network events go through an integrity gate and a rules engine that compares GPS with the Telstra network; an AI investigator checks medium and high alerts with the Telstra APIs; the dashboard and the dispatcher act, with escalation when nobody acknowledges" width="900">
</p>

# CargoSentinel

[![CI](https://github.com/SqrrtSqrrt/cargo-sentinel/actions/workflows/ci.yml/badge.svg)](https://github.com/SqrrtSqrrt/cargo-sentinel/actions/workflows/ci.yml)
[![Security](https://github.com/SqrrtSqrrt/cargo-sentinel/actions/workflows/security.yml/badge.svg)](https://github.com/SqrrtSqrrt/cargo-sentinel/actions/workflows/security.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Catching cargo theft that GPS trackers can't see, using what the Telstra network already knows.**

Built for [Telstra IoT Fest 2026](https://telstra.brightidea.com/TIF2026).

## The problem

Organised cargo theft in Australia rarely involves someone breaking a padlock. The usual playbook is to blind the tracker first. Thieves either feed it a fake GPS signal (spoofing), so the truck looks parked at the depot while it is being driven away, or they drown out the cellular signal with a cheap jammer, so the tracker goes silent.

Fleet platforms today only see what the tracker tells them. A spoofed position looks normal, and a silent tracker looks exactly like a truck driving through a dead zone. Dispatchers get flooded with "signal lost" alerts, most of them harmless, and learn to ignore them. That is when the real theft gets through.

## The idea

The tracker can lie about its GPS. It can't lie about which cell towers it is talking to.

CargoSentinel checks every position report against the Telstra network's own view of the device. When the two disagree, or when a tracker goes dark in an area where the network is working fine, it raises an alert. When a tracker goes dark because Telstra has a known outage there, it stays quiet.

## How it works

The pipeline follows the Signal → Insight → Decision → Action flow from the brief.

| Step | What happens |
|---|---|
| **Signal** | A tracker sends its GPS position, or drops off the network. |
| **Insight** | The detection engine asks the Telstra APIs where the device really is and whether the area has an outage. |
| **Decision** | A scoring engine turns those answers into a verdict (below). Then an **AI investigator** takes every medium or high alert: it calls the Telstra APIs itself (a fresh network fix, outages where the network sees the truck, the SIM's device, the trucks nearby), decides whether to escalate, keep watching or call it likely benign, and logs every step. |
| **Action** | Each alert comes with what to do now. High alerts are pushed to the dispatcher (any Slack-compatible webhook) with a map link to the network position. If nobody clicks *Acknowledge* within 5 minutes, the alert is escalated to a second channel, such as the security team or the police liaison. |

### The rules

1. **GPS spoofing.** The tracker is online, but the network places the device somewhere else. Every report earns points, scaled to the network's own accuracy (about 1 km in a city, 10 km in the bush), and the points add up per truck. A lasting mismatch gives a medium "location uncertain" warning, then a high alert once it is corroborated. A single noisy reading does neither.
2. **Jamming suspected.** The tracker drops off the network and nothing explains it. High alert, with the last network position on the map.
3. **Known outage or coverage gap.** The tracker drops off inside a Telstra outage, or in a known dead zone. No alert yet, but with a deadline: outage end + 15 min, or the usual time trucks take to cross the gap × 1.5. Past the deadline, it becomes rule 2.
4. **Report integrity.** The phone number used for the network checks belongs to the truck on the server side. Reports from another SIM, replayed reports and malformed reports are rejected. Set `REPORT_SIGNING_SECRET` and every report must also be signed with the truck's own key.

A tracker that goes quiet without any Loss of Connectivity event is caught by a watchdog after 3 minutes. When several trucks lose signal at the same spot, the engine treats it as a dead zone that isn't on the map yet.

Rule 3 is what makes the system usable. A naive tracker platform would page someone for every signal drop. We only escalate the ones the network can't explain.

Where this stops working is written down in [docs/threat-model.md](docs/threat-model.md). For example, a tracker moved to another vehicle can't be caught from the network alone, and in rural areas a lie under about 15 km raises a medium warning at most.

### Telstra APIs used

| API | What we use it for |
|---|---|
| **Loss of Connectivity** | Trigger: the tracker has gone dark. The network calls `POST /events/connectivity` (subscription in `telstra_client.subscribe_connectivity`). |
| **Location Verification** (beta) | Does the network agree with the GPS position the tracker reports? |
| **Location Retrieval** (beta) | Where does the network actually place the device? Shown on the map next to the claimed position. |
| **Network Availability** | Is there a planned or unplanned outage in this postcode? Separates real incidents from coverage problems. |

Optional, alongside them: **Cisco Control Center** (Telstra Control Centre) tells us which device the SIM is in (IMEI) and whether the SIM is active. A changed IMEI means the SIM was moved to another device, which neither the GPS nor the network position can reveal.

## Demo scenarios

The simulator drives four trucks from Brisbane to Sydney along the Pacific Highway. Each one plays a scripted situation.

| Truck | Scenario | Expected result |
|---|---|---|
| TRK-001 | Normal trip | No alert |
| TRK-002 | GPS spoofed from tick 15. The tracker keeps reporting the same spot while the truck keeps moving. | "Location uncertain" at tick 17, then "GPS spoofing" at tick 18 with the gap in km |
| TRK-003 | Signal lost from tick 25 to 34, no outage in the area | "Jamming suspected" |
| TRK-004 | Signal lost from tick 12 to 20 inside a known Telstra outage | No alert, counted as a false alarm avoided |

Sample run:

```
[tick  12] INFO   KNOWN_OUTAGE          TRK-004 lost signal inside a known Telstra outage, so no alert was raised.
[tick  17] MEDIUM LOCATION_UNCERTAIN    TRK-002's GPS does not fully match the network position. Evidence: The network
                                        places the truck 3.3 km from its GPS position, where up to 1.6 km would be normal; ...
[tick  18] HIGH   GPS_SPOOFING          TRK-002 reports a GPS position the Telstra network does not confirm. The network
                                        places it about 5.0 km away (network accuracy ±1.5 km) ...
[tick  25] HIGH   JAMMING_SUSPECTED     TRK-003 dropped off the network and no known outage or coverage gap explains it ...
```

Beyond the demo, the simulator has one truck per attack in the threat model, and a fleet of honest trucks on a noisy network to count false alarms:

```bash
python simulator/simulate.py --set attacks --interval 0 --report
python simulator/simulate.py --set honest --interval 0 --report
```

After each tick the simulator posts its clock to `POST /clock` (mock mode only), so the watchdog runs on simulated time. With `REPORT_SIGNING_SECRET` set on the backend, start the simulator with `--signing-secret` and the same value. Add `--loc-events` to send silences as Loss of Connectivity events instead of `connected: false` reports (with `--loc-token` if `LOC_WEBHOOK_TOKEN` is set).

## Quick start

You need Python 3.11 or newer, and `make` (Linux, macOS, or WSL on Windows).

```bash
make setup     # venv, dependencies, git hooks, and a .env copied from .env.example
make run       # API on http://localhost:8000 (docs at /docs)
```

Then, in two more terminals:

```bash
make dashboard   # http://localhost:8080
make sim         # starts the trucks
```

Watch the trucks move on the map and the alerts come in on the right.

For a live pitch, `make demo` (Windows: `py scripts\demo.py`) does all of that in one terminal: it installs on the first run, frees the ports, starts the API and the dashboard on the mocks whatever `.env` says, opens the browser, and starts the trucks when you press Enter. The presenter's sheet is [docs/live-demo.md](docs/live-demo.md), and the Q&A prep is [docs/qa-prep.md](docs/qa-prep.md).

On Windows without `make`, one command sets up the venv on the first run, opens the API and the dashboard in two windows, and runs the simulator (extra arguments go to the simulator):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

With Docker instead: `make docker-up` starts the API on port 8000 and the dashboard on port 8080. Run the simulator with `make sim`.

`make attacks` runs the 18 attack scenarios (plus one honest truck crossing the coverage gap) and prints what was caught, and when. `make honest` runs 20 honest trucks for 10 simulated hours to count false alarms. Both need the API running.

## Mock mode and the Telstra sandbox

By default the backend runs in **mock mode**. It makes no network calls, and the Telstra answers are built from a `_mock` block the simulator attaches to each position (what the network "really" sees). That keeps the demo working offline and makes every scenario reproducible.

> **Status (26 Nov):** our TDev sandbox keys never left "Provisioning your API key", and every token request returns `401 invalid_client`, including the curl the TDev console generates itself. So the demo and every number in this README run on mocks. The mocks follow the documented contracts: Network Availability as described on its TDev page (OAuth client credentials, `Correlation-Id` header, `past`/`current`/`near_future`/`far_future` lists, WKT affected area), and Location Verification and Retrieval as specified by CAMARA. Switching to the real APIs is a configuration change, below.

To call the real TDev sandbox instead, set these in your `.env`:

```bash
APP_ENV=sandbox
# one Client ID / Client Secret pair per API, from the TDev portal
TELSTRA_LOCATION_VERIFICATION_CLIENT_ID=...
TELSTRA_LOCATION_VERIFICATION_CLIENT_SECRET=...
# ... same for LOCATION_RETRIEVAL, NETWORK_AVAILABILITY, LOSS_OF_CONNECTIVITY
# or tokens generated by hand in the TDev console, one per API (they last an hour):
# TELSTRA_NETWORK_AVAILABILITY_TOKEN=...  (TELSTRA_TOKEN=... covers the others)
```

| `APP_ENV` | Telstra APIs | Used for |
|---|---|---|
| `development` (default) | mocked | daily work, tests, CI |
| `sandbox` | real TDev sandbox | checking the integration |
| `demo` | either | the video and the finale |

All Telstra calls live in `backend/app/telstra_client.py`. The request bodies follow the CAMARA specs the APIs are based on. The exact paths are marked `TODO` and need to be checked against the curl commands the sandbox generates. [docs/sandbox-checklist.md](docs/sandbox-checklist.md) lists everything to check on the first day of sandbox access, and `python scripts/sandbox_check.py --phone +614...` runs most of it in one go. Outside mock mode the API drops any `_mock` block, so a client can't tell it what the network sees.

## Action: notify, then escalate

`backend/app/dispatch.py` is the last step of the pipeline:

- **Playbook.** Each alert carries `actions`, a short list of what to do now. For GPS spoofing: call the driver on another channel, follow the network trail, and call the police after 5 minutes without an answer.
- **Notify.** High alerts are posted to `DISPATCH_WEBHOOK_URL`, and medium ones too with `DISPATCH_NOTIFY_MEDIUM=true`.
- **Escalate.** A high alert nobody acknowledges within `ESCALATE_AFTER_MIN` (default 5) is posted to `ESCALATION_WEBHOOK_URL`. The *Acknowledge* button on the dashboard (`POST /trucks/{id}/ack`) stops it. An incident that resolves itself, for example a truck that reconnects and checks out, is not escalated.
- **Offline.** Without URLs, everything goes to the outbox (`GET /notifications`), so the demo works offline.

In the simulator one tick is one minute, so with `--interval 1` the escalation comes 5 seconds after the alert.

## AI agents

**The investigator** (`backend/app/investigator.py`) is the agentic part. The rules decide fast on fixed thresholds, but many alerts stay ambiguous. For every medium or high alert, the investigator:

1. **gathers evidence with tools**, allow-listed:
   - `get_truck_context`;
   - `locate_now` (Location Retrieval with `maxAge=0`, compared with the GPS);
   - `verify_position`;
   - `check_outages` (around where the network sees the truck);
   - `check_device` (IMEI and SIM status);
   - `nearby_trucks`;
   - `fleet_network_health` (does the network locate the other trucks?);
2. **decides** on a verdict (escalate, watch or likely benign) with a confidence and two sentences a dispatcher can act on;
3. **acts**: it can raise a medium alert to high and message the dispatcher once.

Every step shows on the dashboard and in `GET /incidents/{alert_id}`.

The guardrails are in the code, not in the prompt:
- 8 tool calls at most;
- it never lowers or closes an alert, which only an operator does;
- one dispatcher message at most;
- it never blocks the ingestion of reports.

**Engines.** With `ANTHROPIC_API_KEY` set, Claude Haiku 5.5 (`claude-haiku-5-5`, effort `low`: small, fast tasks) picks the tools in a tool-use loop, through the official `anthropic` SDK. Without a key, an offline playbook runs the same tools in a fixed order and produces the same report, so the demo works anywhere. Set `INVESTIGATOR_ENGINE` to `llm`, `playbook` or `off` to force a choice. The tests drive the Claude loop with a scripted fake client and make no model calls.

**The explainer** (`backend/app/agent.py`) gives each alert a risk score (0 to 100) and a one-sentence explanation followed by the evidence. Out of the box it uses templates; with `ANTHROPIC_API_KEY` set, Claude rewrites the sentence and the template remains the fallback.

## Repo layout

```
cargo-sentinel/
├── backend/
│   ├── app/
│   │   ├── main.py            FastAPI app: /positions, /events/connectivity, /trucks, /trucks/{id}/ack, /alerts, /notifications, /stats, /clock, /reset
│   │   ├── rules.py           the detection engine: integrity, evidence, score, silences
│   │   ├── telstra_client.py  wrappers for the four Telstra APIs (mock + sandbox)
│   │   ├── fleet.py           which SIM and signing key belong to which truck
│   │   ├── coverage.py        known coverage gaps
│   │   ├── agent.py           risk score and plain-English explanation
│   │   ├── investigator.py    AI investigator: tools, guardrails, Claude loop, offline playbook
│   │   ├── dispatch.py        Action: playbook, notifications, escalation
│   │   └── config.py          settings and environments, read from .env
│   ├── Dockerfile
│   └── requirements.txt
├── simulator/
│   ├── simulate.py            demo fleet, attack scenarios, noisy honest fleet
│   └── pacific_highway.json   the road the trucks drive on (OpenStreetMap via OSRM)
├── dashboard/
│   ├── index.html             Leaflet map and alert feed, no build step
│   ├── basemap.json           offline map of eastern Australia (Natural Earth), under the tiles
│   └── vendor/leaflet/        Leaflet 1.9.4 as published, so the demo works offline
├── contracts/
│   ├── position.schema.json   what the simulator sends
│   ├── connectivity-event.schema.json  Loss of Connectivity events
│   └── alert.schema.json      what the dashboard reads
├── scripts/
│   ├── demo.py                `make demo`: the live demo in one command
│   ├── build_basemap.py       rebuilds dashboard/basemap.json
│   ├── build_route.py         rebuilds simulator/pacific_highway.json
│   └── sandbox_check.py       answers the sandbox checklist in one run
├── tests/                     rules, Telstra client, attacks, full demo run, contracts
├── docs/
│   ├── threat-model.md        attacks, measured delays, limits
│   ├── sandbox-checklist.md   what to verify in the Telstra sandbox
│   ├── pitch-slide.md         the "limits" slide for the pitch
│   ├── live-demo.md           presenter's sheet for the live demo
│   ├── qa-prep.md             answers to likely judge questions
│   └── architecture.svg       Signal → Insight → Decision → Action, with the APIs
├── .github/                   CI, security scans, Claude review, templates
├── docker-compose.yml
├── Makefile                   make help lists every command
└── CLAUDE.md                  rules for AI agents working on the repo
```

## Data contracts

The simulator, backend and dashboard only talk through the JSON shapes in `contracts/`: position reports, alerts, and Loss of Connectivity events. Anyone working on one part can mock the others from these files.

Position report (`POST /positions`):

```json
{
  "truck_id": "TRK-002",
  "device_phone": "+61400000002",
  "timestamp": "2026-11-20T03:14:00Z",
  "connected": true,
  "lat": -28.11747,
  "lon": 153.41976,
  "postcode": "4217",
  "suburb": "Surfers Paradise",
  "seq": 14
}
```

Alert (`GET /alerts`):

```json
{
  "id": 2,
  "truck_id": "TRK-002",
  "type": "GPS_SPOOFING",
  "severity": "high",
  "risk_score": 97,
  "explanation": "TRK-002 reports a GPS position the Telstra network does not confirm...",
  "reported_position": { "lat": -28.11747, "lon": 153.41976 },
  "network_position": { "lat": -28.1574, "lon": 153.4276, "radius_m": 1500, "last_location_time": null },
  "apis_used": ["Location Verification", "Location Retrieval"],
  "evidence": [
    { "kind": "NETWORK_MISMATCH", "points": 3, "summary": "the network places the truck 4.5 km from its GPS position, where up to 1.6 km would be normal" },
    { "kind": "FROZEN_GPS", "points": 1, "summary": "the GPS position has not changed for 4 reports while the network position moved" }
  ],
  "actions": [
    "Call the driver on a channel other than the tracker.",
    "Follow the truck on the network trail: its GPS is not trusted.",
    "No answer within 5 minutes: call the police with the network position."
  ],
  "investigation": {
    "status": "done",
    "engine": "playbook",
    "verdict": "escalate",
    "confidence": 0.75,
    "summary": "A fresh network fix is 4.5 km from the GPS: it confirms the alert.",
    "steps": [
      { "tool": "get_truck_context", "outcome": "level ALERT, score 8" },
      { "tool": "locate_now", "outcome": "fresh network fix ±1.5 km, 4.5 km from the GPS" },
      { "tool": "finish", "outcome": "recorded" }
    ]
  },
  "acknowledged_at": null
}
```

## Development

Work happens on branches and goes into `main` through pull requests. Every PR runs lint, tests on two Python versions, a Docker build, a secret scan, a dependency audit, CodeQL, and an AI code review. The details are in [CONTRIBUTING.md](CONTRIBUTING.md). Security reporting is covered in [SECURITY.md](SECURITY.md).

```bash
make check    # the same lint and tests CI runs
make help     # every available command
```

## Roadmap to submission (30 Nov)

- [x] Architecture, data contracts, working end-to-end prototype in mock mode
- [x] Repo tooling: environments, tests, CI, security scans, AI review
- [x] Client wired to the TDev sandbox gateway, with OAuth client credentials per API
- [ ] Confirm the real endpoints and record real responses (blocked: sandbox keys stuck in provisioning, demo runs on the documented contracts)
- [x] Watchdog for trackers that go quiet without any event
- [x] Webhook endpoint for Loss of Connectivity events (tested with simulated events only)
- [x] SIM-to-device check through Cisco Control Center (mock only)
- [x] Polish the dashboard: truck icons, trail lines, alert sound for high severity
- [x] More realistic scenarios: rural coverage gaps, outages, attack scenarios ([threat model](docs/threat-model.md))
- [x] Measure false alarms over a longer simulated run (20 honest trucks × 10 h: 0 high alerts)
- [ ] Calibrate the thresholds on real network fixes ([sandbox checklist](docs/sandbox-checklist.md) V4, V5), once sandbox access works
- [x] AI investigator (Claude Haiku 5.5, offline playbook fallback)
- [x] Final architecture diagram, elevator pitch and submission texts ([docs/submission.md](docs/submission.md))
- [ ] Record the demo video ([docs/demo-script.md](docs/demo-script.md))
- [ ] Submit on Brightidea (target 27 Nov)

## Team

- **Hugo Fantin**, Master of Cybersecurity, Griffith University (Gold Coast). Detection logic, Telstra API integration, pitch.
- **Lucas Lachaud**, network engineering student (France). Simulator, dashboard, architecture.

## License

MIT
