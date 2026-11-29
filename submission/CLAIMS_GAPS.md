# Claims draft: what is backed by records and what is not

Built from 454 station records (times are the station's clock (about 3 h 19 min behind real time)). Rows below come from records the station wrote; nothing is invented. Before submitting, run `python3 scripts/claims.py verify` while the station is online.

## Rows by requirement

- Core 1 Three adapters: 2 row(s)
- Core 2 Safe limits: 5 row(s)
- Core 3 Human approval: 6 row(s)

## Gaps (no record, so no row)

- Core 1: only 2 adapters (usb_serial, ble) have records. A third (wifi) is needed, or say plainly in the scenario that it was not available.
- Core 4: NO rule.fired record. The interlock rule is not registered or has not triggered. This requirement is not demonstrated.
- Optional: Lost connection: no device.lease_expired record yet.
- Optional: Stale data: no telemetry.stale record yet.
- Optional: Emergency stop: no stop_all.finished record yet.
- Optional: Dry run: no actuation.simulated record yet.
