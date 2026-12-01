import copy
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("console_signals", ROOT / "audit_viewer" / "signals.py")
sg = importlib.util.module_from_spec(spec)
sys.modules["console_signals"] = sg
spec.loader.exec_module(sg)
spec2 = importlib.util.spec_from_file_location("guard_actuation_x", ROOT / "guard" / "actuation.py")
act = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(act)


def names(cmds):
    return [(c["kind"], c["invocation"].split(".")[-1].split(":")[0]) for c in cmds]


def feed(s, level, now, ok=True):
    """tick and report every command as delivered."""
    cmds = s.tick(level, now)
    for c in cmds:
        s.record(c, ok, "acknowledged" if ok else "boom", now)
    return cmds


class Config(unittest.TestCase):
    def test_the_shipped_file_is_valid_and_equals_the_defaults(self):
        raw = json.loads((ROOT / "config" / "signals.json").read_text())
        cfg, notes = sg.validate_config(raw)
        self.assertEqual(notes, [])
        self.assertEqual(cfg, sg.DEFAULT)

    def test_defaults_match_what_was_asked_for(self):
        lv = sg.DEFAULT["levels"]
        self.assertEqual((lv["ok"]["light"], lv["warn"]["light"], lv["danger"]["light"]), ("green", "yellow", "red"))
        self.assertEqual(lv["danger"]["beep_every_s"], 2)
        self.assertEqual(sg.DEFAULT["press"]["angle"], 90)

    def test_garbage_gives_defaults_and_never_raises(self):
        for junk in (None, 5, "x", [], [1], {"levels": 5}, {"levels": {"ok": 7}}, {"press": "no"}, {"mode": {"a": 1}}):
            cfg, notes = sg.validate_config(junk)
            self.assertEqual(cfg["levels"]["danger"]["light"], "red")

    def test_danger_must_stay_red_and_calm_levels_cannot_be_green(self):
        cfg, notes = sg.validate_config({"levels": {"danger": {"light": "green"}, "warn": {"light": "green"}, "unknown": {"light": "green"}}})
        self.assertEqual((cfg["levels"]["danger"]["light"], cfg["levels"]["warn"]["light"], cfg["levels"]["unknown"]["light"]),
                         ("red", "yellow", "red"))
        self.assertEqual(len(notes), 3)
        cfg, _ = sg.validate_config({"levels": {"warn": {"light": "red"}, "ok": {"light": "none"}}})
        self.assertEqual((cfg["levels"]["warn"]["light"], cfg["levels"]["ok"]["light"]), ("red", "none"))

    def test_buzzer_is_never_faster_than_every_2_seconds_and_lengths_are_clamped(self):
        cfg, notes = sg.validate_config({"levels": {"danger": {"beep_every_s": 0.5, "beep_ms": 9999, "change_beep_ms": -4}}})
        d = cfg["levels"]["danger"]
        self.assertEqual((d["beep_every_s"], d["beep_ms"], d["change_beep_ms"]), (2, 500, 0))
        cfg, _ = sg.validate_config({"levels": {"danger": {"beep_every_s": 0}}})
        self.assertEqual(cfg["levels"]["danger"]["beep_every_s"], 0)
        cfg, notes = sg.validate_config({"levels": {"danger": {"beep_every_s": "fast", "beep_ms": True}}})
        self.assertEqual(cfg["levels"]["danger"]["beep_every_s"], 2)
        self.assertTrue(notes)

    def test_numbers_modes_and_press(self):
        cfg, notes = sg.validate_config({"calm_s": 9999, "refresh_s": 1, "retry_s": "x", "mode": "yolo", "press": {"angle": 500, "enabled": "yes"}})
        self.assertEqual((cfg["calm_s"], cfg["refresh_s"], cfg["retry_s"], cfg["mode"]), (120, 15, 10, "live"))
        self.assertEqual((cfg["press"]["angle"], cfg["press"]["enabled"]), (120, True))
        self.assertGreaterEqual(len(notes), 4)
        cfg, _ = sg.validate_config({"mode": "dry_run", "press": {"angle": 60, "enabled": False}})
        self.assertEqual((cfg["mode"], cfg["press"]["angle"], cfg["press"]["enabled"]), ("dry_run", 60, False))

    def test_unknown_keys_are_reported_but_underscore_comments_are_free(self):
        cfg, notes = sg.validate_config({"_x": 1, "colour": "blue"})
        self.assertEqual(len(notes), 1)
        self.assertIn("colour", notes[0])


