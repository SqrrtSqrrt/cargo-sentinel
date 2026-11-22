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
| V1 | Exact paths and versions of the 4 APIs. Loss of Connectivity is its own product on the portal ("LossOfConnectivity", seen 22 Nov): is it CAMARA Device Reachability, or Telstra-specific? | The curl commands the sandbox generates | Change `VERIFY_PATH`, `RETRIEVE_PATH` and `OUTAGES_PATH` in `telstra_client.py` |
| V2 | Does Location Verification still answer UNKNOWN, or return 422 UNABLE_TO_LOCATE? | Verify a SIM that is switched off | Both are handled already. Note which one in the README |
| V3 | Minimum radius accepted by Location Verification | Try 500, 1000, 2000 and 5000 m | Set `VERIFY_MIN_RADIUS_M` in `rules.py` |
| V4 | Radii actually returned, CIRCLE or POLYGON, behaviour of `lastLocationTime`, is `maxAge=0` accepted? | Retrieve the same SIM 20 times, in a city and in a rural area if possible | Replace the radii in the simulator's `ZONES` and rerun `--report` |
| V5 | How often is the device inside the returned radius (68%? 95%?) | Ask the Telstra mentors, or compare with a phone's GPS | If ~68%: raise `MISMATCH_BANDS` to about (1.0, 2.5, 4.0) |
| V6 | Latency, quotas and price per call | Time 50 calls, read the sandbox terms | Decides whether every report can be checked. Otherwise check every N reports, and more often in WATCH |
| V7 | Network Availability: `GET /network-availability/v1/status` with `suburb`, `state`, `postcode` (portal, 22 Nov); `end_timestamp` is null while ongoing. Still unknown: the rest of the response, whether `postcode` alone is enough, LTE-M and NB-IoT coverage. | Query a postcode with a known outage | Fix `_START_KEYS`, `_END_KEYS` and `outages()` in `telstra_client.py`, and replace `outages.json` |
| V8 | Loss of Connectivity: subscription path, event format and **measured latency**. Can it tell a clean detach from a radio loss? | Subscribe with `--sink-url` (the API must be reachable from the internet, e.g. through a tunnel), then put the SIM in airplane mode, then in a Faraday bag, and time the events | Fix `REACHABILITY_SUBSCRIPTIONS_PATH` and the `EVENT_*` types in `telstra_client.py`, and `ConnectivityEvent` in `main.py`. The latency goes into the jamming row of the threat model |
| V9 | Authentication: the portal gives one Client ID / Client Secret per API (seen 22 Nov). Which token URL and scope? `https://tapi.telstra.com/v2/oauth/token` answers `401 invalid_client` to these keys (22 Nov), so it is another one. Consent rules for fleet SIMs? | Each API's page on the TDev portal; the script's `V9_auth` line says whether a token was obtained per API | Set `TELSTRA_TOKEN_URL` and `TELSTRA_<API>_SCOPE` in `.env` |
| V10 | Are sandbox positions real or simulated? | Retrieve a SIM whose position you know | If simulated: V4 and V5 must come from the mentors, not the sandbox |
| V11 | Are Device Reachability, Device Swap or Region Device Count available too? | API catalogue | Device Swap would cover the "SIM moved to another modem" attack without Control Center |
| V12 | Cisco Control Center: can the team use it? Base URL, API version, credentials, the trucks' ICCIDs, the SIM status values | Ask Telstra, then run the script with `--iccid` | Set `CONTROL_CENTER_*` in `.env`, fill `fleet.ICCIDS`, adjust `CC_DEVICE_PATH` and `ACTIVE_SIM_STATUSES` |
