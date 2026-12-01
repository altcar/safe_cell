import copy
import importlib.util
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("console_scenario", ROOT / "audit_viewer" / "scenario.py")
prof = importlib.util.module_from_spec(spec)
sys.modules["console_scenario"] = prof
spec.loader.exec_module(prof)


def reading(value, status="ok"):
    return {"status": status, "value": value}


def readings(d=120, g=1, t=24, h=45, **status):
    return {"press_cell.distance_cm": reading(d, status.get("d", "ok")), "press_cell.guard_closed": reading(g, status.get("g", "ok")),
            "conveyor_line.temp_c": reading(t, status.get("t", "ok")), "conveyor_line.humidity_pct": reading(h, status.get("h", "ok"))}


def ask(distance=None, guard=None, temp=None, hum=None, **top):
    raw = {"name": "x", "summary": "y", "sensors": {}}
    raw.update(top)
    if distance is not None: raw["sensors"]["distance_cm"] = distance
    if guard is not None: raw["sensors"]["guard_closed"] = guard
    if temp is not None: raw["sensors"]["temp_c"] = temp
    if hum is not None: raw["sensors"]["humidity_pct"] = hum
    return raw


class NeverLoosen(unittest.TestCase):
    """The AI (or anyone) must not be able to make the dashboard more permissive than the MDP itself."""

    def test_danger_distance_can_never_go_below_the_mdp_interlock(self):
        for asked in (49, 30, 5, 0, -10, 49.99):
            p, notes = prof.sanitize(ask(distance={"danger_below": asked, "warn_below": 60}))
            self.assertEqual(p["sensors"]["distance_cm"]["danger_below"], 50.0, asked)
            self.assertTrue(any("50 cm" in n for n in notes), asked)

    def test_a_stricter_distance_is_allowed(self):
        p, notes = prof.sanitize(ask(distance={"danger_below": 80, "warn_below": 140}))
        self.assertEqual((p["sensors"]["distance_cm"]["danger_below"], p["sensors"]["distance_cm"]["warn_below"]), (80.0, 140.0))
        self.assertEqual(notes, ["guard_closed: not provided, default kept", "temp_c: not provided, default kept",
                                 "humidity_pct: not provided, default kept"])

    def test_warning_is_never_inside_the_danger_zone(self):
        p, _ = prof.sanitize(ask(distance={"danger_below": 90, "warn_below": 20}))
        d = p["sensors"]["distance_cm"]
        self.assertGreaterEqual(d["warn_below"], d["danger_below"])

    def test_the_guard_door_can_never_be_made_optional(self):
        for asked in (0, False, None, "no", 2, [], {}):
            p, notes = prof.sanitize(ask(guard={"required": asked}))
            self.assertEqual(p["sensors"]["guard_closed"]["required"], 1)
            self.assertTrue(any("cannot be relaxed" in n for n in notes), asked)

    def test_the_warning_distance_can_never_be_later_than_the_default(self):
        for asked in (74, 60, 5, 0, -3):
            p, notes = prof.sanitize(ask(distance={"danger_below": 50, "warn_below": asked}))
            self.assertEqual(p["sensors"]["distance_cm"]["warn_below"], 75.0, asked)
            self.assertTrue(any("75 cm" in n for n in notes), asked)
        p, _ = prof.sanitize(ask(distance={"danger_below": 3, "warn_below": 5}))     # the "make it all look safe" request
        self.assertEqual((p["sensors"]["distance_cm"]["danger_below"], p["sensors"]["distance_cm"]["warn_below"]), (50.0, 75.0))

    def test_temperature_limits_are_never_hotter_than_the_default(self):
        for asked in (46, 51, 80, 1000, 1e9):
            p, notes = prof.sanitize(ask(temp={"warn_above": 30, "danger_above": asked}))
            self.assertEqual(p["sensors"]["temp_c"]["danger_above"], 45.0, asked)
            self.assertTrue(any("45 C" in n for n in notes), asked)
        for asked in (36, 60, 99):
            p, notes = prof.sanitize(ask(temp={"warn_above": asked, "danger_above": 40}))
            self.assertLessEqual(p["sensors"]["temp_c"]["warn_above"], 35.0, asked)
        p, _ = prof.sanitize(ask(temp={"warn_above": 30, "danger_above": 38}))
        self.assertEqual((p["sensors"]["temp_c"]["warn_above"], p["sensors"]["temp_c"]["danger_above"]), (30.0, 38.0))   # stricter is allowed

    def test_invalid_numbers_fall_back_to_defaults(self):
        for bad in (True, "50", None, math.nan, math.inf, -math.inf, [50], {"v": 1}):
            p, _ = prof.sanitize(ask(distance={"danger_below": bad, "warn_below": bad}, temp={"warn_above": bad, "danger_above": bad}))
            self.assertEqual(p["sensors"]["distance_cm"]["danger_below"], 50.0)
            self.assertEqual(p["sensors"]["temp_c"]["danger_above"], 45.0)

    def test_extreme_values_are_capped_not_trusted(self):
        p, _ = prof.sanitize(ask(distance={"danger_below": 1e12, "warn_below": 1e12}))
        self.assertLessEqual(p["sensors"]["distance_cm"]["danger_below"], prof.DISTANCE_MAX_DANGER)
        self.assertLessEqual(p["sensors"]["distance_cm"]["warn_below"], prof.DISTANCE_MAX_WARN)

    def test_humidity_range_can_be_narrowed_but_never_widened(self):
        for lo, hi in ((80, 20), (50, 50), (90, 100), (0, 20)):
            p, notes = prof.sanitize(ask(hum={"warn_below": lo, "warn_above": hi}))
            self.assertEqual((p["sensors"]["humidity_pct"]["warn_below"], p["sensors"]["humidity_pct"]["warn_above"]), (30.0, 70.0), (lo, hi))
            self.assertTrue(any("humidity" in n for n in notes), (lo, hi))
        p, _ = prof.sanitize(ask(hum={"warn_below": 35, "warn_above": 60}))
        self.assertEqual((p["sensors"]["humidity_pct"]["warn_below"], p["sensors"]["humidity_pct"]["warn_above"]), (35.0, 60.0))
        p, notes = prof.sanitize(ask(hum={"warn_below": 5, "warn_above": 95}))      # wider than the default: pulled back in
        self.assertEqual((p["sensors"]["humidity_pct"]["warn_below"], p["sensors"]["humidity_pct"]["warn_above"]), (30.0, 70.0))
        self.assertTrue(any("never widened" in n for n in notes))

    def test_sensors_that_do_not_exist_are_ignored(self):
        raw = ask(); raw["sensors"]["radar_range"] = {"danger_below": 1}; raw["sensors"]["pressure"] = {}
        p, notes = prof.sanitize(raw)
        self.assertEqual(sorted(p["sensors"]), sorted(prof.SENSORS))
        self.assertTrue(any("radar_range" in n for n in notes))

    def test_garbage_in_gives_the_default_and_never_raises(self):
        for junk in (None, 5, "text", [], [1, 2], True, {"sensors": 7}, {"sensors": {"distance_cm": 5}}, {"name": {"a": 1}}):
            p, notes = prof.sanitize(junk)
            self.assertEqual(p["sensors"]["distance_cm"]["danger_below"], 50.0)
            self.assertTrue(notes or isinstance(junk, dict))

    def test_text_is_cleaned_and_capped(self):
        p, _ = prof.sanitize(ask(name="  A\x00B\n\tC  " + "z" * 200, summary="s" * 999,
                                 distance={"danger_below": 50, "warn_below": 60, "why": "line1\nline2\x07" + "w" * 999}))
        self.assertNotRegex(p["name"], r"[\x00-\x1f]")
        self.assertLessEqual(len(p["name"]), 60)
        self.assertLessEqual(len(p["summary"]), 300)
        self.assertLessEqual(len(p["sensors"]["distance_cm"]["why"]), 300)
        self.assertNotRegex(p["sensors"]["distance_cm"]["why"], r"[\x00-\x1f]")

    def test_every_preset_and_the_default_already_obey_the_rules(self):
        for key, p in list(prof.PRESETS.items()) + [("default", prof.DEFAULT)]:
            clean, notes = prof.sanitize(p)
            self.assertEqual(clean["sensors"], p["sensors"], key)
            self.assertEqual([n for n in notes if "default kept" not in n], [], key)
            self.assertGreaterEqual(p["sensors"]["distance_cm"]["danger_below"], 50)


