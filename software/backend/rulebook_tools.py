"""Local (non-MCP) rulebook tools for the AI backends.

The AI may generate, validate and DRAFT rulebooks. It can never send one:
submit_draft() is called only from human-triggered paths (the API-key
protected /api/rulebook/submit endpoint or the terminal /submit command).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "hardware" / "tools"))
import gen_rulebook  # noqa: E402  (hardware/tools/gen_rulebook.py)

_mdp = urlparse(os.getenv("MDP_URL", "https://mdp-station-1.tail1f333f.ts.net:8443/mcp"))
STATION_WEB = os.getenv("STATION_WEB", f"{_mdp.scheme}://{_mdp.hostname}")

ALLOW_RE = re.compile(r"^(usb_serial|ble|wifi)=\S+$")
DRAFTS: dict[str, dict] = {}  # in-memory; lost on restart

LOCAL_TOOL_NAMES = {"rulebook_generate", "rulebook_validate", "rulebook_draft"}


def _spec(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


TOOL_SPECS = [
    _spec(
        "rulebook_generate",
        "Generate the three Safe Cell device rulebook CSVs (uno, ble, wifi) from the repo "
        "generator and validate them. Returns CSV text and validation errors per device.",
        {"prefix": {"type": "string", "description": "device id prefix, default 'cell'"}},
        [],
    ),
    _spec(
        "rulebook_validate",
        "Validate a rulebook CSV (header row plus device rows). Returns errors, if any.",
        {"csv_text": {"type": "string"}},
        ["csv_text"],
    ),
    _spec(
        "rulebook_draft",
        "Save a validated rulebook as a DRAFT for a human to review and submit. This does "
        "NOT send anything to the MDP desk; you cannot submit. Tell the user the draft id.",
        {
            "team": {"type": "string"},
            "csv_text": {"type": "string"},
            "allow": {
                "type": "array",
                "items": {"type": "string"},
                "description": "allow-list lines like usb_serial=/dev/ttyACM0 or ble=AA:BB:CC:DD:EE:FF",
            },
            "note": {"type": "string"},
        },
        ["team", "csv_text", "allow"],
    ),
]


def _validate(csv_text: str) -> list[str]:
    errors: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "candidate.csv"
        p.write_text(csv_text, encoding="utf-8")
        errors += gen_rulebook.validate_csv(p)

    # Extra policy checks the generic validator does not enforce.
    try:
        rows = list(csv.DictReader(io.StringIO(csv_text)))
    except csv.Error as exc:
        return errors + [f"unreadable CSV: {exc}"]
    for row in rows:
        dev = row.get("device_id", "?")
        for col in ("sequence", "issuer", "signature"):
            if (row.get(col) or "").strip():
                errors.append(f"{dev}: column '{col}' must be empty (the desk signs it)")
        try:
            for cap in json.loads(row.get("capabilities") or "[]"):
                if cap.get("kind") == "action" and cap.get("risk") in ("high", "critical"):
                    errors.append(f"{dev}: action '{cap.get('name')}' has risk '{cap['risk']}' (refused on Tier 3)")
        except (json.JSONDecodeError, AttributeError):
            pass  # already reported by validate_csv
    return errors


def run_local(name: str, args: dict) -> dict:
    """Execute a local tool. Returns a result dict with an 'ok' flag."""
    if name == "rulebook_generate":
        prefix = str(args.get("prefix") or "cell")
        if not re.fullmatch(r"[A-Za-z0-9_]+", prefix):
            return {"ok": False, "error": "prefix must be letters, digits, underscore"}
        with tempfile.TemporaryDirectory() as tmp:
            out = {}
            for p in gen_rulebook.write_rulebooks(Path(tmp), prefix):
                text = p.read_text(encoding="utf-8")
                out[p.name] = {"errors": _validate(text), "csv": text}
        return {"ok": True, "rulebooks": out}

    if name == "rulebook_validate":
        errors = _validate(str(args.get("csv_text", "")))
        return {"ok": not errors, "valid": not errors, "errors": errors}

    if name == "rulebook_draft":
        csv_text = str(args.get("csv_text", ""))
        allow = [str(a).strip() for a in (args.get("allow") or [])]
        team = str(args.get("team", "")).strip()
        errors = _validate(csv_text)
        errors += [f"bad allow-list line: {a!r}" for a in allow if not ALLOW_RE.fullmatch(a)]
        if not team:
            errors.append("team is required")
        if errors:
            return {"ok": False, "drafted": False, "errors": errors}
        draft_id = uuid.uuid4().hex[:8]
        DRAFTS[draft_id] = {
            "id": draft_id, "team": team, "csv": csv_text, "allow": allow,
            "note": str(args.get("note", "")), "created": time.time(), "submitted": False,
        }
        return {"ok": True, "drafted": True, "draft_id": draft_id,
                "next": "A human must review and submit this draft. Nothing was sent."}

    return {"ok": False, "error": f"unknown local tool {name}"}


def list_drafts() -> list[dict]:
    return [
        {k: d[k] for k in ("id", "team", "allow", "note", "submitted")} | {"csv_bytes": len(d["csv"])}
        for d in DRAFTS.values()
    ]


def submit_draft(draft_id: str) -> dict:
    """Send a draft to the MDP desk. Human-triggered paths only."""
    d = DRAFTS.get(draft_id)
    if not d:
        return {"submitted": False, "error": "no such draft"}
    if d["submitted"]:
        return {"submitted": False, "error": "draft already submitted"}
    body = json.dumps(
        {"team": d["team"], "csv": d["csv"], "allow": "\n".join(d["allow"]), "note": d["note"]}
    ).encode()
    req = urllib.request.Request(
        f"{STATION_WEB}/api/rulebook", body, {"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            d["submitted"] = True
            return {"submitted": True, "http": resp.status, "response": resp.read().decode()[:2000]}
    except urllib.error.HTTPError as exc:
        return {"submitted": False, "http": exc.code, "response": exc.read().decode()[:2000]}
    except urllib.error.URLError as exc:
        return {"submitted": False, "error": str(exc.reason)}
