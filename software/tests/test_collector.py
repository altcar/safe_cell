import json
import sys
import tempfile
import unittest
from pathlib import Path

from starlette.testclient import TestClient

import importlib.util


def _load(name, path):
    """Load a service's server.py under a unique module name (several services share the file name)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "guard"))  # collector imports the shared audit chain
srv = _load("collector_server", ROOT / "collector" / "server.py")

ING = {"guard": "g" * 32, "backend-claude": "c" * 32}
VIEW = {"viewer": "v" * 32}


def hdr(token):
    return {"Authorization": f"Bearer {token}"}


def feed(records, chain_ok=True, anchors_ok=True):
    return {
        "records": records,  # newest first, like the station
        "integrity": {"chain_ok": chain_ok, "records": len(records), "complete": chain_ok,
                      "anchors": {"ok": anchors_ok, "problems": [] if anchors_ok else ["cut"]},
                      "reason": None if chain_ok else "record is not valid JSON"},
    }


def rec(at, event, corr, summary="s"):
    return {"at": at, "event": event, "correlation_id": corr, "summary": summary,
            "device_id": "press_cell", "actor": "anonymous", "group": "commands"}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "master.jsonl"
        self.col = srv.Collector(self.path)
        self.client = TestClient(srv.build_app(self.col, ING, VIEW))

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, body, token=ING["guard"], raw=None):
        return self.client.post("/ingest", headers=hdr(token) if token else {}, content=raw if raw is not None else json.dumps(body))

    # ---- auth
    def test_ingest_requires_token(self):
        self.assertEqual(self.post({"event": "x"}, token=None).status_code, 401)
        self.assertEqual(self.post({"event": "x"}, token="wrong" * 8).status_code, 401)

    def test_viewer_cannot_ingest_and_ingester_cannot_read(self):
        self.assertEqual(self.post({"event": "x"}, token=VIEW["viewer"]).status_code, 401)
        self.assertEqual(self.client.get("/events", headers=hdr(ING["guard"])).status_code, 401)
        self.assertEqual(self.client.get("/verify").status_code, 401)

    def test_healthz_is_open_and_minimal(self):
        r = self.client.get("/healthz")
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True}))

    # ---- ingest
    def test_sender_comes_from_token_not_body(self):
        r = self.post({"event": "tool.call", "source": "backend-claude", "client": "backend-claude", "summary": "hi"})
        self.assertEqual(r.status_code, 201)
        ev = self.client.get("/events", headers=hdr(VIEW["viewer"])).json()["events"]
        self.assertEqual(ev[-1]["client"], "guard")

    def test_validation(self):
        bad = [{"event": "has space"}, {"event": ""}, {"nope": 1}, {"event": "ok", "status": "BAD STATUS"},
               {"event": "ok", "summary": "x" * 301}, {"event": "ok", "correlation_id": "a b"},
               {"event": "ok", "data": {"k": "x" * 5000}}, ["not", "an", "object"]]
        for body in bad:
            self.assertEqual(self.post(body).status_code, 422, body)
        self.assertEqual(self.post(None, raw="not json").status_code, 400)
        self.assertEqual(self.post(None, raw="x" * (srv.MAX_BODY + 1)).status_code, 413)
        self.assertEqual(self.col.verify()["entries"], 0)  # nothing bad was written

    def test_chain_verifies_and_detects_tampering(self):
        for i in range(4):
            self.assertEqual(self.post({"event": f"e{i}"}).status_code, 201)
        self.assertEqual(self.client.get("/verify", headers=hdr(VIEW["viewer"])).json(), {"ok": True, "entries": 4})
        lines = self.path.read_text().splitlines()
        r = json.loads(lines[1]); r["client"] = "someone-else"; lines[1] = json.dumps(r, sort_keys=True)
        self.path.write_text("\n".join(lines) + "\n")
        v = self.client.get("/verify", headers=hdr(VIEW["viewer"])).json()
        self.assertFalse(v["ok"])
        self.assertEqual(v["line"], 2)

    def test_chain_survives_restart(self):
        self.post({"event": "before"})
        col2 = srv.Collector(self.path)
        col2.ingest("guard", {"event": "after"})
        self.assertEqual(col2.verify(), {"ok": True, "entries": 2})

    # ---- station feed
    def test_station_dedupe_order_and_integrity(self):
        f = feed([rec("2026-11-28 10:00:02", "b", "c2"), rec("2026-11-28 10:00:01", "a", "c1")])
        self.assertEqual(self.col.ingest_station(f), 3)  # 2 records + first integrity snapshot
        self.assertEqual(self.col.ingest_station(f), 0)  # nothing new
        tools = [r["tool"] for r in self.col.tail(10)]
        self.assertEqual(tools, ["mdp:a", "mdp:b", "mdp:integrity"])  # oldest first
        f2 = feed([rec("2026-11-28 10:00:03", "c", "c3")] + f["records"])
        self.assertEqual(self.col.ingest_station(f2), 1)

    def test_station_integrity_break_is_recorded_once(self):
        self.col.ingest_station(feed([], chain_ok=True))
        self.assertEqual(self.col.ingest_station(feed([], chain_ok=False, anchors_ok=False)), 1)
        self.assertEqual(self.col.ingest_station(feed([], chain_ok=False, anchors_ok=False)), 0)
        last = self.col.tail(1)[0]
        self.assertEqual((last["tool"], last["status"]), ("mdp:integrity", "broken"))

    def test_station_reachability_logs_transitions_only(self):
        for up in (False, False, True, True, False):
            self.col.station_state(up, "x")
        self.assertEqual([r["tool"] for r in self.col.tail(10)],
                         ["station:unreachable", "station:reachable", "station:unreachable"])

    # ---- config
    def test_reserved_and_weak_tokens_rejected(self):
        d = Path(self.tmp.name)
        (d / "a.json").write_text(json.dumps({srv.POLLER: "x" * 32}))
        (d / "b.json").write_text(json.dumps({"s": "short"}))
        for f in ("a.json", "b.json"):
            with self.assertRaises(RuntimeError):
                srv._load_tokens(d / f, "ingest")


if __name__ == "__main__":
    unittest.main()
