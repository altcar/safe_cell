#!/usr/bin/env python3
"""Generate one random key per container/role into software/secrets/ (gitignored).

Never overwrites an existing file unless --rotate is given. Prints names only,
never values. The MDP token (secrets/mdp_token) is issued by the desk, not by us.
"""
import argparse
import json
import os
import secrets
import sys
from pathlib import Path

D = Path(__file__).resolve().parents[1] / "secrets"
tok = lambda: secrets.token_urlsafe(32)  # noqa: E731


def put(name: str, value: str, rotate: bool, made: list, derived: bool = False) -> None:
    """derived=True: a JSON file built from plain tokens; always rewritten so it stays in sync."""
    p = D / name
    if p.exists() and not rotate and not (derived and p.read_text() != value):
        return
    p.write_text(value)
    p.chmod(0o644)  # readable by the non-root container user; the directory is 0700
    made.append(name)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rotate", action="store_true", help="replace existing keys")
    a = ap.parse_args()
    D.mkdir(exist_ok=True)
    D.chmod(0o700)
    made: list[str] = []

    def keep(name: str) -> str:  # reuse an existing plain token so JSON files stay consistent
        p = D / name
        return p.read_text() if p.exists() and not a.rotate else tok()

    # per-backend keys for the guard (what each backend presents) and for its own API
    claude, qwen, console = keep("client_backend_claude"), keep("client_backend_qwen"), keep("client_console")
    signaler = keep("client_signaler")          # the automatic status light/buzzer: may only drive those (enforced in the guard)
    claude_mcp = keep("client_claude_mcp")      # Claude Desktop / Claude Code connecting to the guard over MCP (used on the host)
    put("client_backend_claude", claude, a.rotate, made)
    put("client_backend_qwen", qwen, a.rotate, made)
    put("client_console", console, a.rotate, made)
    put("client_claude_mcp", claude_mcp, a.rotate, made)
    put("client_signaler", signaler, a.rotate, made)
    put("guard_clients", json.dumps({"backend-claude": claude, "backend-qwen": qwen, "console": console, "claude-mcp": claude_mcp,
                                     "signaler": signaler}),
        a.rotate, made, derived=True)
    put("api_key_claude", tok(), a.rotate, made)
    put("api_key_qwen", tok(), a.rotate, made)

    # human approvers for held rulebooks (different from every client token)
    approver = keep("approver_token")
    put("approver_token", approver, a.rotate, made)
    put("guard_approvers", json.dumps({"human": approver}), a.rotate, made, derived=True)

    # collector: one ingest token per sender, one read-only viewer token
    senders = {s: keep(f"ingest_{s}") for s in ("guard", "console", "backend-claude", "backend-qwen")}
    for s, t in senders.items():
        put(f"ingest_{s}", t, a.rotate, made)
    put("collector_ingest", json.dumps(senders), a.rotate, made, derived=True)
    viewer = keep("viewer_token")
    put("viewer_token", viewer, a.rotate, made)
    put("collector_viewer", json.dumps({"viewer": viewer}), a.rotate, made, derived=True)

    # provided by humans: do not invent them
    for name, why in (("mdp_token", "token from the MDP desk"), ("anthropic_key", "key from console.anthropic.com")):
        if not (D / name).exists():
            (D / name).write_text("")
            (D / name).chmod(0o644)
            print(f"NOTE: secrets/{name} is empty: put the {why} in it.", file=sys.stderr)

    print("created:", ", ".join(made) if made else "nothing (all keys already exist)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