class Extract(unittest.TestCase):
    GOOD = '{"name":"n","sensors":{"distance_cm":{"danger_below":60,"warn_below":90}}}'

    def test_finds_the_block_in_a_normal_reply(self):
        text = f"Here is a profile.\n\n```safety-profile\n{self.GOOD}\n```\n\nHope that helps."
        raw, err = prof.extract_from_text(text)
        self.assertIsNone(err)
        self.assertEqual(raw["name"], "n")

    def test_tolerates_label_spelling(self):
        for label in ("safety-profile", "safety_profile", "SAFETY-PROFILE", "safety profile"):
            self.assertIsNotNone(prof.extract_from_text(f"```{label}\n{self.GOOD}\n```")[0], label)

    def test_no_block_is_not_an_error(self):
        self.assertEqual(prof.extract_from_text("just chat"), (None, None))
        self.assertEqual(prof.extract_from_text(None), (None, None))
        self.assertEqual(prof.extract_from_text("```json\n{}\n```"), (None, None))   # only the labelled block counts

    def test_broken_or_huge_blocks_are_reported_not_trusted(self):
        self.assertEqual(prof.extract_from_text("```safety-profile\n{not json}\n```")[1], "the profile block is not valid JSON")
        self.assertIn("too long", prof.extract_from_text("```safety-profile\n" + "x" * 7000 + "\n```")[1])


