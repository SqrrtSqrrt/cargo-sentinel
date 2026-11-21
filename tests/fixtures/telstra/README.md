# Telstra API fixtures

These responses are **written by hand in the CAMARA Device Location format**
(location-verification.yaml and location-retrieval.yaml on the camaraproject
GitHub). They are not recordings from the Telstra sandbox yet.

When the sandbox is available (docs/sandbox-checklist.md), replace each file
with a real response, with the phone number and coordinates changed, and keep
the file names so `tests/test_telstra_client.py` keeps working.
`outages.json` is a pure guess: the Network Availability format is not
public (checklist V7).
