import copy
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_rule_script", ROOT / "scripts" / "check_rule.py")
cr = importlib.util.module_from_spec(spec)
sys.modules["check_rule_script"] = cr
spec.loader.exec_module(cr)

GOOD = json.loads((ROOT / "rules" / "zone_interlock.json").read_text())

# the AI backend's draft, as it came out of /api/interlock/draft (note on_start/on_stop at the top level)
BROKEN_DRAFT = {
    "candidate_rule": {
        "description": "SafeCell USB and BLE interlock candidate", "enabled": False,
        "when": {"op": "any", "items": [
            {"telemetry": {"device_id": "press_cell", "name": "distance_cm", "op": "<=", "value": 50, "interval_ms": 500}},
            {"telemetry": {"device_id": "press_cell", "name": "guard_closed", "op": "==", "value": 0, "interval_ms": 500}}]},
        "execution": {"mode": "once", "on_conflict": "skip"},
        "on_start": [{"invoke": "press_cell.usb_serial.press_stop"}, {"invoke": "conveyor_line.ble.conveyor_stop"}],
        "on_stop": []}}


def errs(rule):
    return cr.check_rule(rule)[0]


class Rule(unittest.TestCase):
    def test_our_interlock_rule_is_valid(self):
        e, w = cr.check_rule(GOOD)
        self.assertEqual((e, w), ([], []))

    def test_the_real_draft_bug_is_caught_with_a_useful_message(self):
        e = errs(BROKEN_DRAFT)
        self.assertTrue(any("'on_start' is at the top level" in x and "execution.on_start" in x for x in e), e)
        self.assertTrue(any("'on_stop' is at the top level" in x for x in e), e)

    def test_wrapped_and_bare_forms_are_both_understood(self):
        self.assertEqual(cr.unwrap({"candidate_rule": GOOD}), GOOD)
        self.assertEqual(errs({"candidate_rule": GOOD}), [])

    def test_unknown_device_adapter_and_interface(self):
        r = copy.deepcopy(GOOD)
        r["execution"]["on_start"] = [{"invoke": "ghost.usb_serial.press_stop"}, {"invoke": "press_cell.ble.press_stop"},
                                      {"invoke": "press_cell.usb_serial.explode"}]
        e = " | ".join(errs(r))
        self.assertIn("device 'ghost' is not in any contract", e)
        self.assertIn("'press_cell' is on 'usb_serial', not 'ble'", e)
        self.assertIn("no action 'explode'", e)

    def test_an_interlock_may_only_stop_things(self):
        r = copy.deepcopy(GOOD)
        r["execution"]["on_start"] = [{"invoke": "press_cell.usb_serial.press_set:90"}]
        self.assertTrue(any("must only stop things" in x for x in errs(r)))
        r["execution"]["on_start"] = [{"invoke": "conveyor_line.ble.conveyor_start"}]
        self.assertTrue(any("must only stop things" in x for x in errs(r)))

    def test_telemetry_that_the_device_does_not_have(self):
        r = copy.deepcopy(GOOD)
        r["when"]["items"][0]["telemetry"]["name"] = "temp_c"            # that belongs to conveyor_line
        r["when"]["items"][1]["telemetry"]["device_id"] = "nobody"
        e = " | ".join(errs(r))
        self.assertIn("'press_cell' has no telemetry 'temp_c'", e)
        self.assertIn("device 'nobody' is not in any contract", e)

    def test_bad_operators_values_and_structure(self):
        r = copy.deepcopy(GOOD)
        r["when"]["items"][0]["telemetry"]["op"] = "=>"
        r["when"]["items"][1]["telemetry"]["value"] = {"x": 1}
        r["when"]["op"] = "maybe"
        e = " | ".join(errs(r))
        self.assertIn("op must be one of", e)
        self.assertIn("needs a plain 'value'", e)
        self.assertIn("op must be any, all, seq or not", e)

    def test_missing_and_unknown_parts(self):
        self.assertTrue(any("missing 'when'" in x for x in errs({"execution": GOOD["execution"]})))
        self.assertTrue(any("missing 'execution'" in x for x in errs({"when": GOOD["when"]})))
        r = copy.deepcopy(GOOD); r["surprise"] = 1; r["execution"]["extra"] = 1
        e = " | ".join(errs(r))
        self.assertIn("unknown top-level key 'surprise'", e)
        self.assertIn("unknown key 'execution.extra'", e)
        self.assertEqual(cr.check_rule([])[0], ["the file does not contain a rule object"])

    def test_step_shapes(self):
        r = copy.deepcopy(GOOD)
        r["execution"]["on_start"] = [200, {"wait": 200, "invoke": "press_cell.usb_serial.press_stop"}, {"invoke": "not an invocation"}]
        e = " | ".join(errs(r))
        self.assertIn("exactly one of", e)
        self.assertIn("invoke must look like", e)

    def test_loop_mode_needs_a_wait(self):
        r = copy.deepcopy(GOOD); r["execution"]["mode"] = "loop"
        self.assertTrue(any("loop mode needs" in x for x in errs(r)))
        r["execution"]["on_start"].append({"wait": 200})
        self.assertFalse(any("loop mode needs" in x for x in errs(r)))

    def test_disabled_is_a_warning_and_empty_actions_too(self):
        r = copy.deepcopy(GOOD); r["enabled"] = False
        self.assertTrue(any("switched off" in w for w in cr.check_rule(r)[1]))
        r = copy.deepcopy(GOOD); r["execution"]["on_start"] = []
        self.assertTrue(any("do nothing" in w for w in cr.check_rule(r)[1]))

    def test_the_no_echo_reading_also_trips_the_interlock(self):
        # distance_cm <= 50 is true for 0 (no echo), so a dead sensor stops the machines instead of reading as 'clear'
        t = GOOD["when"]["items"][0]["telemetry"]
        self.assertEqual((t["op"], t["value"]), ("<=", 50))
        self.assertTrue(0 <= t["value"])


if __name__ == "__main__":
    unittest.main()
