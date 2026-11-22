# Telstra API fixtures

These responses are **written by hand in the CAMARA Device Location format**
(location-verification.yaml and location-retrieval.yaml on the camaraproject
GitHub). They are not recordings from the Telstra sandbox yet.

When the sandbox is available (docs/sandbox-checklist.md), replace each file
with a real response, with the phone number and coordinates changed, and keep
the file names so `tests/test_telstra_client.py` keeps working.
`outages.json` follows the sample on the Network Availability page of the
TDev portal (22 Nov), not a recorded answer. `event_disconnected.json` and `subscription_created.json`
follow CAMARA Device Reachability Status (V8), and `control_center_device.json`
follows Cisco Control Center's Get Device Details (V12).

`scripts/sandbox_check.py` saves real, anonymised answers in `recorded/`.
