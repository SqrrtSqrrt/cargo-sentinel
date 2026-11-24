# Pitch slide: "What we catch, and what we don't"

The content for one slide, with speaker notes. Every number comes from
`python simulator/simulate.py --set attacks --report` and
[threat-model.md](threat-model.md). They rest on assumed network accuracy, so
say "in simulation".

## On the slide

**Title:** The tracker can lie. The network bounds the lie.

| Attack | Caught? | In simulation |
|---|---|---|
| Spoofed GPS (frozen or fake route) | ✅ | 6 min in a city, ~24 min in the bush |
| Cellular jammer | ✅ | On the network event, or 4 min with no event |
| Jammer hidden in a dead zone or an outage | ✅, late | When the zone's normal crossing time runs out |
| Forged or replayed reports | ✅ | First report |
| GNSS jammer | ⚠️ medium alert | 3 min, then followed on the network |
| Small lie (< 1 km in a city, < 15 km in the bush) | ⚠️ / ❌ | Inside the network's accuracy |
| Tracker moved to another vehicle | ❌ | Needs a tamper sensor or a second tracker |

**Agentic triage:** an AI investigator checks every medium or high alert with the Telstra APIs (fresh fix, outages, SIM device, nearby trucks), decides, and logs each step. It can escalate, never silence.

**Bottom line:** 0 high alerts across 200 hours of honest driving on a
noisy network. Every alert says what to do, and one nobody acknowledges
within 5 minutes is escalated.

## Speaker notes (about 40 s)

- "We don't claim to make the tracker trustworthy. We use the Telstra network
  to put a bound on how far it can lie: about one network radius, so roughly
  a kilometre in a city and ten in the bush."
- "Every attack either stays inside that bound, or breaks something the
  network can see: the SIM goes silent, the reports stop matching the SIM, or
  the SIM can't be located. Each of those is a rule."
- "Silences are the hard part. A jammer looks exactly like a dead zone, so a
  known outage or a known gap buys a truck time, with a deadline. That is
  how we stay quiet on honest trucks and still catch the jammer."
- "Where it stops: a tracker moved to another vehicle can't be seen from the
  network at all. That needs a tamper sensor, which costs under 10 dollars and
  is already in most trackers. We say so instead of overclaiming."
- If asked about accuracy: "These are simulation numbers with assumed network
  accuracy. Calibrating on the sandbox is on our checklist."
