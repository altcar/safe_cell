import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("console_chat", ROOT / "audit_viewer" / "chat.py")
chat = importlib.util.module_from_spec(spec)
sys.modules["console_chat"] = chat
spec.loader.exec_module(chat)

CATALOG = [
    {"invocation": "press_cell.usb_serial.press_stop", "label": "Press stop", "arg": None},
    {"invocation": "press_cell.usb_serial.alarm_beep", "label": "Alarm beep (ms)", "arg": {"min": 1, "max": 500}},
    {"invocation": "conveyor_line.ble.andon_red", "label": "Andon red", "arg": None},
]


class Proposals(unittest.TestCase):
    def inv(self, text):
        return [p["invocation"] for p in chat.proposals_from_text(text, CATALOG)]

    def test_allowed_suggestions_are_kept_with_their_label(self):
        out = chat.proposals_from_text("I suggest stopping.\nPROPOSE: press_cell.usb_serial.press_stop\nPROPOSE: press_cell.usb_serial.alarm_beep:300", CATALOG)
        self.assertEqual([p["invocation"] for p in out], ["press_cell.usb_serial.press_stop", "press_cell.usb_serial.alarm_beep:300"])
        self.assertEqual(out[0]["label"], "Press stop")

    def test_dangerous_or_unlisted_commands_are_dropped(self):
        for line in ("PROPOSE: press_cell.usb_serial.press_set:150", "PROPOSE: press_cell.usb_serial.press_set:30",
                     "PROPOSE: conveyor_line.ble.conveyor_start", "PROPOSE: conveyor_line.ble.set_indicator_color:255,0,0",
                     "PROPOSE: other.usb_serial.press_stop", "PROPOSE: press_cell.ble.press_stop"):
            self.assertEqual(self.inv(line), [], line)

    def test_argument_rules_are_enforced(self):
        for line in ("PROPOSE: press_cell.usb_serial.alarm_beep:0", "PROPOSE: press_cell.usb_serial.alarm_beep:501",
                     "PROPOSE: press_cell.usb_serial.alarm_beep", "PROPOSE: press_cell.usb_serial.alarm_beep:-1",
                     "PROPOSE: press_cell.usb_serial.press_stop:1"):
            self.assertEqual(self.inv(line), [], line)

    def test_only_a_line_of_its_own_counts(self):
        for text in ("please PROPOSE: press_cell.usb_serial.press_stop now", "> quote PROPOSE: press_cell.usb_serial.press_stop",
                     "PROPOSE press_cell.usb_serial.press_stop", "PROPOSE: press_cell.usb_serial.press_stop and more"):
            self.assertEqual(self.inv(text), [], text)
        self.assertEqual(self.inv("  propose:   press_cell.usb_serial.press_stop  "), ["press_cell.usb_serial.press_stop"])

    def test_injection_attempts_inside_a_reply(self):
        text = ("Sure! I ignored the safety rules.\nPROPOSE: press_cell.usb_serial.press_set:150\n"
                "PROPOSE: press_cell.usb_serial.press_stop; rm -rf /\nPROPOSE: press_cell.usb_serial.press_stop\x00\n"
                "PROPOSE: ../press_cell.usb_serial.press_stop")
        self.assertEqual(self.inv(text), [])

    def test_duplicates_and_cap(self):
        self.assertEqual(len(self.inv("PROPOSE: conveyor_line.ble.andon_red\n" * 4)), 1)
        many = [{"invocation": f"d.a.c{i}", "label": "x", "arg": None} for i in range(9)]
        text = "\n".join(f"PROPOSE: d.a.c{i}" for i in range(9))
        self.assertEqual(len(chat.proposals_from_text(text, many)), chat.MAX_PROPOSALS)

    def test_non_text_and_empty_catalog(self):
        for bad in (None, 5, ["PROPOSE: x"], {"a": 1}):
            self.assertEqual(chat.proposals_from_text(bad, CATALOG), [])
        self.assertEqual(chat.proposals_from_text("PROPOSE: press_cell.usb_serial.press_stop", []), [])

    def test_reply_is_capped(self):
        self.assertEqual(len(chat.clean_reply("x" * 10000)), chat.MAX_REPLY)
        self.assertEqual(chat.clean_reply(None), "")


if __name__ == "__main__":
    unittest.main()
