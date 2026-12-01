"""Rulebook validation + mock desk signing."""
from __future__ import annotations

import csv
import io
import json
import re
import time

CSV_HEADERS = ["device_id", "device_name", "model", "manufacturer", "version",
               "capabilities", "policies", "constraints", "sequence", "issuer", "signature"]
VALID_RISK = {"low", "medium", "high", "critical"}
TIER3_MAX_RISK = {"low", "medium"}

def validate_row(row: dict) -> list[str]:
    errors = []
    if not row.get("device_id") or "." in row["device_id"] or not re.fullmatch(r"[A-Za-z0-9_]+", row["device_id"]):
        errors.append("invalid device_id (letters/digits/_ only, no '.')")
    parsed = {}
    for col in ("capabilities", "policies", "constraints"):
        try:
            parsed[col] = json.loads(row.get(col) or "[]")
        except json.JSONDecodeError as e:
            errors.append(f"invalid JSON in {col}: {e}")
    caps = parsed.get("capabilities")
    if isinstance(caps, list):
        actions = [c for c in caps if isinstance(c, dict) and c.get("kind") == "action"]
        if not any(c.get("safe_state") is True for c in actions):
            errors.append("no action marked safe_state=true")
        for c in actions:
            if c.get("risk") in ("high", "critical"):
                errors.append(f"action {c.get('name')!r} has risk above medium (tier 3 refuses)")
    elif "capabilities" in parsed:
        errors.append("capabilities must be a JSON array")
    # signed columns must be empty on submission
    for col in ("sequence", "issuer", "signature"):
        if row.get(col):
            errors.append(f"{col} must be empty on submission (desk fills it)")
    # allow-list sanity
    return errors

def validate_csv_text(text: str) -> list[str]:
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if len(rows) < 2:
        return ["expected header + at least one device row"]
    if rows[0] != CSV_HEADERS:
        return [f"header mismatch; got {rows[0]}"]
    errors = []
    for idx, row in enumerate(rows[1:], start=2):
        if len(row) != len(CSV_HEADERS):
            errors.append(f"row {idx}: expected 11 columns, got {len(row)}")
            continue
        rec = dict(zip(CSV_HEADERS, row))
        for e in validate_row(rec):
            errors.append(f"row {idx}: {e}")
    return errors

def sign(row: dict, issuer: str = "MDP desk") -> dict:
    """Mock signing: fills sequence/issuer/signature."""
    row = dict(row)
    row["sequence"] = str(int(time.time()))
    row["issuer"] = issuer
    row["signature"] = "mocksig-" + row["device_id"] + "-" + row["sequence"]
    return row
