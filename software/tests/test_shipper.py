import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("guard_shipper", ROOT / "guard" / "shipper.py")
ship = importlib.util.module_from_spec(spec)
sys.modules["guard_shipper"] = ship
spec.loader.exec_module(ship)


class MakeEvent(unittest.TestCase):
    def test_shape_and_sanitising(self):
        e = ship.make_event("guard", "actuate", "console", "Pending Approval!", "waiting", {"invocation": "a.b.c", "correlation_id": "abc123"})
        self.assertEqual(e["event"], "guard:actuate")
        self.assertRegex(e["status"], r"^[a-z_]{1,24}$")
        self.assertEqual(e["correlation_id"], "abc123")
        self.assertEqual(e["summary"], "console: waiting")
        self.assertEqual(e["data"]["args"]["invocation"], "a.b.c")

    def test_bad_inputs_are_made_acceptable_not_dropped(self):
        e = ship.make_event("guard", "weird tool/name", "c", "", "x" * 999, {"correlation_id": "has space"})
        self.assertEqual(e["event"], "guard:event")
        self.assertEqual(e["status"], "ok")
        self.assertNotIn("correlation_id", e)
        self.assertLessEqual(len(e["summary"]), 300)

    def test_huge_args_are_truncated(self):
        e = ship.make_event("guard", "x", "c", "ok", args={"blob": "y" * 9000})
        self.assertIn("truncated", e["data"]["args"])


class Delivery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.spool = Path(self.tmp.name) / "spool.jsonl"
        self.log, self.mode = [], "ok"

        def post(url, token, payload):
            self.log.append((url, token, payload["event"]))
            return self.mode if isinstance(self.mode, str) else self.mode(payload)

        self.s = ship.Shipper("http://collector:9200", "tok", self.spool, post=post, start_thread=False)

    def ev(self, n):
        return {"event": f"guard:e{n}", "status": "ok", "summary": "s", "data": {}}

    def test_delivers_in_order_and_empties_the_spool(self):
        for n in range(3):
            self.s.submit(self.ev(n))
        self.assertEqual(self.s.pending(), 3)
        self.assertEqual(self.s.flush_once(), 3)
        self.assertEqual([x[2] for x in self.log], ["guard:e0", "guard:e1", "guard:e2"])
        self.assertEqual(self.s.pending(), 0)
        self.assertEqual(self.log[0][:2], ("http://collector:9200", "tok"))

    def test_nothing_is_lost_while_the_collector_is_down(self):
        self.mode = "retry"
        for n in range(3):
            self.s.submit(self.ev(n))
        self.assertEqual(self.s.flush_once(), 0)
        self.assertEqual(self.s.pending(), 3)
        self.assertEqual(len(self.log), 1)                    # stops at the first failure, does not hammer
        self.mode = "ok"
        self.assertEqual(self.s.flush_once(), 3)              # replayed in the original order
        self.assertEqual([x[2] for x in self.log[1:]], ["guard:e0", "guard:e1", "guard:e2"])

    def test_survives_a_restart(self):
        self.mode = "retry"
        self.s.submit(self.ev(1)); self.s.submit(self.ev(2))
        again = ship.Shipper("http://collector:9200", "tok", self.spool, post=lambda u, t, p: "ok", start_thread=False)
        self.assertEqual(again.pending(), 2)
        self.assertEqual(again.flush_once(), 2)

    def test_a_poison_event_is_dropped_and_does_not_block_the_rest(self):
        self.mode = lambda p: "rejected" if p["event"] == "guard:e1" else "ok"
        for n in range(3):
            self.s.submit(self.ev(n))
        self.assertEqual(self.s.flush_once(), 3)
        self.assertEqual(self.s.pending(), 0)
        self.assertEqual((self.s.stats["sent"], self.s.stats["rejected"]), (2, 1))

    def test_corrupt_spool_lines_do_not_wedge_delivery(self):
        self.spool.write_text('not json\n' + json.dumps(self.ev(1)) + "\n")
        self.assertEqual(self.s.flush_once(), 2)
        self.assertEqual(self.s.pending(), 0)

    def test_spool_is_capped_keeping_the_newest(self):
        self.s.max_spool = 5
        self.mode = "retry"
        for n in range(8):
            self.s.submit(self.ev(n))
        self.assertEqual(self.s.pending(), 5)
        self.assertEqual(self.s.stats["dropped"], 3)
        self.mode = "ok"
        self.s.flush_once()
        self.assertEqual([x[2] for x in self.log[-5:]], [f"guard:e{n}" for n in range(3, 8)])

    def test_events_added_during_delivery_are_kept(self):
        def post(url, token, payload):
            if payload["event"] == "guard:e0":
                self.s.submit(self.ev(9))                      # arrives mid-flush
            return "ok"
        self.s.post = post
        self.s.submit(self.ev(0))
        self.s.flush_once()
        self.assertEqual(self.s.pending(), 1)

    def test_submit_is_fast_even_when_the_collector_is_dead(self):
        import time
        self.mode = "retry"
        t = time.time()
        for n in range(50):
            self.s.submit(self.ev(n))
        self.assertLess(time.time() - t, 2.0)

    def test_background_thread_delivers(self):
        got = []
        s = ship.Shipper("http://c", "t", Path(self.tmp.name) / "bg.jsonl", post=lambda u, t, p: got.append(p) or "ok", interval=0.05)
        self.addCleanup(s.close)
        s.submit(self.ev(1))
        import time
        for _ in range(60):
            if got:
                break
            time.sleep(0.05)
        self.assertEqual(len(got), 1)


class Routine(unittest.TestCase):
    def test_console_reads_are_not_shipped_but_everything_else_is(self):
        for tool in ("pull_telemetry", "list_connected_devices", "simulate_invocation", "get_audit_trail"):
            self.assertFalse(ship.should_ship("console", tool), tool)
        for client, tool in (("console", "actuate"), ("console", "validation"), ("console", "auth"),
                             ("backend-claude", "pull_telemetry"), ("backend-qwen", "simulate_invocation"),
                             ("?", "auth"), ("human", "rulebook_approve"), ("ai", "rulebook_propose")):
            self.assertTrue(ship.should_ship(client, tool), (client, tool))


if __name__ == "__main__":
    unittest.main()
