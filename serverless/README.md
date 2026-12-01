# Safe Cell — serverless worker (mock MDP + MCP + audit)

A self-contained, CI-ready, Docker-ready working example of the full MDP safety flow, so the project can be demonstrated without the real MDP station.

## What it provides

- **Mock MDP station** (`mdp_server.py`): devices, rulebooks, telemetry, leases, approvals, rules, passkey, allowlist, hash-chained audit.
- **MCP server** (`mcp_server.py`): streamable-HTTP JSON-RPC shim exposing the same tools.
- **Serverless worker** (`worker.py`): one ASGI app combining everything, runnable with uvicorn or in Docker.
- **Passkey** (`passkey.py`): WebAuthn enrollment/authentication via the `webauthn` library.
- **Audit** (`audit.py`): append-only hash-chained JSONL log + `verify()` + claims CSV export.
- **Rulebook** (`rulebook.py`): CSV validation + mock desk signing.
- **Allowlist** (`allowlist.py`): `adapter=address` entries.
- **Telemetry** (`telemetry.py`): store with freshness (stale after 3 s).
- **Demo** (`demo.py`): end-to-end scenario proving core requirements 1–4 + lease + claims.

## Run locally

```bash
cd serverless
python -m pip install -r requirements.txt
python -m pytest tests -v
python demo.py
uvicorn worker:app --host 0.0.0.0 --port 8000
# open http://127.0.0.1:8000
```

MCP endpoint: `POST http://127.0.0.1:8000/mcp` with `Authorization: Bearer demo-token`.

## Run with Docker

```bash
cd serverless
docker compose up -d --build
# mdp :8090, mcp :8091, worker :8092
```

## CI

`.github/workflows/ci.yml` runs ruff, pytest, demo, and a Docker build + smoke test on every push/PR.

## Notes

- Token: `demo-token` (scopes `read read:telemetry connect actuate`; no `write:rules`), ~12 h expiry.
- This is a hackathon prototype, not a certified safety controller.
- The real MDP station is organizer-provided and cannot be modified; this mock mirrors its documented protocol.
