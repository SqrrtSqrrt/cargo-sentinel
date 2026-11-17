<p align="center">
  <img src="docs/architecture.svg" alt="CargoSentinel architecture" width="680">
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
| **Decision** | Three rules turn those answers into a verdict (below). An AI agent scores the risk and writes a one-line explanation. |
| **Action** | The dashboard shows the alert on the map with both the claimed and the network position. High-risk alerts can be pushed to the dispatcher or police. |

### The three rules

1. **GPS spoofing.** The tracker is online, but Location Verification says the device is not where its GPS claims. We pull the network position with Location Retrieval and raise a high alert. A partial match gives a medium "location uncertain" warning first.
2. **Jamming suspected.** The tracker drops off the network and Network Availability reports no outage in the area. Something local is blocking the signal. High alert, with the last network position on the map.
3. **Known outage.** The tracker drops off inside a Telstra outage. No alert. The event is logged and counted as a false alarm avoided.

Rule 3 is what makes the system usable. A naive tracker platform would page someone for every signal drop. We only escalate the ones the network can't explain.

### Telstra APIs used

| API | What we use it for |
|---|---|
| **Loss of Connectivity** | Trigger: the tracker has gone dark. |
| **Location Verification** (beta) | Does the network agree with the GPS position the tracker reports? |
| **Location Retrieval** (beta) | Where does the network actually place the device? Shown on the map next to the claimed position. |
| **Network Availability** | Is there a planned or unplanned outage in this postcode? Separates real incidents from coverage problems. |

## Demo scenarios

The simulator drives four trucks from Brisbane to Sydney along the Pacific Highway. Each one plays a scripted situation.

| Truck | Scenario | Expected result |
|---|---|---|
| TRK-001 | Normal trip | No alert |
| TRK-002 | GPS spoofed from tick 15. The tracker keeps reporting the same spot while the truck keeps moving. | "Location uncertain", then "GPS spoofing" with the gap in km |
| TRK-003 | Signal lost from tick 25 to 34, no outage in the area | "Jamming suspected" |
| TRK-004 | Signal lost from tick 12 to 20 inside a known Telstra outage | No alert, counted as a false alarm avoided |

Sample run:

```
[tick  12] INFO   KNOWN_OUTAGE         TRK-004 lost signal inside a known Telstra outage, so no alert was raised.
[tick  17] MEDIUM LOCATION_UNCERTAIN   TRK-002's GPS only partly matches the network position.
[tick  19] HIGH   GPS_SPOOFING         TRK-002 reports a GPS position the Telstra network does not confirm. The network places it about 6.0 km away.
[tick  25] HIGH   JAMMING_SUSPECTED    TRK-003 dropped off the network and Telstra reports no outage in the area.
```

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

With Docker instead: `make docker-up` starts the API on port 8000 and the dashboard on port 8080. Run the simulator with `make sim`.

## Mock mode and the Telstra sandbox

By default the backend runs in **mock mode**. It makes no network calls, and the Telstra answers are built from a `_mock` block the simulator attaches to each position (what the network "really" sees). That keeps the demo working offline and makes every scenario reproducible.

To call the real TDev sandbox instead, set these in your `.env`:

```bash
APP_ENV=sandbox
TELSTRA_TOKEN=...   # generate a fresh one in the sandbox before each session
```

| `APP_ENV` | Telstra APIs | Used for |
|---|---|---|
| `development` (default) | mocked | daily work, tests, CI |
| `sandbox` | real TDev sandbox | checking the integration |
| `demo` | either | the video and the finale |

All Telstra calls live in `backend/app/telstra_client.py`. The request bodies follow the CAMARA specs the APIs are based on. The exact paths are marked `TODO` and need to be checked against the curl commands the sandbox generates.

## AI agent

`backend/app/agent.py` gives each alert a risk score (0 to 100) and a one-sentence explanation for the dispatcher. Repeated incidents on the same truck push the score up. Out of the box it uses templates. If `ANTHROPIC_API_KEY` is set, it asks an LLM to write the sentence and falls back to the template on any error.

## Repo layout

```
cargo-sentinel/
├── backend/
│   ├── app/
│   │   ├── main.py            FastAPI app: /positions, /trucks, /alerts, /stats, /reset
│   │   ├── rules.py           the three detection rules
│   │   ├── telstra_client.py  wrappers for the four Telstra APIs (mock + sandbox)
│   │   ├── agent.py           risk score and plain-English explanation
│   │   └── config.py          settings and environments, read from .env
│   ├── Dockerfile
│   └── requirements.txt
├── simulator/
│   └── simulate.py            fake fleet and scripted incidents
├── dashboard/
│   └── index.html             Leaflet map and alert feed, no build step
├── contracts/
│   ├── position.schema.json   what the simulator sends
│   └── alert.schema.json      what the dashboard reads
├── tests/                     rules, full demo run, contract checks
├── docs/
│   └── architecture.svg
├── .github/                   CI, security scans, Claude review, templates
├── docker-compose.yml
├── Makefile                   make help lists every command
└── CLAUDE.md                  rules for AI agents working on the repo
```

## Data contracts

The simulator, backend and dashboard only talk through two JSON shapes, defined in `contracts/`. Anyone working on one part can mock the other two from these files.

Position report (`POST /positions`):

```json
{
  "truck_id": "TRK-002",
  "device_phone": "+61400000002",
  "timestamp": "2026-11-20T03:14:00Z",
  "connected": true,
  "lat": -28.11747,
  "lon": 153.41976,
  "postcode": "4217"
}
```

Alert (`GET /alerts`):

```json
{
  "id": 2,
  "truck_id": "TRK-002",
  "type": "GPS_SPOOFING",
  "severity": "high",
  "risk_score": 95,
  "explanation": "TRK-002 reports a GPS position the Telstra network does not confirm...",
  "reported_position": { "lat": -28.11747, "lon": 153.41976 },
  "network_position": { "lat": -28.1702, "lon": 153.4301, "radius_m": 1500 },
  "apis_used": ["Location Verification", "Location Retrieval"]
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
- [ ] Get sandbox access and confirm the real endpoints for the four APIs
- [ ] Switch `telstra_client.py` to sandbox mode and record real responses
- [ ] Webhook endpoint for real Loss of Connectivity events
- [ ] Polish the dashboard: truck icons, trail lines, alert sound for high severity
- [ ] More realistic scenarios: rural coverage gaps, short dropouts, tower maintenance windows
- [ ] Measure the false alarm reduction over a longer simulated run
- [ ] Demo video, final architecture diagram, elevator pitch
- [ ] Submit on Brightidea (target 27 Nov)

## Team

- **Hugo Fantin**, Master of Cybersecurity, Griffith University (Gold Coast). Detection logic, Telstra API integration, pitch.
- **TODO: teammate name**, network engineering student (France). Simulator, dashboard, architecture.

## License

MIT
