# Threat model and detection limits

What CargoSentinel catches, how fast, and what it can't catch. The delays
below are measured with the simulator (`python simulator/simulate.py --set
attacks --report`), on a network model whose accuracy figures are
**assumptions** until the sandbox checks in [sandbox-checklist.md](sandbox-checklist.md)
are done.

## What the network check proves

Comparing the GPS with the network does not prove the GPS is right. It
**bounds how far it can lie**: roughly 1 to 2 times the network's radius *r*
(about 1 km in a city and 10 km in the bush, assumed). The bound holds under
three conditions:

- **A.** The SIM the network locates is physically in the truck.
- **B.** The reports really come from that SIM.
- **C.** The network can locate the SIM, with a recent fix.

Every attack either stays inside the bound (slow drift, a fake route that
stays close) or breaks A (tracker moved to another vehicle), B (forged
messages) or C (jamming, power cut, shielding). Once C is broken, the
question becomes telling a suspicious silence from a normal one.

## Known facts and assumptions

Known, from the CAMARA Device Location specs:

- Location Verification takes a circle. TRUE means the network area is fully
  inside it, FALSE means no overlap, PARTIAL is anything in between.
  Operators may impose a minimum radius.
- In the current spec, a device the network can't locate gives a 422 error,
  not UNKNOWN.
- Location Retrieval returns a circle or a polygon, with `lastLocationTime`.
- `maxAge` asks for a fix no older than N seconds.

Assumed, and to measure in the sandbox:

| # | Assumption |
|---|---|
| H1 | *r* is ~1 km in cities, ~3 km near towns, ~10 km in rural areas |
| H2 | The radius covers the device ~95% of the time (no spec says) |
| H3 | Fixes are fresh (< 60 s) when the tracker reports every minute |
| H4 | One report per minute |
| H5 | Trucks drive at 40 km/h in cities and 90 km/h in rural areas, never above 100 km/h |
| H6 | The sandbox may return simulated positions |

## How the engine decides

All in `backend/app/rules.py`, every threshold at the top of the file.

**0. Integrity.** The phone number used for the Telstra checks comes from the
server (`fleet.py`), not from the report. A report is rejected with a
REPORT_INTEGRITY alert (high) when:

- it comes from another SIM;
- it is older than the previous one, or reuses a sequence number;
- `REPORT_SIGNING_SECRET` is set and the report is not signed with the
  truck's own key. That key is an HMAC-SHA256 derived per truck, so a key
  pulled out of one tracker only forges that truck.

The `_mock` block is stripped outside mock mode. Malformed reports get a
422, and the dashboard escapes everything it displays.

**1. Evidence.** Each report earns points.

- **Network.** *q* = distance between GPS and network / (r + 50 m + 28 m/s × age of the fix).
  The GPS position used is the one reported closest to the time of the fix.

  | *q* | Points |
  |---|---|
  | ≤ 1 | −2 |
  | ≤ 1.5 | +1 |
  | ≤ 3 | +3 |
  | > 3 | +6, decisive |

  The positive points of a given network fix count once, because its error is
  the same on every report that sees it.
- **Track.** A GPS speed over 130 km/h over more than 1 km gives +3. A jump of
  more than 10 km at over 250 km/h gives +6, decisive.
- **Frozen GPS.** Identical coordinates for 3 reports while the network fix
  moved give +1.
