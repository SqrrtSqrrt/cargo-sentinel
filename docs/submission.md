# Submission: Telstra IoT Fest 2026

The texts for the Brightidea team card (**Development** tab → **Complete
Development**), ready to paste, and where each expected deliverable lives.
Deadline: 30 Nov, end of day Australian time (27 Nov recommended).

## Field: Elevator pitch

> Organised cargo thieves blind a truck's tracker before they take the load:
> they spoof its GPS or jam its signal, and fleet platforms only see what the
> tracker tells them. CargoSentinel checks every report against what the
> Telstra network itself sees: where the SIM really is, whether it dropped
> off, and whether there is an outage there. A scoring engine bounds how far a
> tracker can lie, tells jamming apart from dead zones and outages, and catches
> forged reports or a SIM moved to another device. An AI investigator then
> checks each alert with the network APIs, decides, and alerts the
> dispatcher, escalating if nobody acknowledges. In simulation it catches 15
> of 18 attack scenarios (the other 3 are limits we document), with zero
> false high alerts over 200 truck-hours.

## Field: Which APIs have you used?

> **Telstra IoT APIs (all four featured):**
> - **Location Verification**: a cheap first check that the SIM is within a
>   circle around the GPS position the tracker reports.
> - **Location Retrieval**: where the network places the SIM (centre, radius,
>   time of the fix). The gap between GPS and network is scaled to the
>   network's own radius, so one rule works in cities (~1 km) and in the bush
>   (~10 km). It also gives a fresh fix for the AI investigator, and a network
>   trail to follow the truck once its GPS is no longer trusted.
> - **Network Availability**: current outages by suburb, state and postcode,
>   with technology and affected area. A silence inside a 4G outage that
>   covers the truck gets a deadline instead of a jamming alert.
> - **IoT Loss of Connectivity**: the network's event that the SIM dropped
>   off, received on a webhook. It starts the silence logic, backed by a
>   3-minute watchdog in case the event is late or never comes.
>
> **Also:** Cisco Control Center, optional, for the IMEI and SIM status (a SIM
> moved to another device or deactivated); and Claude Haiku 5.5 (Anthropic)
> for the AI investigator, with an offline playbook as fallback.
>
> **Status:** our sandbox API keys were still stuck in "provisioning" on the
> TDev portal, so the demo runs on mocks. The mocks follow the documented
> contracts: Network Availability as described on its TDev page (OAuth token,
> required headers, past/current/future outage lists), and Location as
> specified by CAMARA. The client is already wired to the TDev sandbox
> gateway with per-API OAuth client credentials.

## Field: Link to the material

A Google Drive folder (or the GitHub repository made public) with:

| Expected deliverable | Where |
|---|---|
| 1. Working prototype or simulation | The repository: backend, simulator, dashboard. `make setup`, `make run`, `make dashboard`, `make sim` |
| 2. Demo video | To record with [demo-script.md](demo-script.md), about 2 min 30 |
| 3. Architecture diagram | [architecture.svg](architecture.svg), [PNG export](architecture.png) (also at the top of the README) |
| 4. How APIs and signals drive the system | README sections *How it works*, *Telstra APIs used* and *AI agents*; [threat-model.md](threat-model.md) for the decision logic |
| 5. Use case, outcomes and impact | Below, and [pitch-slide.md](pitch-slide.md) |

## Field: Finale availability

Hugo, who is based in Australia, for the finale in Melbourne on 3 December.

## Use case, outcomes and impact

**The user:** the dispatcher of a road freight company. Today their platform
raises "signal lost" for every dead zone, so they learn to ignore it, and a
spoofed GPS simply looks normal.

**The outcome:** only alerts the network can't explain reach the dispatcher.
Each one comes with the evidence, what to do now, and the AI investigator's
verdict, and it is escalated if nobody acknowledges it.

**Measured in simulation.** The cellular model is ours, built on assumed
network accuracy, and the Telstra figures still have to be calibrated.

| | Result |
|---|---|
| Attack scenarios caught | 15 of 18 (13 with a high alert, 2 with a medium one): drifting GPS, fake route, GPS jump, GNSS jammer, cellular jammer (also hidden in a dead zone or an outage), tracker cut off without any event, forged or replayed reports, fake reports while the network can't confirm the SIM, SIM moved to another device, SIM deactivated. The 3 missed ones are the limits listed below. `make attacks` reproduces the table in 3 seconds |
| GPS spoofing | High alert in 6 min in a city (truck 4 km away) and in ~24 min in the bush (35 km), where the network is less precise |
| Cellular jamming | On the network event, or after 4 min of silence |
| Forged reports, SIM changes | On the first report, or on reconnection |
| False alarms | `make honest`: 0 high alerts over 200 truck-hours of honest driving on a noisy network; 14 medium alerts (dashboard only); 13 crossings of a dead zone explained without an alert |
| AI investigator | Confirms or escalates alerts, with no escalation on honest trucks |
| Engineering | 184 automated tests, CI with CodeQL and secret scanning |

**What it can't catch, said plainly** (the 3 missed scenarios):
- a tracker moved to another vehicle, which needs a tamper sensor;
- a small lie inside the network's accuracy: a GPS kept 3 km behind, or a
  fake rest stop 4 km down the road, in the bush. In a city the bound is
  about 1 km.
- A slow drift in the bush gets a medium alert from about 10 km, and a high
  alert only much later.

## What should exist next (proposals for Telstra's APIs)

- **A confidence level on Location Retrieval's radius** (68% or 95%), so
  thresholds can be set from data instead of guessed.
- **A jamming indicator per cell.** A jammer gives a strong but unusable
  signal, a dead zone a weak one. The network can tell them apart; trackers
  can't.
- **A reason and a latency figure on Loss of Connectivity**: a clean detach
  or a radio loss, and how fast the event arrives.
- **LTE-M and NB-IoT tags on Network Availability outages**, since most
  trackers use them.
- **Device Swap in the IoT bundle**: it is in the sandbox list, and it would
  replace our Cisco Control Center IMEI check.
