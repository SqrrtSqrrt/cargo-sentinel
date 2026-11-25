# Pitch and demo video script

Two texts: a one-minute elevator pitch, and the voice-over for the demo video
(about three minutes). The numbers come from the simulator and
[threat-model.md](threat-model.md). They rest on an assumed network accuracy,
so they are always introduced as simulation results.

The video has one slot for the real Telstra sandbox (scene 6). Record it once
the APIs answer with our keys.

## Elevator pitch (about 60 s)

> Most cargo theft in Australia doesn't start with a crowbar. It starts with
> a cheap jammer, or a box that feeds the tracker a fake GPS position.
> The truck looks parked at the depot while it's driven off somewhere else.
>
> Fleet platforms can't see this, because they only know what the tracker
> tells them. And when a tracker goes quiet, nobody can tell a jammer from a
> dead zone, so dispatchers get so many "signal lost" alerts that they stop
> reading them.
>
> CargoSentinel asks the Telstra network instead. The tracker can lie about
> its GPS, but it can't lie about which towers it's talking to. On every
> report we compare the GPS with where the network places the SIM. When a
> tracker goes silent, we check for an outage or a known black spot before we
> wake anyone up.
>
> An AI investigator then looks into every serious alert using the same
> Telstra APIs, and the dispatcher gets a clear message with the truck's real
> position. If nobody acknowledges it within five minutes, it goes to the
> security team.
>
> In simulation, a spoofed truck is caught in six minutes in a city, and 200
> hours of honest driving produced zero high alerts.

## Demo video (about 3 min)

Setup before recording: `make run`, the dashboard open on `http://localhost:8080`,
sound on, `DISPATCH_WEBHOOK_URL` pointing at a Slack test channel for scene 7,
then `make sim` started at the beginning of scene 3.

### 1. The problem (0:00–0:25)

*On screen: title card, then a photo or drawing of a truck at night.*

> Organised cargo thieves in Australia rarely touch the lock. They blind the tracker first. Either they jam it,
> so it goes quiet, or they spoof its GPS, so it keeps saying everything's
> fine while the truck is somewhere else.

### 2. The idea (0:25–0:50)

*On screen: the architecture diagram (`docs/architecture.png`), zooming from
the Signal column to the Telstra APIs at the bottom.*

> Our idea is simple. The tracker can lie about its GPS. It can't lie about
> the towers it connects to. So for every position report, CargoSentinel asks
> the Telstra network where it sees that SIM, and whether there's an outage
> in the area. If the two stories don't match, or if a tracker goes dark
> where the network is working fine, we raise an alert.

### 3. Four trucks, Brisbane to Sydney (0:50–1:10)

*On screen: the dashboard, four green trucks on the Pacific Highway.*

> Here are four trucks heading down the Pacific Highway. Each one is going to
> play a different situation. TRK-001 is an honest trip and should never
> raise anything.

### 4. The false alarm we don't raise (1:10–1:30)

*On screen: TRK-004 loses signal. Its status turns blue, the "false alarms
avoided" counter goes to 1.*

> TRK-004 has just lost signal. On most platforms, that's a page to the
> dispatcher. Here, Network Availability tells us Telstra has an outage right
> there, so we stay quiet and give the truck until fifteen minutes after
> the outage ends. That
> counter on the right is the alerts nobody had to read.

### 5. Spoofing, then jamming (1:30–2:20)

*On screen: TRK-002 turns amber, then red. Click TRK-002 in the fleet list:
the map flies to it, showing the GPS marker, the dashed network circle a few
km away and the dashed network trail. Then TRK-003 drops off, the high-alert
sound plays.*

> TRK-002 is being spoofed. Its GPS says it's stuck in one place, but the network
> places it four and a half kilometres further down the road. One bad reading
> isn't enough for us. The evidence has to build up, first to a warning, then
> to a high alert. The dashed line is where the network actually saw the
> truck go.
>
> Now TRK-003 drops off the network. No outage, no known black spot, nothing
> to explain it. That's what a jammer looks like, so it's a high alert
> straight away, with the last place the network saw it.

### 6. The AI investigator, and the real network (2:20–2:45)

*On screen: open the "Steps" of the AI investigation on TRK-002's alert.
Then cut to a terminal running `scripts/sandbox_check.py` against the Telstra
sandbox (record once the keys work).*

> Every serious alert goes to an AI investigator. It asks the network for a
> fresh fix, checks for outages and looks at nearby trucks, and every step is
> logged right here. It can make an alert more urgent, never quieter. Only a
> person closes an alert. And these are the real Telstra APIs answering, from
> the TDev sandbox.

### 7. Action, and the close (2:45–3:05)

*On screen: the Slack message with the map link, then nobody clicks
Acknowledge and the escalation arrives. Back to the dashboard, click
Acknowledge.*

> The dispatcher gets the alert with a map link and a short to-do list. If
> nobody acknowledges it within five minutes, it goes up to the security
> team.
>
> CargoSentinel doesn't try to make trackers trustworthy. It uses the Telstra
> network to put a limit on how far they can lie. In simulation, 200 hours
> of honest driving gave zero high alerts.

## Questions the judges may ask

- **"How accurate is the network position?"** About a kilometre in a city and
  up to ten in the bush. A lie smaller than that stays invisible, and we say
  so. The thresholds will be calibrated on real sandbox fixes.
- **"What can't you catch?"** A tracker moved to another vehicle. The
  network sees the SIM, not the truck. A tamper sensor fixes it for a few
  dollars, and most trackers already have one.
- **"What does the AI add over the rules?"** The rules decide in one report,
  on fixed thresholds. The investigator goes and gets more evidence for the
  ambiguous cases, and writes down why. It runs offline as a playbook when
  there's no API key, so the demo never depends on it.
- **"Does it cost a call per report?"** Location Verification goes first.
  Retrieval is only called when Verification can't settle
  it, or every few reports to refresh the fix.
