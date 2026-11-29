import copy
import csv
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "guard"))
import rulebook_guard as rg  # noqa: E402

CONTRACTS = ROOT.parent / "contracts"
ALLOW = ["usb_serial=/dev/ttyACM0"]


def base_text(device="press_cell"):
    return (CONTRACTS / f"{device}-rulebook.csv").read_text(encoding="utf-8")


def mutate(device="press_cell", fn=None, set_cols=None):
    """Rewrite a baseline CSV after applying fn(caps, cons) to its parsed JSON."""
    rows = list(csv.reader(io.StringIO(base_text(device))))
    h, r = rows[0], rows[1]
    caps, cons = json.loads(r[h.index("capabilities")]), json.loads(r[h.index("constraints")])
    if fn:
        fn(caps, cons)
    r[h.index("capabilities")] = json.dumps(caps, separators=(",", ":"))
    r[h.index("constraints")] = json.dumps(cons, separators=(",", ":"))
    for k, v in (set_cols or {}).items():
        r[h.index(k)] = v
    out = io.StringIO()
    csv.writer(out).writerows([h, r])
    return out.getvalue()


def cap(caps, name):
    return next(c for c in caps if c["name"] == name)


class Evaluate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = rg.load_baseline(CONTRACTS)

    def ev(self, text, allow=ALLOW):
        return rg.evaluate(text, allow, self.base)

    def test_baseline_is_loaded(self):
        self.assertTrue({"press_cell", "conveyor_line"} <= set(self.base))

    def test_identical_is_approved(self):
        r = self.ev(base_text())
        self.assertEqual((r["verdict"], r["reasons"]), ("approved", []))

    def test_tightening_is_approved(self):
        def tighten(caps, cons):
            next(c for c in cons if c["capability"] == "press_set" and c["type"] == "range")["max"] = 90
            next(c for c in cons if c["capability"] == "press_set" and c["type"] == "rate")["min_interval_ms"] = 4000
        self.assertEqual(self.ev(mutate(fn=tighten))["verdict"], "approved")

    def test_widening_range_is_rejected(self):
        def widen(caps, cons):
            next(c for c in cons if c["capability"] == "press_set" and c["type"] == "range")["max"] = 180
        r = self.ev(mutate(fn=widen))
        self.assertEqual(r["verdict"], "rejected")
        self.assertTrue(any("range widened" in x for x in r["reasons"]))

    def test_loosened_rate_is_rejected(self):
        def loosen(caps, cons):
            next(c for c in cons if c["capability"] == "press_set" and c["type"] == "rate")["min_interval_ms"] = 0
        self.assertEqual(self.ev(mutate(fn=loosen))["verdict"], "rejected")

    def test_removed_constraint_is_rejected(self):
        def drop(caps, cons):
            cons[:] = [c for c in cons if not (c["capability"] == "press_set" and c["type"] == "range")]
        self.assertEqual(self.ev(mutate(fn=drop))["verdict"], "rejected")

    def test_dropping_human_approval_is_rejected(self):
        def drop(caps, cons):
            cap(caps, "press_set").pop("outcome")
        r = self.ev(mutate(fn=drop))
        self.assertEqual(r["verdict"], "rejected")
        self.assertTrue(any("approval outcome weakened" in x for x in r["reasons"]))

    def test_removing_safe_state_is_rejected(self):
        def drop(caps, cons):
            cap(caps, "press_stop").pop("safe_state")
        self.assertEqual(self.ev(mutate(fn=drop))["verdict"], "rejected")

    def test_removing_a_capability_is_rejected(self):
        def drop(caps, cons):
            caps[:] = [c for c in caps if c["name"] != "press_stop"]
        self.assertEqual(self.ev(mutate(fn=drop))["verdict"], "rejected")

    def test_risk_raise_and_high_risk_rejected(self):
        def up(caps, cons):
            cap(caps, "press_retract")["risk"] = "high"
        r = self.ev(mutate(fn=up))
        self.assertEqual(r["verdict"], "rejected")

    def test_lease_loosened_is_rejected(self):
        def loosen(caps, cons):
            cap(caps, "conveyor_start")["lease_ms"] = 600000
        self.assertEqual(self.ev(mutate("conveyor_line", loosen))["verdict"], "rejected")

    def test_magnitude_cap_raised_is_rejected(self):
        def up(caps, cons):
            next(c for c in cons if c["type"] == "magnitude")["max_pct"] = 100
        self.assertEqual(self.ev(mutate("conveyor_line", up), ["ble=80:B5:4E:E8:B6:AD"])["verdict"], "rejected")

    def test_signed_columns_must_be_empty(self):
        self.assertEqual(self.ev(mutate(set_cols={"signature": "FORGED"}))["verdict"], "rejected")

    def test_new_action_needs_review(self):
        def add(caps, cons):
            caps.append({"name": "press_overdrive", "kind": "action", "description": "x", "usage": "invoke press_overdrive",
                         "risk": "medium", "params": []})
        self.assertEqual(self.ev(mutate(fn=add))["verdict"], "needs_review")

    def test_unknown_device_needs_review(self):
        t = base_text().replace("press_cell", "press_cell2")
        self.assertEqual(self.ev(t)["verdict"], "needs_review")

    def test_missing_allow_list_needs_review(self):
        self.assertEqual(self.ev(base_text(), [])["verdict"], "needs_review")

    def test_bad_allow_entries_rejected(self):
        for bad in ["rm -rf /", "usb_serial=/etc/passwd", "ble=nothex", "wifi=evil.com:80", "unknown=1.2.3.4:5"]:
            self.assertEqual(self.ev(base_text(), [bad])["verdict"], "rejected", bad)

    def test_garbage_and_empty_rejected(self):
        for t in ["", "   ", "garbage", "a,b,c\n1,2,3", "x" * (rg.MAX_CSV + 1)]:
            self.assertEqual(self.ev(t)["verdict"], "rejected")


