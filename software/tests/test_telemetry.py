import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("console_telemetry", ROOT / "audit_viewer" / "telemetry.py")
tel = importlib.util.module_from_spec(spec)
sys.modules["console_telemetry"] = tel
spec.loader.exec_module(tel)


def ok(v): return {"status": "ok", "value": v}


class Zone(unittest.TestCase):
    def test_clear_needs_good_data(self):
        self.assertEqual(tel.zone_state(ok(108), ok(1))["state"], "CLEAR")
        self.assertEqual(tel.zone_state(ok(51), ok(1))["state"], "CLEAR")

    def test_boundary_and_near_are_occupied(self):
        for d in (50, 49, 30, 1):
            self.assertEqual(tel.zone_state(ok(d), ok(1))["state"], "OCCUPIED", d)

    def test_open_guard_is_occupied_even_when_far(self):
        self.assertEqual(tel.zone_state(ok(200), ok(0))["state"], "OCCUPIED")

    def test_zero_is_no_echo_never_clear(self):
        r = tel.zone_state(ok(0), ok(1))
        self.assertEqual(r["state"], "UNKNOWN")
        self.assertIn("no echo", r["reasons"][0])

    def test_missing_or_stale_is_unknown_never_clear(self):
        for d in (None, {"status": "stale"}, {"status": "error"}, {"status": "waiting"}):
            self.assertEqual(tel.zone_state(d, ok(1))["state"], "UNKNOWN", d)
        self.assertEqual(tel.zone_state(ok(108), {"status": "stale"})["state"], "UNKNOWN")

    def test_no_guard_sensor_uses_distance_only(self):
        self.assertEqual(tel.zone_state(ok(108), None)["state"], "CLEAR")


class Poller(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.script = {}   # (tool, key) -> list of responses (last repeats)
        self.calls = []

        def call(tool, args):
            self.calls.append((tool, dict(args)))
            if tool == "list_connected_devices":
                return {"devices": [{"device_id": "press_cell", "adapter": "usb_serial", "capabilities_available": True},
                                    {"device_id": "bare", "adapter": "ble", "capabilities_available": False}]}
            if tool == "get_device_contract":
                return {"contract": {"capabilities": [{"name": "press_set", "kind": "action"},
                                                      {"name": "distance_cm", "kind": "telemetry"},
                                                      {"name": "guard_closed", "kind": "telemetry"}]}}
            q = self.script[args["telemetry"]]
            r = q.pop(0) if len(q) > 1 else q[0]
            if isinstance(r, Exception):
                raise r
            return r

        self.t = tel.Telemetry(call, interval=8, clock=lambda: self.now)
        self.script = {"distance_cm": [ok(108)], "guard_closed": [ok(1)]}

    def pulls(self):
        return [c for c in self.calls if c[0] == "pull_telemetry"]

    def test_discovers_only_contracted_telemetry(self):
        self.t.poll_once()
        self.assertEqual({c[1]["device_id"] for c in self.pulls()}, {"press_cell"})
        self.assertEqual({c[1]["telemetry"] for c in self.pulls()}, {"distance_cm", "guard_closed"})
        s = self.t.snapshot()
        self.assertEqual(s["zone"]["state"], "CLEAR")
        self.assertEqual(s["readings"]["press_cell.distance_cm"]["status"], "ok")

    def test_one_pull_per_reading_per_interval(self):
        self.t.poll_once(); n = len(self.pulls())
        self.now += 3; self.t.poll_once()
        self.assertEqual(len(self.pulls()), n)       # not due yet
        self.now += 6; self.t.poll_once()
        self.assertEqual(len(self.pulls()), 2 * n)

    def test_failure_backs_off_and_records_error(self):
        self.script["distance_cm"] = [{"status": "error", "error": "telemetry pull already pending for press_cell.distance_cm"}]
        self.t.poll_once()
        r = self.t.snapshot()["readings"]["press_cell.distance_cm"]
        self.assertEqual((r["status"], r["fails"]), ("error", 1))
        self.assertIn("already pending", r["error"])
        gaps = []
        for _ in range(5):
            before = self.t.readings["press_cell.distance_cm"]["next_try"]
            self.now = before
            self.t.poll_once()
            gaps.append(self.t.readings["press_cell.distance_cm"]["next_try"] - self.now)
        self.assertEqual(gaps, sorted(gaps))
        self.assertLessEqual(max(gaps), 60)
        self.assertEqual(self.t.snapshot()["zone"]["state"], "UNKNOWN")   # a dead sensor is never 'clear'

    def test_recovery_resets_backoff(self):
        self.script["distance_cm"] = [RuntimeError("boom"), ok(80)]
        self.t.poll_once()
        self.now = self.t.readings["press_cell.distance_cm"]["next_try"]
        self.t.poll_once()
        r = self.t.snapshot()["readings"]["press_cell.distance_cm"]
        self.assertEqual((r["status"], r["value"], r["fails"]), ("ok", 80, 0))

    def test_old_value_becomes_stale(self):
        self.t.poll_once()
        self.now += 8 * 3 + 6
        s = self.t.snapshot()
        self.assertEqual(s["readings"]["press_cell.distance_cm"]["status"], "stale")
        self.assertEqual(s["zone"]["state"], "UNKNOWN")

    def test_history_is_bounded(self):
        for _ in range(tel.HISTORY + 20):
            self.now += 9
            self.t.poll_once()
        self.assertEqual(len(self.t.snapshot()["readings"]["press_cell.guard_closed"]["history"]), tel.HISTORY)

    def test_unreachable_guard_is_reported_not_raised(self):
        def dead(tool, args): raise ConnectionError("guard down")
        t = tel.Telemetry(dead, clock=lambda: self.now)
        self.assertEqual(t.poll_once(), 0)
        self.assertIn("guard down", t.snapshot()["error"])

    def test_near_reading_gives_occupied(self):
        self.script["distance_cm"] = [ok(30)]
        self.t.poll_once()
        self.assertEqual(self.t.snapshot()["zone"]["state"], "OCCUPIED")


if __name__ == "__main__":
    unittest.main()