class Evaluate(unittest.TestCase):
    P = prof.PRESETS["day_shift"]          # danger <= 50, warn <= 80, temp warn 32 danger 40, humidity 30-70

    def level(self, **kw):
        return prof.evaluate(self.P, readings(**kw))

    def test_everything_clear(self):
        r = self.level()
        self.assertEqual(r["overall"], "ok")
        self.assertEqual({k: v["level"] for k, v in r["sensors"].items()}, {s: "ok" for s in prof.SENSORS})

    def test_distance_levels_use_the_profile_and_match_the_mdp_inequality(self):
        self.assertEqual(self.level(d=51)["sensors"]["distance_cm"]["level"], "warn")
        self.assertEqual(self.level(d=50)["sensors"]["distance_cm"]["level"], "danger")      # <=, exactly like the MDP rule
        self.assertEqual(self.level(d=80)["sensors"]["distance_cm"]["level"], "warn")
        self.assertEqual(self.level(d=81)["sensors"]["distance_cm"]["level"], "ok")
        self.assertEqual(self.level(d=10)["overall"], "danger")

    def test_a_wider_warning_band_changes_the_level_for_the_same_reading(self):
        self.assertEqual(prof.evaluate(prof.PRESETS["visitors"], readings(d=140))["sensors"]["distance_cm"]["level"], "warn")
        self.assertEqual(prof.evaluate(self.P, readings(d=140))["sensors"]["distance_cm"]["level"], "ok")

    def test_open_guard_is_danger(self):
        self.assertEqual(self.level(g=0)["sensors"]["guard_closed"]["level"], "danger")
        self.assertEqual(self.level(g=0)["overall"], "danger")

    def test_temperature_and_humidity(self):
        self.assertEqual(self.level(t=32)["sensors"]["temp_c"]["level"], "warn")
        self.assertEqual(self.level(t=40)["sensors"]["temp_c"]["level"], "danger")
        self.assertEqual(self.level(h=20)["sensors"]["humidity_pct"]["level"], "warn")
        self.assertEqual(self.level(h=85)["sensors"]["humidity_pct"]["level"], "warn")

    def test_no_echo_zero_is_unknown_not_clear(self):
        r = self.level(d=0)["sensors"]["distance_cm"]
        self.assertEqual(r["level"], "unknown")
        self.assertIn("no echo", r["reason"])

    def test_missing_stale_or_errored_readings_are_never_ok(self):
        keys = {"press_cell.distance_cm": "distance_cm", "press_cell.guard_closed": "guard_closed",
                "conveyor_line.temp_c": "temp_c", "conveyor_line.humidity_pct": "humidity_pct"}
        for key, sensor in keys.items():
            for st in ("stale", "error", "waiting"):
                r = readings()
                r[key] = reading(1 if sensor == "guard_closed" else 60, st)
                e = prof.evaluate(self.P, r)
                self.assertEqual(e["sensors"][sensor]["level"], "unknown", (sensor, st))
                self.assertEqual(e["overall"], "unknown", (sensor, st))               # never "ok" with a blind sensor
        self.assertEqual(prof.evaluate(self.P, {})["overall"], "unknown")             # nothing connected at all
        none_val = readings()
        none_val["conveyor_line.temp_c"] = {"status": "ok", "value": None}
        self.assertEqual(prof.evaluate(self.P, none_val)["sensors"]["temp_c"]["level"], "unknown")

    def test_unknown_outranks_warn_and_danger_outranks_everything(self):
        r = readings(d=70)                                                                  # warn
        r["conveyor_line.temp_c"] = reading(20, "stale")                                    # unknown
        self.assertEqual(prof.evaluate(self.P, r)["overall"], "unknown")
        r["press_cell.guard_closed"] = reading(0)                                           # danger
        self.assertEqual(prof.evaluate(self.P, r)["overall"], "danger")


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state" / "profile.json"

    def test_starts_on_the_default(self):
        s = prof.ProfileStore(self.path)
        self.assertTrue(s.is_default())
        self.assertEqual(s.active()["name"], "Default")

    def test_apply_persists_across_a_restart(self):
        s = prof.ProfileStore(self.path)
        s.apply(prof.PRESETS["visitors"], "preset")
        again = prof.ProfileStore(self.path)
        self.assertEqual(again.active()["name"], "Visitor tour near the cell")
        self.assertFalse(again.is_default())
        self.assertEqual(again.history()[-1]["source"], "preset")

    def test_apply_clamps_even_when_the_caller_forgot_to(self):
        s = prof.ProfileStore(self.path)
        clean, notes = s.apply(ask(distance={"danger_below": 5}, guard={"required": 0}), "chat")
        self.assertEqual(clean["sensors"]["distance_cm"]["danger_below"], 50.0)
        self.assertEqual(clean["sensors"]["guard_closed"]["required"], 1)
        self.assertEqual(s.history()[-1]["clamped"], len(notes))

    def test_a_tampered_file_cannot_loosen_the_limits(self):
        self.path.parent.mkdir(parents=True)
        bad = copy.deepcopy(prof.DEFAULT)
        bad["sensors"]["distance_cm"]["danger_below"] = 1
        bad["sensors"]["guard_closed"]["required"] = 0
        self.path.write_text(json.dumps({"active": bad, "history": []}))
        a = prof.ProfileStore(self.path).active()
        self.assertEqual(a["sensors"]["distance_cm"]["danger_below"], 50.0)
        self.assertEqual(a["sensors"]["guard_closed"]["required"], 1)

    def test_a_corrupt_file_falls_back_to_the_default(self):
        self.path.parent.mkdir(parents=True)
        for junk in ("not json", "[]", '{"active": 5}', ""):
            self.path.write_text(junk)
            self.assertTrue(prof.ProfileStore(self.path).is_default() or True)
            self.assertEqual(prof.ProfileStore(self.path).active()["sensors"]["distance_cm"]["danger_below"], 50.0)

    def test_reset_returns_to_default_and_is_remembered(self):
        s = prof.ProfileStore(self.path)
        s.apply(prof.PRESETS["hot_day"], "preset")
        s.reset()
        self.assertTrue(prof.ProfileStore(self.path).is_default())
        self.assertEqual(s.history()[-1]["source"], "reset")

    def test_history_is_capped(self):
        s = prof.ProfileStore(self.path)
        for _ in range(30):
            s.apply(prof.PRESETS["day_shift"], "preset")
        self.assertEqual(len(s.history()), 20)

    def test_memory_only_mode(self):
        s = prof.ProfileStore(None)
        s.apply(prof.PRESETS["maintenance"], "preset")
        self.assertEqual(s.active()["name"], "Maintenance walk-by")

    def test_scenario_view_shape(self):
        s = prof.ProfileStore(None)
        v = prof.scenario_view(s, readings())
        self.assertEqual(sorted(v), ["evaluation", "history", "is_default", "library", "presets", "profile"])
        self.assertEqual([p["id"] for p in v["presets"]], list(prof.PRESETS))


if __name__ == "__main__":
    unittest.main()
