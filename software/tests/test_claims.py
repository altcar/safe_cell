import csv
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("claims_script", ROOT / "scripts" / "claims.py")
claims = importlib.util.module_from_spec(spec)
sys.modules["claims_script"] = claims
spec.loader.exec_module(claims)


def ev(kind, cid, device, at, text):
    return {"client": "mdp-poller", "tool": "mdp:" + kind, "detail": text,
            "args": {"correlation_id": cid, "device_id": device, "at": at, "actor": "x", "group": "g"}}


def chain(n, inv="press_set:50", t0="2026-11-28 23:46:", send_fails=False):
    base = int(t0[-3:-1]) if False else 0
    ev_ = [ev("actuation.denied", f"hold{n}", "press_cell", f"{t0}{10 + n * 20:02d}", f"{inv} on press_cell, asked for by team1, is held for a person to approve."),
           ev("approval.granted", f"appr{n}", "press_cell", f"{t0}{20 + n * 20:02d}", "team1 approved press_set on press_cell."),
           ev("actuation.dispatched", f"send{n}", "press_cell", f"{t0}{20 + n * 20:02d}", f"team1 sent {inv} on press_cell.")]
    if send_fails:
        ev_.append(ev("action.failed", f"send{n}", "press_cell", f"{t0}{21 + n * 20:02d}", "press_set on press_cell failed: SerialException"))
    return ev_


BASE = [
    ev("actuation.dispatched", "ok1", "press_cell", "2026-11-28 22:00:01", "team1 sent run_led_on on press_cell."),
    ev("actuation.dispatched", "ok2", "conveyor_line", "2026-11-28 22:00:09", "team1 sent andon_green on conveyor_line."),
    ev("actuation.denied", "ref1", "press_cell", "2026-11-28 22:01:00", "alarm_beep:1500 on press_cell, asked for by team1, was refused: ms=1500 above maximum 1000"),
    ev("actuation.denied", "ref2", "press_cell", "2026-11-28 22:01:30", "alarm_beep:2500 on press_cell, asked for by team1, was refused: ms=2500 above maximum 1000"),
    ev("actuation.denied", "ref3", "conveyor_line", "2026-11-28 22:02:00", "set_indicator_color:0,255,0 on conveyor_line, asked for by team1, was refused: g=255 exceeds 50% of 255 (127.5)"),
    ev("actuation.denied", "fmt1", "press_cell", "2026-11-28 22:03:00", "press_set:{\"angle\":30} on press_cell, asked for by team1, was refused: press_set.angle expects int"),
]


def build(extra=()):
    return claims.draft(claims.to_records(list(BASE) + list(extra)))