class Timeline(unittest.TestCase):
    def setUp(self):
        self.s = sg.Signaler(copy.deepcopy(sg.DEFAULT))

    def test_start_safe_sets_green_and_lamp_without_a_change_beep(self):
        c = feed(self.s, "ok", 100)
        self.assertEqual(names(c), [("light", "andon_green"), ("press_led", "run_led_on")])
        self.assertEqual(self.s.status()["level"], "ok")

    def test_steady_state_sends_nothing_until_the_refresh(self):
        feed(self.s, "ok", 100)
        for t in range(101, 159):
            self.assertEqual(feed(self.s, "ok", t), [], t)
        self.assertEqual(names(feed(self.s, "ok", 160)), [("light", "andon_green"), ("press_led", "run_led_on")])

    def test_ok_to_warn_goes_yellow_with_one_beep(self):
        feed(self.s, "ok", 100)
        c = feed(self.s, "warn", 101)
        self.assertEqual(names(c), [("beep", "alarm_beep"), ("light", "andon_yellow"), ("press_led", "run_led_off")])
        self.assertTrue(c[0]["invocation"].endswith(":250"))
        self.assertEqual(feed(self.s, "warn", 102), [])                     # no repeating beep in warning

    def test_danger_is_red_beeps_at_once_then_every_two_seconds(self):
        feed(self.s, "ok", 100)
        c = feed(self.s, "danger", 101)
        self.assertEqual(names(c), [("beep", "alarm_beep"), ("light", "andon_red"), ("press_led", "run_led_off")])
        self.assertTrue(c[0]["invocation"].endswith(":500"))
        beeps = [t for t in range(102, 114) if any(k == "beep" for k, _ in names(feed(self.s, "danger", t)))]
        self.assertEqual(beeps, [103, 105, 107, 109, 111, 113])             # exactly every 2 s, no more, no less
        self.assertTrue(feed(self.s, "danger", 114) == [])

    def test_worse_is_immediate_better_waits_for_calm(self):
        feed(self.s, "ok", 100)
        feed(self.s, "danger", 101)
        for t in range(102, 107):                                            # sensors say ok, but the signal holds red for calm_s
            feed(self.s, "ok", t)
            self.assertEqual(self.s.status()["level"], "danger", t)
        feed(self.s, "ok", 107)                                              # 5 s of calm since t=102
        self.assertEqual(self.s.status()["level"], "ok")
        self.assertEqual(self.s.status()["light"], "green")

    def test_a_flicker_back_to_danger_resets_the_calm_timer(self):
        feed(self.s, "ok", 100)
        feed(self.s, "danger", 101)
        feed(self.s, "ok", 102); feed(self.s, "ok", 104)
        feed(self.s, "danger", 105)                                          # still dangerous: timer cancelled
        feed(self.s, "ok", 106)
        feed(self.s, "ok", 110)
        self.assertEqual(self.s.status()["level"], "danger")
        feed(self.s, "ok", 111)
        self.assertEqual(self.s.status()["level"], "ok")

    def test_improving_beeps_once_on_the_change(self):
        feed(self.s, "warn", 100)
        for t in range(101, 106):
            feed(self.s, "ok", t)
        c = feed(self.s, "ok", 106)
        self.assertEqual(names(c)[0], ("beep", "alarm_beep"))
        self.assertTrue(c[0]["invocation"].endswith(":100"))
        self.assertIn(("light", "andon_green"), names(c))

    def test_no_data_is_never_green(self):
        c = feed(self.s, "unknown", 100)
        self.assertEqual(names(c), [("light", "andon_red"), ("press_led", "run_led_off")])
        self.assertEqual(feed(self.s, "unknown", 102), [])                  # unknown does not nag with a buzzer
        self.assertEqual(self.s.status()["light"], "red")

    def test_garbage_level_is_treated_as_unknown(self):
        self.assertEqual(names(feed(self.s, "banana", 100))[0], ("light", "andon_red"))

    def test_starting_in_danger_beeps_straight_away(self):
        c = feed(self.s, "danger", 100)
        self.assertIn(("beep", "alarm_beep"), names(c))

    def test_failed_light_is_retried_after_retry_s_and_not_every_second(self):
        sent = []
        for t in range(100, 125):
            c = feed(self.s, "ok", t, ok=False)
            sent += [t for k, _ in names(c) if k == "light"]
        self.assertEqual(sent, [100, 110, 120])
        c = feed(self.s, "ok", 125, ok=True)                                 # recovered: confirmed, then quiet
        self.assertEqual(feed(self.s, "ok", 126), [])

    def test_a_command_in_flight_is_not_sent_twice(self):
        c1 = self.s.tick("ok", 100)
        c2 = self.s.tick("ok", 101)                                          # nobody called record(): still in flight
        self.assertEqual(len(c1), 2)
        self.assertEqual(c2, [])

    def test_mode_off_does_nothing_and_set_config_resends(self):
        off = copy.deepcopy(sg.DEFAULT); off["mode"] = "off"
        s = sg.Signaler(off)
        self.assertEqual(s.tick("danger", 100), [])
        s2 = sg.Signaler(copy.deepcopy(sg.DEFAULT))
        feed(s2, "ok", 100)
        s2.set_config(copy.deepcopy(sg.DEFAULT), [])
        self.assertEqual(names(feed(s2, "ok", 101)), [("light", "andon_green"), ("press_led", "run_led_on")])

    def test_level_changes_are_reported_once(self):
        feed(self.s, "ok", 100); feed(self.s, "warn", 101)
        self.assertEqual([(a, b) for a, b, _ in self.s.pop_changes()], [(None, "ok"), ("ok", "warn")])
        self.assertEqual(self.s.pop_changes(), [])

    def test_custom_settings_are_honoured(self):
        cfg, _ = sg.validate_config({"levels": {"danger": {"beep_every_s": 4, "beep_ms": 50}}, "calm_s": 0})
        s = sg.Signaler(cfg)
        feed(s, "ok", 100); feed(s, "danger", 101)
        beeps = [t for t in range(102, 114) if any(k == "beep" for k, _ in names(feed(s, "danger", t)))]
        self.assertEqual(beeps, [105, 109, 113])
        feed(s, "ok", 114)
        self.assertEqual(s.status()["level"], "ok")                          # calm_s 0: immediate