class Flow(unittest.TestCase):
    def make(self, mode="auto", per_hour=3, ok=True):
        self.calls = []

        def fake(station, payload):
            self.calls.append(payload)
            return {"ok": True, "http": 200, "response": {"id": "abc"}} if ok else {"ok": False, "error": "down"}

        self.now = 1000.0
        return rg.RulebookGuard(CONTRACTS, "Team 102", "https://station", mode, per_hour, fake, lambda: self.now)

    @staticmethod
    def variant(n):  # distinct, still-valid tightenings
        def f(caps, cons):
            next(c for c in cons if c["capability"] == "press_set" and c["type"] == "range")["max"] = 120 - n
        return mutate(fn=f)

    def test_auto_submits_approved_with_fixed_team(self):
        g = self.make()
        r = g.propose(base_text(), ALLOW, "note")
        self.assertTrue(r["submitted"])
        self.assertEqual(self.calls[0]["team"], "Team 102")
        self.assertEqual(self.calls[0]["allow"], "usb_serial=/dev/ttyACM0")

    def test_duplicate_is_not_resubmitted(self):
        g = self.make()
        g.propose(base_text(), ALLOW)
        r = g.propose(base_text(), ALLOW)
        self.assertTrue(r.get("duplicate"))
        self.assertEqual(len(self.calls), 1)

    def test_rejected_never_submits(self):
        g = self.make()
        r = g.propose(mutate(set_cols={"signature": "X"}), ALLOW)
        self.assertEqual((r["verdict"], r["submitted"]), ("rejected", False))
        self.assertEqual(self.calls, [])

    def test_needs_review_is_held_even_in_auto_then_human_approves(self):
        g = self.make("auto")
        r = g.propose(base_text(), [])  # no allow-list -> needs_review
        self.assertTrue(r["held"])
        self.assertEqual(self.calls, [])
        self.assertTrue(g.approve(r["pending_id"])["submitted"])  # only a human can release it
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(g.pending, {})

    def test_review_mode_holds_approved_and_human_submits(self):
        g = self.make("review")
        r = g.propose(base_text(), ALLOW)
        self.assertTrue(r["held"] and not r["submitted"])
        self.assertEqual(self.calls, [])
        self.assertTrue(g.approve(r["pending_id"])["submitted"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(g.pending, {})

    def test_rate_limit_and_window_reset(self):
        g = self.make(per_hour=3)
        for n in range(3):
            self.assertTrue(g.propose(self.variant(n), ALLOW)["submitted"])
        r = g.propose(self.variant(3), ALLOW)
        self.assertTrue(r.get("rate_limited"))
        self.assertEqual(len(self.calls), 3)
        self.now += 3601
        self.assertTrue(g.propose(self.variant(3), ALLOW)["submitted"])

    def test_station_failure_is_not_recorded_as_sent(self):
        g = self.make(ok=False)
        r = g.propose(base_text(), ALLOW)
        self.assertFalse(r["submitted"])
        self.assertIn("error", r)
        g._submit = lambda s, p: {"ok": True, "response": {}}
        self.assertTrue(g.propose(base_text(), ALLOW)["submitted"])  # retry works

    def test_bad_mode_rejected(self):
        with self.assertRaises(ValueError):
            rg.RulebookGuard(CONTRACTS, "t", "s", mode="yolo")


if __name__ == "__main__":
    unittest.main()