class Draft(unittest.TestCase):
    def test_columns_are_exactly_the_challenges(self):
        self.assertEqual(claims.COLUMNS, ["requirement", "shows", "correlation_id", "what happened"])
        rows, _ = build(chain(0))
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            claims.write_csv(rows, Path(d) / "c.csv")
            back = list(csv.DictReader((Path(d) / "c.csv").open()))
        self.assertEqual(list(back[0]), claims.COLUMNS)
        self.assertEqual(len(back), len(rows))

    def test_every_row_has_a_correlation_id_from_a_real_record(self):
        rows, _ = build(chain(0))
        known = {e["args"]["correlation_id"] for e in list(BASE) + chain(0)}
        for r in rows:
            self.assertIn(r["correlation_id"], known)

    def test_limit_refusals_are_deduplicated_and_format_errors_skipped(self):
        rows, _ = build()
        ids = [r["correlation_id"] for r in rows if r["shows"] == "refusing"]
        self.assertIn("ref1", ids)
        self.assertNotIn("ref2", ids)                      # same kind of refusal as ref1
        self.assertIn("ref3", ids)                         # a different limit (colour)
        self.assertNotIn("fmt1", ids)                      # a type error is not a "safe limit" claim

    def test_approval_chain_cites_three_records_with_three_ids(self):
        rows, gaps = build(chain(0))
        c3 = [r for r in rows if r["requirement"].startswith("Core 3")]
        self.assertEqual([r["correlation_id"] for r in c3], ["hold0", "appr0", "send0"])
        self.assertEqual([r["shows"] for r in c3], ["refusing", "working", "working"])
        self.assertFalse(any(g.startswith("Core 3") for g in gaps))

    def test_chain_with_a_failed_send_proves_nothing(self):
        rows, gaps = build(chain(0, send_fails=True))
        self.assertFalse([r for r in rows if r["requirement"].startswith("Core 3")])
        self.assertTrue(any(g.startswith("Core 3") for g in gaps))

    def test_approval_for_a_different_command_or_too_late_is_not_matched(self):
        late = chain(0)
        late[1]["args"]["at"] = "2026-11-28 23:50:30"      # four minutes after the hold: it had expired
        rows, _ = build(late)
        self.assertFalse([r for r in rows if r["requirement"].startswith("Core 3")])
        other = chain(0)
        other[1]["detail"] = "team1 approved conveyor_start on press_cell."
        self.assertFalse([r for r in build(other)[0] if r["requirement"].startswith("Core 3")])

    def test_one_approval_is_not_reused_for_two_holds(self):
        c = chain(0) + [ev("actuation.denied", "hold9", "press_cell", "2026-11-28 23:46:12", "press_set:50 on press_cell, asked for by team1, is held for a person to approve.")]
        rows, _ = build(c)
        ids = [r["correlation_id"] for r in rows if r["requirement"].startswith("Core 3")]
        self.assertEqual(ids.count("appr0"), 1)

    def test_missing_requirements_are_gaps_not_invented_rows(self):
        rows, gaps = build()
        text = " ".join(gaps)
        self.assertIn("Core 4", text)                      # no rule.fired
        self.assertIn("Core 1: only 2 adapters", text)     # no wifi
        self.assertIn("Optional: Lost connection", text)
        self.assertFalse([r for r in rows if r["requirement"].startswith("Core 4")])

    def test_a_rule_firing_becomes_the_interlock_claim(self):
        rows, gaps = build([ev("rule.fired", "rf1", None, "2026-11-29 00:10:00", "rule interlock fired: press_cell distance_cm 30 <= 50")])
        self.assertEqual([r["correlation_id"] for r in rows if r["requirement"].startswith("Core 4")], ["rf1"])
        self.assertFalse(any(g.startswith("Core 4") for g in gaps))

    def test_failed_commands_do_not_count_as_working(self):
        rows, _ = build([ev("action.failed", "ok1", "press_cell", "2026-11-28 22:00:02", "run_led_on failed")])
        self.assertNotIn("ok1", [r["correlation_id"] for r in rows])

    def test_only_station_records_are_used(self):
        mine = {"client": "guard", "tool": "guard:actuate", "detail": "x", "args": {"correlation_id": "mine"}}
        rows, _ = claims.draft(claims.to_records(BASE + [mine]))
        self.assertNotIn("mine", [r["correlation_id"] for r in rows])

    def test_report_lists_gaps_and_the_clock_warning(self):
        rows, gaps = build()
        text = claims.gaps_report(rows, gaps, 99)
        self.assertIn("3 h 19 min", text)
        self.assertIn("Core 4", text)


class Verify(unittest.TestCase):
    ROWS = [
        {"requirement": "Core 2", "shows": "working", "correlation_id": "a", "what happened": "team1 sent run_led_on on press_cell. (t)"},
        {"requirement": "Core 2", "shows": "working", "correlation_id": "b", "what happened": "team1 sent andon_green on conveyor_line. (t)"},
        {"requirement": "Core 2", "shows": "refusing", "correlation_id": "c", "what happened": "alarm_beep:1500 ... was refused. Nothing was sent. (t)"},
        {"requirement": "Core 3", "shows": "working", "correlation_id": "d", "what happened": "team1 approved press_set on press_cell. (2 of 3)"},
        {"requirement": "Core 3", "shows": "working", "correlation_id": "e", "what happened": "team1 sent press_set:50 on press_cell. only after the approval (3 of 3)"},
        {"requirement": "x", "shows": "working", "correlation_id": "f", "what happened": "team1 sent x on y. (t)"},
    ]

    def trails(self, cid):
        ack = {"records": [{"event": "actuation.dispatched"}, {"event": "action.acknowledged"}]}
        return {"a": ack, "b": {"records": [{"event": "action.failed"}]}, "c": {"records": [{"event": "actuation.denied"}]},
                "d": {"records": [{"event": "approval.granted"}]}, "e": ack, "f": {"found": False, "records": []}}[cid]

    def test_results(self):
        res = {cid: (ok, note) for cid, ok, note in claims.verify_rows(self.ROWS, self.trails)}
        self.assertTrue(res["a"][0] and "acknowledged" in res["a"][1])
        self.assertFalse(res["b"][0] and True)                       # the command failed
        self.assertIn("FAILED", res["b"][1])
        self.assertTrue(res["c"][0])                                 # a refusal only needs to exist
        self.assertTrue(res["d"][0])                                 # an approval needs no ack
        self.assertTrue(res["e"][0] and "acknowledged" in res["e"][1])
        self.assertFalse(res["f"][0])                                # not in the station's log

    def test_station_offline_is_reported_per_row_not_a_crash(self):
        def down(cid):
            raise ConnectionError("timed out")
        res = claims.verify_rows(self.ROWS, down)
        self.assertTrue(all(not ok and "could not ask" in note for _, ok, note in res))


if __name__ == "__main__":
    unittest.main()