- **No GPS fix** gives +1.
- **No usable network answer** (can't locate, error, fix older than 5 min) gives
  0 points. After 3 reports in a row, it raises LOCATION_UNVERIFIABLE (medium).
- **Location Verification** is a cheap shortcut, never a second vote. Its TRUE
  is trusted only if the circle we asked about is at most twice the network
  radius. Otherwise TRUE proves less than we need (the minimum radius would
  hide a 1.5 km lie in a city where *r* = 300 m).

**2. Score per truck.** The score adds up between 0 and 20.

| Score | Level | Alert |
|---|---|---|
| ≥ 3 | WATCH | LOCATION_UNCERTAIN (medium, dashboard) |
| ≥ 6 | ALERT | GPS_SPOOFING (high) |

ALERT also needs corroboration: a decisive reading, two different network
fixes, or two independent kinds of evidence. ALERT stays until an operator
calls `POST /trucks/{id}/ack`. WATCH ends after 5 consistent reports in a
row with the score back at 0.

**3. Silences.** A silence starts in one of two ways:

- a Loss of Connectivity event: the network calls `POST /events/connectivity`
  (assumed CAMARA Device Reachability format, V8), or the simulator sends
  `connected: false` reports;
- the **watchdog**: no report and no event for 3 min.

The Loss of Connectivity event can come late (3GPP timers default to about
an hour) or never. The watchdog runs on the wall clock with real devices. In
mock mode the simulator drives it through `POST /clock`.

The engine then looks for an excuse:

| Case | Alert | Deadline before JAMMING_SUSPECTED (high) |
|---|---|---|
| A Telstra outage covers the last network-confirmed position and started before the silence | KNOWN_OUTAGE (info) | Outage end + 15 min |
| The last confirmed position is in a known coverage gap | COVERAGE_GAP (info) | Usual crossing time (p95) × 1.5 |
| ... but another truck had signal inside that gap in the last 30 min | JAMMING_SUSPECTED | Immediate |
| No known gap, but 2 or more other trucks went silent within 10 km and 10 min | COVERAGE_GAP (info): probably a dead zone not on the map yet | 20 min |
| No excuse | JAMMING_SUSPECTED (high) | Immediate |

Once a silence is judged as jamming it stays so until the truck reports again,
so a later outage report can't downgrade it. When the truck reports again, it
must be reachable at 110 km/h from where it went silent, or it earns +3
(track evidence).

Fleet consensus has a price. The first two trucks to cross an unmapped dead
zone still raise a jamming alert. And a convoy jammed at the same place would
be excused for 20 min, if its trucks looked healthy until then. Trucks that
were already in alert, had a device problem or had a report rejected in the
last 30 min don't count as dead-zone evidence.

### Why these thresholds

- **Dividing by *r*** keeps the false-alarm rate about the same in cities and
  the bush. The price is that rural detection distances are about 10 times
  longer. It is better to say so than to use one fixed radius.
- **The bands 1.5 and 3** assume a 95% radius (H2). With a 68% radius,
  honest trucks would exceed them far more often (about 60 times more under a
  Gaussian model), so they would move to about 2.5 and 4. Calibrate on real
  fixes: WATCH at the q honest trucks exceed once in a thousand readings,
  decisive at the highest honest q × 1.2.
- **Why the score persists.** At one report a minute, a truck takes 1,440
  tests a day. A single-reading rule that is right 99.9% of the time still
  pages someone 1.4 times per truck per day. Persistence plus corroboration
  keeps high alerts for lies that last.
- **The trade-off.** A missed alert costs a load. A false alert costs a
  phone call, but past a few a day dispatchers stop reading. So high alerts
  are tuned for precision. Ambiguity goes to the medium level, which costs
  little to act on (fresher network fixes, call the driver).

## Measured detection

Simulator, "cells" network model (seed 7; seeds 11, 23 and 42 give the same
results within a minute). Delays are counted from the start of the attack.
The distance is between the claimed position and the real one when the
alert fires.

| Attack | City | Rural |
|---|---|---|
| GPS frozen or keeps driving the route while the truck stops | Medium 4 min (2.7 km), high 6 min (4.0 km) | Medium 13 min (19.5 km), high 23–24 min (34.5–36 km) |
| Demo TRK-002 (exact network, ±1.5 km) | Medium 2 min (3.0 km), high 3 min (4.5 km) | — |
| Slow drift, final offset reached gradually | < 1 km: never. 1 km: medium. ≥ 1.25 km: high (~1.3 km) | < 3 km: never. 5–15 km: medium only. 20 km: high (~19 km) |
| GPS jumps 50 km | High on the first report | Same |
| GNSS jammer (no fix, still online) | Medium after 3 min, then followed on the network ±*r* | Same |
| Cellular jamming, no excuse | High on the Loss of Connectivity event | Same |
| Tracker cut off: no report and no event at all | High after 4 min (watchdog) | Same |
| Jamming inside the known coverage gap | — | Info, then high after 19 min |
| Jamming during a 30-min Telstra outage | High 46 min after the silence (outage end + 15) | Same |
| Tracker switched off, fake reports sent | Medium after 8 min (network fix goes stale) | Same |
| Fake reports, network can't find the SIM | Medium after 2 min | Same |
| Fake reports from another SIM, or unsigned | High, first report. Jamming after 3 min, since the real tracker is silent | Same |
| Old reports replayed | High, first report, then jamming after 3 min | Same |
| SIM moved to the thieves' own device during a 3-min blackout | High when the tracker reconnects (IMEI changed in Control Center) | Same |
| Insider deactivates the tracker's SIM | High when the silence starts (SIM status in Control Center) | Same |
| Tracker moved to another vehicle | **Never** | **Never** |

**False alarms.** 20 honest trucks ran for 10 hours each, crossing the gap
and with 0.5% of fixes landing up to 2 *r* off:

- 0 high alerts;
- 13 medium alerts, about 1.6 per truck per day;
- 13 coverage-gap infos, none escalated.

## Final table

| Attack | Detected? (before → now) | Delay (city / rural) | Residual risk |
|---|---|---|---|
| Frozen GPS | Yes → yes | 6 / ~24 min | Late in rural areas, depends on the real *r* (V4, V5) |
| GNSS jammer | No → medium, with network tracking | 3 min | Tracking is only ±*r* |
| Slow drift | Partly → partly | When the offset passes ~1.25 *r* (city) or ~2 *r* (rural) | Permanent offset up to ~1 km (city) or ~15 km (rural) without a high alert |
| Plausible fake route | Partly → yes beyond the bound | 6 / ~24 min | Unloading within a few km of the road in rural areas |
| Impossible speed or jump | No → yes | 1 report | Low |
| Cellular jamming | Only if the tracker said so itself → on the network event, or watchdog | Event latency unknown (V8). Watchdog: 4 min | Truck invisible after the alert. Can't be told from a dead zone until the deadline |
| Jamming in a coverage gap | A false alarm at every drop → yes, delayed | ~19 min, immediate if another truck had signal there | Head start of ~25 km. The gap list is hand-made, unmapped zones are learned from 3 trucks |
| Attack during a known outage | Never → yes, late | Outage end + 15 min | **High**: maintenance windows are public |
| Shielding or fake base station | Like jamming | Like jamming | Like jamming |
| Power cut | No → like jamming (watchdog) | 4 min | Can't be told apart from jamming without a `power` signal (field reserved) |
| Tracker on another vehicle | No → no | — | **Total** without a tamper sensor or a second tracker |
| SIM moved to another modem | No → yes, with Cisco Control Center | On reconnection or silence, otherwise within 30 min | Needs Control Center access and each truck's ICCID (V12). A soldered eSIM prevents it |
| SIM deactivated by an insider | No → yes, with Control Center | When the silence starts | Same as above |
| Trailer theft | No → no | — | Total without a trailer tag |
| Forged reports | No (full bypass) → yes | First report | Signing is off unless `REPORT_SIGNING_SECRET` is set. A key extracted from one tracker forges that truck only, and the network bound still applies |
| Replay | No → yes | First report | Low |
| SMS reconfiguration of the tracker | No → partly (silence, odd rate) | 3 min | Medium |
| Radio relay | No → no | — | Accepted: very sophisticated |
| Alert fatigue | Vulnerable → reduced (score, levels, playbook, escalation if nobody acknowledges) | Escalation after 5 min | Human factor |
| Driver complicity | No → no | — | Out of scope without a door sensor |
| Telstra API down | 500 error, report lost → degraded mode | Immediate | No checks while it lasts. `telstra_errors` is counted in /stats |
| `/reset` and `/ack` open to anyone | Vulnerable → vulnerable | — | Needs authentication (after the hackathon) |

## Still to do

Done since P0: report signing, the watchdog, the reachability check on
reconnection, fleet consensus on coverage gaps, evidence plus the network
trail on the dashboard, the Loss of Connectivity webhook and subscription,
the IMEI and SIM status checks through Cisco Control Center, and
`scripts/sandbox_check.py`.

Not done:

- **Calibration** of every threshold on real network fixes
  ([sandbox checklist](sandbox-checklist.md) V4 and V5).
- **Real events**: the webhook and Control Center have only been tested with
  hand-written CAMARA and Cisco payloads (V8, V12).
- **Authentication** on `/reset`, `/trucks/{id}/ack` and `/clock`.
- **Roadmap:**
  - device-side signals: GNSS spoofing flags, RF signature to tell a jammer
    from a dead zone, last-gasp message, tamper sensor;
  - a second channel (satellite or a hidden tracker);
  - CAMARA Device Swap, if Telstra offers it (it would replace the Control Center IMEI check);
  - per-cell calibration of *r*;
  - a statistical test for drift across cells, which would close the rural
    slow-drift gap.
