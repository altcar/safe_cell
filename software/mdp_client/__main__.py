"""CLI: python3 -m mdp_client status | tools | call TOOL [JSON_ARGS]  (run from software/)"""

import json
import sys
import time

from .client import MDPClient, MDPError


def status(c: MDPClient) -> int:
    ok = True
    claims = c.claims
    left = c.seconds_until_expiry()
    print(f"endpoint : {c.url}")
    print(f"identity : {claims.get('sub', '?')}  scopes: {claims.get('scope', '?')}")
    if left is not None:
        print(f"token    : {'EXPIRED' if left <= 0 else f'valid for {left / 3600:.1f} h'}")
        ok &= left > 0
    info = c.connect()
    srv = info.get("serverInfo", {})
    print(f"server   : {srv.get('name')} {srv.get('version')}  (session ok)")
    print(f"adapters : {c.call('list_adapters')}")
    devs = c.call("list_connected_devices").get("devices", [])
    print(f"devices  : {[d['device_id'] for d in devs] or 'none connected'}")
    for d in devs:
        try:
            v = c.call("pull_telemetry", {"device_id": d["device_id"], "telemetry": "distance_cm"})
            print(f"  {d['device_id']}: distance_cm = {v.get('value')}")
        except MDPError:
            pass  # not every device has distance_cm
    return 0 if ok else 1


def main() -> int:
    args = sys.argv[1:] or ["status"]
    try:
        c = MDPClient()
        if args[0] == "status":
            return status(c)
        if args[0] == "tools":
            for t in c.list_tools():
                print(t["name"])
            return 0
        if args[0] == "call" and len(args) >= 2:
            out = c.call(args[1], json.loads(args[2]) if len(args) > 2 else {})
            print(json.dumps(out, indent=2) if not isinstance(out, str) else out)
            return 0
        print(__doc__)
        return 2
    except MDPError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