class PressGate(unittest.TestCase):
    def test_only_offered_when_safe_now_and_shown_safe(self):
        s = sg.Signaler(copy.deepcopy(sg.DEFAULT))
        inv = "press_cell.usb_serial.press_set:90"
        self.assertFalse(s.press_gate(inv)[0])                               # nothing known yet
        feed(s, "ok", 100)
        self.assertEqual(s.press_gate(inv), (True, ""))
        self.assertTrue(s.status()["press"]["available"])
        feed(s, "warn", 101)
        self.assertFalse(s.press_gate(inv)[0])
        feed(s, "ok", 102)                                                   # sensors ok again but the signal has not calmed
        self.assertFalse(s.press_gate(inv)[0])
        self.assertFalse(s.status()["press"]["available"])

    def test_only_the_configured_angle_and_only_if_enabled(self):
        s = sg.Signaler(copy.deepcopy(sg.DEFAULT)); feed(s, "ok", 100)
        for bad in ("press_cell.usb_serial.press_set:91", "press_cell.usb_serial.press_set:120", "press_cell.usb_serial.press_set:0",
                    "press_cell.usb_serial.press_stop", "conveyor_line.ble.conveyor_start"):
            self.assertFalse(s.press_gate(bad)[0], bad)
        cfg, _ = sg.validate_config({"press": {"enabled": False}})
        s.set_config(cfg, [])
        self.assertIn("switched off", s.press_gate("press_cell.usb_serial.press_set:90")[1])
        cfg, _ = sg.validate_config({"mode": "off"})
        s.set_config(cfg, [])
        self.assertFalse(s.press_gate("press_cell.usb_serial.press_set:90")[0])


