import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("guard_actuation", ROOT / "guard" / "actuation.py")
act = importlib.util.module_from_spec(spec)
sys.modules["guard_actuation"] = act
spec.loader.exec_module(act)


class Actuation(unittest.TestCase):
    def test_allowed_commands_pass(self):
        for inv in ("press_cell.usb_serial.press_stop", "press_cell.usb_serial.press_retract",
                    "press_cell.usb_serial.run_led_on", "press_cell.usb_serial.alarm_beep:300",
                    "press_cell.usb_serial.alarm_beep:1", "press_cell.usb_serial.alarm_beep:500",
                    "press_cell.usb_serial.lcd_status:0", "press_cell.usb_serial.lcd_status:5",
                    "conveyor_line.ble.conveyor_stop", "conveyor_line.ble.andon_red"):
            self.assertEqual(act.validate(inv), (True, ""), inv)

    def test_the_dangerous_commands_are_not_on_the_list(self):
        for inv in ("press_cell.usb_serial.press_set:30", "press_cell.usb_serial.press_set:0",
                    "conveyor_line.ble.conveyor_start", "conveyor_line.ble.set_indicator_color:255,0,0",
                    "cell_wifi.wifi.actuator_set_position:90"):
            ok, why = act.validate(inv)
            self.assertFalse(ok, inv)
        names = " ".join(act.ALLOWED)
        for forbidden in ("press_set", "conveyor_start", "set_indicator_color", "actuator"):
            self.assertNotIn(forbidden, names)

    def test_argument_limits(self):
        for inv in ("press_cell.usb_serial.alarm_beep:0", "press_cell.usb_serial.alarm_beep:501",
                    "press_cell.usb_serial.alarm_beep:99999", "press_cell.usb_serial.lcd_status:6",
                    "press_cell.usb_serial.alarm_beep", "press_cell.usb_serial.alarm_beep:",
                    "press_cell.usb_serial.alarm_beep:-5", "press_cell.usb_serial.alarm_beep:1.5",
                    "press_cell.usb_serial.press_stop:1", "press_cell.usb_serial.press_stop:"):
            self.assertFalse(act.validate(inv)[0], inv)

    def test_wrong_device_adapter_or_shape(self):
        for inv in ("other.usb_serial.press_stop", "press_cell.ble.press_stop", "press_stop", "",
                    "press_cell.usb_serial.press_stop; id", "press_cell.usb_serial.press_stop extra",
                    None, 5, ["press_cell.usb_serial.press_stop"], "../press_cell.usb_serial.press_stop"):
            self.assertFalse(act.validate(inv)[0], repr(inv))

    def test_trailing_newline_and_control_characters_never_pass(self):
        for inv in ("press_cell.usb_serial.press_stop\n", "press_cell.usb_serial.alarm_beep:100\n",
                    "press_cell.usb_serial.alarm_beep:100\r\n", "press_cell.usb_serial.press_stop\x00",
                    "press_cell.usb_serial.alarm_beep:1\n2", "press_cell.usb_serial.alarm_beep:١٠",
                    "press_cell.usb_serial.press_stop\nconveyor_line.ble.conveyor_start"):
            self.assertFalse(act.validate(inv)[0], repr(inv))

    def test_catalog_matches_the_rules(self):
        cat = {c["invocation"]: c for c in act.catalog()}
        self.assertEqual(set(cat), set(act.ALLOWED))
        self.assertEqual(cat["press_cell.usb_serial.alarm_beep"]["arg"], {"min": 1, "max": 500})
        self.assertIsNone(cat["press_cell.usb_serial.press_stop"]["arg"])


import asyncio  # noqa: E402

BLE_ERR = "BleakError: Service Discovery has not been performed yet"


def trail_of(*events, error=None):
    recs = [{"event": e} for e in events]
    if error:
        for r in recs:
            if r["event"] == "action.failed":
                r["error"] = error
    return {"found": True, "records": recs}


