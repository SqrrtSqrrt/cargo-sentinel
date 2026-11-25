# Sandbox checklist

Things the detection logic assumes about the Telstra APIs that nobody has
checked yet. Do them on day one of sandbox access, in order.

`scripts/sandbox_check.py` runs V1-V4, V6-V8 and V12 in one go, prints what it
found, writes `sandbox-report.json` and saves every raw answer, anonymised,
in `tests/fixtures/telstra/recorded/`:

```bash
python scripts/sandbox_check.py --phone +614XXXXXXXX --offline-phone +614YYYYYYYY \
    --postcode 2450 --sink-url https://<public-tunnel>/events/connectivity --iccid 8961...
```

V5, V9, V10 and V11 need the docs or the Telstra mentors.

| # | Question | How to check | If the answer differs |
|---|---|---|---|
| V1 | Paths. **Known (22 Nov):** sandbox gateway `https://prod.okapi.ogw.evolve.okapi.telstra.com/telstradev/v1/sandbox` + the API path (e.g. `/network-availability/v1/status`); production uses `.../mobility/products-api` instead. Still to read: the paths of Location Verification, Location Retrieval and IoT Loss Of Connectivity, from their console pages | Pick each API in the TDev console sandbox and press Send: the Request box shows the full URL | Change `VERIFY_PATH`, `RETRIEVE_PATH` and `REACHABILITY_SUBSCRIPTIONS_PATH` in `telstra_client.py` |
| V2 | Does Location Verification still answer UNKNOWN, or return 422 UNABLE_TO_LOCATE? | Verify a SIM that is switched off | Both are handled already. Note which one in the README |
| V3 | Minimum radius accepted by Location Verification | Try 500, 1000, 2000 and 5000 m | Set `VERIFY_MIN_RADIUS_M` in `rules.py` |
| V4 | Radii actually returned, CIRCLE or POLYGON, behaviour of `lastLocationTime`, is `maxAge=0` accepted? | Retrieve the same SIM 20 times, in a city and in a rural area if possible | Replace the radii in the simulator's `ZONES` and rerun `--report` |
| V5 | How often is the device inside the returned radius (68%? 95%?) | Ask the Telstra mentors, or compare with a phone's GPS | If ~68%: raise `MISMATCH_BANDS` to about (1.0, 2.5, 4.0) |
| V6 | Latency, quotas and price per call | Time 50 calls, read the sandbox terms | Decides whether every report can be checked. Otherwise check every N reports, and more often in WATCH |
| V7 | Network Availability. **Documented (TDev, 22 Nov):** `GET /network-availability/v1/status` with `suburb`, `state` and `postcode`, all required; the answer splits `past`, `current`, `near_future` and `far_future`; times like `2026-05-13 00:03:00 Australia/Melbourne`; `technology` (4G or 5G) and an optional WKT `affected_area`. All handled. **Still to see:** a real answer, and whether LTE-M and NB-IoT outages are tagged 4G | `python scripts/sandbox_check.py ... --postcode 3000 --suburb Melbourne` | Adjust `outages()` in `telstra_client.py` and `TRACKER_TECHNOLOGIES` in `rules.py` |
| V8 | Loss of Connectivity: subscription path, event format and **measured latency**. Can it tell a clean detach from a radio loss? | Subscribe with `--sink-url` (the API must be reachable from the internet, e.g. through a tunnel), then put the SIM in airplane mode, then in a Faraday bag, and time the events | Fix `REACHABILITY_SUBSCRIPTIONS_PATH` and the `EVENT_*` types in `telstra_client.py`, and `ConnectivityEvent` in `main.py`. The latency goes into the jamming row of the threat model |
| V9 | Authentication. **Documented (TDev, 22 Nov):** OIDC token at `https://prod.okapi.ogw.evolve.okapi.telstra.com/og-network-auth-prod/api/realms/network-auth/protocol/openid-connect/token`, client credentials grant, scope `iot-naap-network-availability:read` for Network Availability. **Blocking (22 Nov): the keys are still being provisioned** (the console itself says so, and its own token gets 401 on the sandbox URL). that endpoint answers `401 invalid_client` to all four key pairs (credentials in the form or as HTTP Basic, with or without scope), and so does `tapi.telstra.com`. The keys are marked *Sandbox*: the sandbox may have its own identity endpoint, or the keys may not be provisioned yet. **25 Nov:** with a new key, the console's Generate Token gives a token (one per API key, valid an hour) and Network Availability answers 200 in the console. Put it in `TELSTRA_NETWORK_AVAILABILITY_TOKEN`; the other APIs need their own | Ask on the portal or at telstradev@team.telstra.com which token URL sandbox keys use; then set `TELSTRA_TOKEN_URL` and the other APIs' `TELSTRA_<API>_SCOPE` | Rerun the script: its `V9_auth` line says whether each API got a token |
| V10 | Are sandbox positions real or simulated? | Retrieve a SIM whose position you know | If simulated: V4 and V5 must come from the mentors, not the sandbox |
| V11 | Are Device Reachability, Device Swap or Region Device Count available too? | API catalogue | Device Swap would cover the "SIM moved to another modem" attack without Control Center |
| V12 | Cisco Control Center: can the team use it? Base URL, API version, credentials, the trucks' ICCIDs, the SIM status values | Ask Telstra, then run the script with `--iccid` | Set `CONTROL_CENTER_*` in `.env`, fill `fleet.ICCIDS`, adjust `CC_DEVICE_PATH` and `ACTIVE_SIM_STATUSES` |

## Sandbox scenarios (TDev console, 22 Nov)

The sandbox does not return real data. Each answer is a canned scenario,
picked by the location you ask about. Network Availability:

| Scenario | Example inputs (suburb, postcode) |
|---|---|
| Past issue | Chatswood NSW 2067, Box Hill VIC 3128, Surfers Paradise QLD 4217, Mount Gambier SA 5290, Scarborough WA 6019, Devonport TAS 7310, Gungahlin ACT 2912, Alice Springs NT 0870 |
| Planned issue | Penrith NSW 2750, Geelong West VIC 3218, Toowoomba City QLD 4350, Prospect SA 5082, Joondalup WA 6027, Launceston TAS 7250, Tuggeranong ACT 2900, Palmerston NT 0830 |
| Current issue | to copy from the console |
| No records | to copy from the console |

The console also lists SIM Swap and Device Swap. Device Swap could replace
the Control Center IMEI check (V11).