class Runner(unittest.TestCase):
    def make(self, levels, send=None, cfg=None):
        self.sent, self.events = [], []
        it = iter(levels)
        self.cur = ["ok"]

        def get():
            try:
                self.cur[0] = next(it)
            except StopIteration:
                pass
            return self.cur[0]

        def default_send(inv):
            self.sent.append(inv)
            return True, "acknowledged"
        sig = sg.Signaler(cfg or copy.deepcopy(sg.DEFAULT), clock=time.time)
        return sg.SignalRunner(sig, get, send or default_send, lambda *a: self.events.append(a), None, interval=0.01), sig

    def drain(self, r):
        r._ble.shutdown(wait=True); r._serial.shutdown(wait=True)

    def test_sends_commands_and_records_events(self):
        r, sig = self.make(["ok", "danger"])
        r.run_once(); r.run_once()
        self.drain(r)
        self.assertIn("conveyor_line.ble.andon_green", self.sent)
        self.assertIn("conveyor_line.ble.andon_red", self.sent)
        self.assertTrue(any(i.startswith("press_cell.usb_serial.alarm_beep:") for i in self.sent))
        self.assertEqual([e[2] for e in self.events if e[1] == "level"], ["start -> ok", "ok -> danger"])
        self.assertTrue(all(e["ok"] for e in sig.status()["log"]))

    def test_dry_run_sends_nothing(self):
        cfg, _ = sg.validate_config({"mode": "dry_run"})
        r, sig = self.make(["danger"], cfg=cfg)
        r.run_once(); self.drain(r)
        self.assertEqual(self.sent, [])
        self.assertTrue(sig.status()["log"][0]["detail"].startswith("dry run"))

    def test_a_crashing_sender_does_not_stop_anything(self):
        def boom(inv):
            raise OSError("guard down")
        r, sig = self.make(["danger", "danger"], send=boom)
        r.run_once(); r.run_once(); self.drain(r)
        self.assertTrue(sig.status()["log"])
        self.assertFalse(any(e["ok"] for e in sig.status()["log"]))
        self.assertFalse(sig.status()["light_confirmed"])

    def test_a_failing_level_source_means_unknown(self):
        sent = []
        sig = sg.Signaler(copy.deepcopy(sg.DEFAULT))
        r = sg.SignalRunner(sig, lambda: 1 / 0, lambda i: (sent.append(i) or (True, "ok")), lambda *a: None, None)
        r.run_once(); self.drain(r)
        self.assertEqual(sig.status()["level"], "unknown")
        self.assertIn("conveyor_line.ble.andon_red", sent)

    def test_a_slow_light_does_not_block_the_buzzer_and_beeps_never_pile_up(self):
        import threading
        gate = threading.Event()

        def send(inv):
            if "andon" in inv:
                gate.wait(2)                                                # Bluetooth is slow
            self.sent.append(inv)
            return True, "acknowledged"
        r, sig = self.make(["danger"] * 5, send=send)
        r.run_once()
        t0 = time.time()
        while not any("alarm_beep" in i for i in self.sent) and time.time() - t0 < 1:
            time.sleep(0.01)
        self.assertTrue(any("alarm_beep" in i for i in self.sent))          # beep went out while the light was still pending
        self.assertFalse(any("andon" in i for i in self.sent))
        gate.set(); self.drain(r)

    def test_settings_file_hot_reload_keeps_last_good_on_a_bad_edit(self):
        d = Path(tempfile.mkdtemp()); f = d / "signals.json"
        f.write_text(json.dumps({"mode": "dry_run"}))
        sig = sg.Signaler()
        r = sg.SignalRunner(sig, lambda: "ok", lambda i: (True, "ok"), lambda *a: None, f)
        self.assertEqual(sig.cfg["mode"], "dry_run")
        time.sleep(0.02); f.write_text("{ not json"); import os; os.utime(f, (time.time() + 5, time.time() + 5))
        r.reload_config()
        self.assertEqual(sig.cfg["mode"], "dry_run")                        # last good settings kept
        self.assertIn("keeping the last good", sig.status()["settings_error"])
        f.write_text(json.dumps({"mode": "live", "levels": {"danger": {"light": "green"}}})); os.utime(f, (time.time() + 9, time.time() + 9))
        r.reload_config()
        self.assertEqual(sig.cfg["mode"], "live")
        self.assertEqual(sig.cfg["levels"]["danger"]["light"], "red")       # unsafe edit corrected
        self.assertIsNone(sig.status()["settings_error"])
        self.assertTrue(sig.status()["settings_notes"])
        r.stop()

    def test_missing_file_uses_defaults(self):
        sig = sg.Signaler()
        sg.SignalRunner(sig, lambda: "ok", lambda i: (True, "ok"), lambda *a: None, Path(tempfile.mkdtemp()) / "none.json")
        self.assertEqual(sig.cfg, sg.DEFAULT)
        self.assertTrue(sig.notes)


