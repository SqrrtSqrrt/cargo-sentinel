# Q&A prep (3 minutes after the pitch)

Short answers to the questions judges are likely to ask. Answer in two or three
sentences, then stop: a short answer leaves time for another question. Every
figure here comes from the simulator; say "in simulation" when you quote one.

## Is it real?

**"Did you use the real Telstra APIs?"**
Not live. Our sandbox keys were still stuck in "provisioning" on the TDev portal
when we submitted. The client is already wired to the sandbox gateway with OAuth
client credentials, and the mocks follow the documented contracts: Network
Availability as on its TDev page, Location as specified by CAMARA. Switching to
the sandbox is a config change: `TELSTRA_MODE=sandbox`.

**"So how do you know it works?"**
On a simulated fleet with a cellular model we built: 18 attack scenarios, 15
caught, and 0 false high alerts over 200 hours of honest driving on a noisy
network. About 190 automated tests run in CI. The network accuracy figures are
our assumptions; calibrating them on real fixes is the first thing we'd do with
working keys, and the checklist for it is in the repo.

## How it works

**"How do you tell a spoofed GPS from normal GPS error?"**
We compare the GPS with where the network places the SIM, and divide the gap by
the network's own radius. So one rule works in a city (radius ~1 km) and in the
bush (~10 km). Points add up over time: one noisy reading never raises an
alert, a lie that persists does.

**"How do you tell jamming from a dead zone?"**
A silence alone proves nothing. If Telstra reports an outage there, or the truck
is in a known coverage gap, it gets a deadline instead of an alert: the usual
crossing time. With no explanation, or past the deadline, it's jamming. Other
trucks help: if a truck had signal in that "gap" recently, there's no excuse.

**"How fast?"**
GPS spoofing: high alert in about 6 minutes in a city, about 24 minutes in the
bush, where the network is less precise. Jamming: on the Loss of Connectivity
event, or after 4 minutes of silence. Forged reports: on the first one.

**"What does the AI actually do?"**
Each medium or high alert is investigated by Claude, or by an offline playbook,
with a fixed list of tools: a fresh network fix, outages, the SIM's device,
nearby trucks. It returns a verdict and logs every step. Guardrails are in code:
it can raise an alert to high, it can never lower or close one.

**"Why an LLM at all?"**
It decides which checks to run and writes the summary a dispatcher reads at 3
a.m. The detection itself is deterministic and works without it; the playbook
does the same checks offline.

## Limits (say them plainly, it builds trust)

**"What can't you catch?"**
Three of our 18 scenarios: a tracker moved to another vehicle, which the
network can't see (a tamper sensor fixes it, it costs a few dollars), and small
lies inside the network's accuracy, like a GPS kept 3 km behind in the bush. In
a city the bound is about 1 km.

**"Couldn't a thief just jam everything?"**
Then the tracker goes silent with no outage or dead zone to explain it, and
that's exactly the jamming alert. Jamming is noisy; our job is to make it
visible within minutes instead of being dismissed as "signal lost".

**"What if the thief swaps the SIM into their own device?"**
The device check (IMEI via Cisco Control Center) catches a SIM moved to another
device. Device Swap in Telstra's IoT bundle would do the same natively, and we
propose it.

## Telstra APIs

**"Which APIs, and why each?"**
Location Verification: a cheap yes/no that the SIM is near the reported GPS.
Location Retrieval: where the network places the SIM, with its radius, when we
need to measure the gap. Network Availability: outages, so a silence in an
outage isn't jamming. IoT Loss of Connectivity: the network tells us the SIM
dropped off, backed by a 3-minute watchdog.

**"Isn't calling location APIs every minute expensive?"**
We don't call Retrieval every minute. Verification comes first, and Retrieval
runs when the evidence needs it, or every 10 reports to keep the radius fresh.
We don't know Telstra's pricing; the call rate is a setting we'd tune with it.

**"What would you ask Telstra to add?"**
A confidence level on the location radius (68% or 95%), so thresholds come from
data. A jamming indicator per cell: the network can see a strong but unusable
signal, trackers can't. A reason and latency on Loss of Connectivity. LTE-M and
NB-IoT tags on outages. Device Swap in the IoT bundle.

## Business and next steps

**"Who pays for this?"**
Freight companies and their insurers. It sits on top of the trackers they already
have, with no new hardware: it only needs the trucks' SIMs to be on Telstra.
For Telstra, it turns network data into a security product sold per vehicle.

**"Why would a fleet platform not build it themselves?"**
They only see what the tracker tells them. The network's view is the part they
can't get without an operator's APIs, and that's the whole point.

**"What about drivers' privacy?"**
We check the truck's tracker SIM, not the driver's phone, and only on trucks
the company owns and already tracks every minute. We add no new tracking: we
check the position the tracker already reports.

**"What's next?"**
Working sandbox keys, then calibrating the thresholds on real fixes. Then a
pilot with one fleet on one corridor, Brisbane to Sydney, measuring false
alarms on real trucks.

## If you don't know

"Good question, we haven't measured that. Here's how we'd find out: …" is a
fine answer. Never invent a figure.