class Outcome(unittest.TestCase):
    def test_trail_to_outcome(self):
        cases = [
            (trail_of("lock.acquired", "actuation.dispatched", "action.succeeded", "action.acknowledged", "lock.released"), ("acknowledged", "")),
            (trail_of("lock.acquired", "actuation.dispatched", "action.failed", "lock.released", error=BLE_ERR), ("failed", BLE_ERR)),
            (trail_of("actuation.dispatched", "action.succeeded", "action.unacknowledged"), ("unacknowledged", "")),
            (trail_of("lock.acquired", "actuation.dispatched"), ("pending", "")),
            ({"found": False, "records": []}, ("pending", "")),
            ({}, ("pending", "")), (None, ("pending", "")), ("garbage", ("pending", "")),
            ({"records": ["x", 3, {"no_event": 1}]}, ("pending", "")),
        ]
        for trail, want in cases:
            self.assertEqual(act.outcome_from_trail(trail), want, trail)

    def test_failure_wins_over_ack(self):
        self.assertEqual(act.outcome_from_trail(trail_of("action.acknowledged", "action.failed", error="boom"))[0], "failed")

    def test_retry_only_for_the_link_not_ready_error_and_only_once(self):
        self.assertTrue(act.should_retry("failed", BLE_ERR, 0))
        self.assertTrue(act.should_retry("failed", "bleakerror: SERVICE DISCOVERY HAS NOT BEEN PERFORMED YET", 0))
        self.assertFalse(act.should_retry("failed", BLE_ERR, 1))                       # never a second retry
        self.assertFalse(act.should_retry("failed", "SerialException: device reports readiness", 0))
        self.assertFalse(act.should_retry("unacknowledged", "", 0))                    # the board may have acted
        self.assertFalse(act.should_retry("acknowledged", "", 0))
        self.assertFalse(act.should_retry("denied", BLE_ERR, 0))


class Execute(unittest.TestCase):
    def run_exec(self, script, rate_ok=True, timeout=6.5):
        """script: list of (invoke_result, trail) pairs consumed in order."""
        self.sent, self.sleeps = [], []
        now = [0.0]
        steps = list(script)

        async def invoke(inv):
            self.sent.append(inv)
            res, self.cur = steps.pop(0)
            return res

        async def trail(cid):
            return self.cur

        async def sleep(s):
            self.sleeps.append(s)
            now[0] += s

        return asyncio.run(act.execute("conveyor_line.ble.andon_green", invoke, trail, lambda: rate_ok,
                                       sleep=sleep, clock=lambda: now[0], timeout=timeout))

    OK = trail_of("actuation.dispatched", "action.succeeded", "action.acknowledged")
    BAD = trail_of("actuation.dispatched", "action.failed", error=BLE_ERR)

    def test_first_try_success_needs_no_retry(self):
        (res, outcome, reason), attempts = self.run_exec([({"status": "sent", "correlation_id": "a1"}, self.OK)])
        self.assertEqual((outcome, len(attempts), len(self.sent)), ("acknowledged", 1, 1))

    def test_one_retry_after_the_instant_ble_error_then_success(self):
        (res, outcome, reason), attempts = self.run_exec([
            ({"status": "sent", "correlation_id": "a1"}, self.BAD),
            ({"status": "sent", "correlation_id": "a2"}, self.OK)])
        self.assertEqual(outcome, "acknowledged")
        self.assertEqual([a["outcome"] for a in attempts], ["failed", "acknowledged"])
        self.assertEqual(res["correlation_id"], "a2")
        self.assertEqual(len(self.sent), 2)
        self.assertIn(1.2, self.sleeps)                                                # waited before retrying

    def test_never_more_than_one_retry(self):
        (res, outcome, reason), attempts = self.run_exec([
            ({"status": "sent", "correlation_id": "a1"}, self.BAD),
            ({"status": "sent", "correlation_id": "a2"}, self.BAD),
            ({"status": "sent", "correlation_id": "a3"}, self.OK)])
        self.assertEqual((outcome, len(attempts), len(self.sent)), ("failed", 2, 2))
        self.assertIn("Service Discovery", reason)

    def test_other_failures_are_not_retried(self):
        serial = trail_of("actuation.dispatched", "action.failed", error="SerialException: device reports readiness to read")
        (res, outcome, reason), attempts = self.run_exec([({"status": "sent", "correlation_id": "a1"}, serial)])
        self.assertEqual((outcome, len(self.sent)), ("failed", 1))

    def test_unacknowledged_is_not_retried(self):
        un = trail_of("actuation.dispatched", "action.succeeded", "action.unacknowledged")
        (res, outcome, reason), attempts = self.run_exec([({"status": "sent", "correlation_id": "a1"}, un)])
        self.assertEqual((outcome, len(self.sent)), ("unacknowledged", 1))

    def test_rate_limit_blocks_the_retry(self):
        (res, outcome, reason), attempts = self.run_exec([({"status": "sent", "correlation_id": "a1"}, self.BAD)], rate_ok=False)
        self.assertEqual((outcome, len(attempts), len(self.sent)), ("failed", 1, 1))

    def test_denied_and_held_commands_are_not_polled_or_retried(self):
        for status in ("denied", "pending_approval"):
            (res, outcome, reason), attempts = self.run_exec([({"status": status, "correlation_id": "a1"}, self.BAD)])
            self.assertEqual((outcome, len(self.sent)), (status, 1))

    def test_no_answer_in_time_is_pending_not_success(self):
        (res, outcome, reason), attempts = self.run_exec(
            [({"status": "sent", "correlation_id": "a1"}, trail_of("actuation.dispatched"))], timeout=1.0)
        self.assertEqual(outcome, "pending")

if __name__ == "__main__":
    unittest.main()