class GuardRules(unittest.TestCase):
    def test_the_signaler_can_only_drive_lights_buzzer_and_lamp(self):
        ok = ["conveyor_line.ble.andon_green", "conveyor_line.ble.andon_yellow", "conveyor_line.ble.andon_red",
              "press_cell.usb_serial.alarm_beep:300", "press_cell.usb_serial.run_led_on", "press_cell.usb_serial.run_led_off"]
        for inv in ok:
            self.assertEqual(act.validate(inv, "signaler"), (True, ""), inv)
        for inv in ("press_cell.usb_serial.press_stop", "press_cell.usb_serial.press_retract", "press_cell.usb_serial.lcd_status:3",
                    "conveyor_line.ble.conveyor_stop", "conveyor_line.ble.set_indicator_off", "press_cell.usb_serial.press_set:90",
                    "conveyor_line.ble.conveyor_start", "press_cell.usb_serial.alarm_beep:501"):
            self.assertFalse(act.validate(inv, "signaler")[0], inv)

    def test_press_set_is_for_the_console_only_and_still_bounded(self):
        self.assertEqual(act.validate("press_cell.usb_serial.press_set:90", "console"), (True, ""))
        self.assertFalse(act.validate("press_cell.usb_serial.press_set:121", "console")[0])
        self.assertFalse(act.validate("press_cell.usb_serial.press_set:-1", "console")[0])
        self.assertFalse(act.validate("press_cell.usb_serial.press_set", "console")[0])
        for who in (None, "signaler", "backend-claude", "backend-qwen", "claude-mcp", "x"):
            self.assertFalse(act.validate("press_cell.usb_serial.press_set:90", who)[0], who)
        self.assertNotIn("press_set", " ".join(act.ALLOWED))                 # never in the generic list the AI sees
        self.assertNotIn("press_set", " ".join(c["invocation"] for c in act.catalog()))

    def test_other_clients_keep_the_old_rules(self):
        self.assertEqual(act.validate("press_cell.usb_serial.press_stop", "console"), (True, ""))
        self.assertEqual(act.validate("press_cell.usb_serial.press_stop"), (True, ""))


if __name__ == "__main__":
    unittest.main()
