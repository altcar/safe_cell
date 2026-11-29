import faulthandler
import importlib.util
import os
import sys
import threading
import time
import unittest
from pathlib import Path

faulthandler.dump_traceback_later(90, exit=True)   # a hung pseudo-terminal must never block the suite

try:
    import serial
except ImportError:
    serial = None

ROOT = Path(__file__).resolve().parents[1]
if serial:
    spec = importlib.util.spec_from_file_location("serial_probe", ROOT.parent / "hardware" / "tools" / "serial_probe.py")
    probe = importlib.util.module_from_spec(spec)
    sys.modules["serial_probe"] = probe
    spec.loader.exec_module(probe)


class FakeBoard:
    """Pretends to be the UNO firmware on a pseudo-terminal (a test double for the BOARD, not the MDP)."""

    def __init__(self, mode, delay=0.0):
        self.mode, self.delay = mode, delay
        self.master, slave = os.openpty()
        self.slave_name = os.ttyname(slave)
        self._slave = slave
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _say(self, text):
        os.write(self.master, (text + "\r\n").encode())

    def _run(self):
        buf = b""
        os.set_blocking(self.master, False)
        while not self._stop:
            try:
                buf += os.read(self.master, 256)
            except (BlockingIOError, OSError):
                time.sleep(0.005)
                continue
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                cmd = raw.decode().strip()
                if cmd not in ("distance_cm", "guard_closed") or self.mode == "silent":
                    continue          # "silent": the port is open and drained, but the board says nothing
                time.sleep(self.delay)
                if self.mode == "plain":
                    self._say(f"telemetry:{cmd}:42")
                elif self.mode == "json":
                    self._say('{"type":"telemetry","name":"%s","value":42}' % cmd)
                # mode "ack_only": no reading at all
                self._say(f"ACK: {cmd}")

    def close(self):
        self._stop = True
        self.thread.join(timeout=1)
        os.close(self.master)
        os.close(self._slave)


@unittest.skipIf(serial is None, "pyserial not installed")
class ProbeTests(unittest.TestCase):
    def run_probe(self, mode, delay=0.0, wait=1.0):
        board = FakeBoard(mode, delay)
        self.addCleanup(board.close)
        ser = serial.Serial(board.slave_name, 38400, timeout=0.05)
        self.addCleanup(ser.close)
        return probe.probe(ser, "distance_cm", wait=wait)

    def test_classify(self):
        c = probe.classify
        self.assertEqual(c("telemetry:distance_cm:42"), "plain-telemetry")
        self.assertEqual(c('{"type":"telemetry","name":"x","value":1}'), "json-telemetry")
        self.assertEqual(c('{"type":"event","event":"estop","value":1,"seq":3}'), "json-event")
        self.assertEqual(c("ACK: distance_cm"), "ack")
        self.assertEqual(c("DEVICE_ID:press_cell"), "device-id")
        self.assertEqual(c("{broken json"), "other")
        self.assertEqual(c("hello"), "other")

    def test_fast_plain_text_is_ok(self):
        r = self.run_probe("plain")
        self.assertEqual(r["first_reading"][1], "plain-telemetry")
        self.assertLess(r["first_reading"][0], 0.5)
        self.assertIsNotNone(r["ack_s"])
        self.assertEqual(probe.verdict(r), [])

    def test_json_telemetry_is_flagged(self):
        r = self.run_probe("json")
        self.assertEqual(r["first_reading"][1], "json-telemetry")
        problems = probe.verdict(r)
        self.assertTrue(any("JSON" in p and "TELEMETRY_JSON 0" in p for p in problems), problems)

    def test_ack_without_a_reading_is_flagged(self):
        r = self.run_probe("ack_only", wait=0.6)
        self.assertIsNone(r["first_reading"])
        self.assertIsNotNone(r["ack_s"])
        self.assertTrue(any("NO reading" in p and "ACK did arrive" in p for p in probe.verdict(r)))

    def test_slow_reply_is_measured(self):
        r = self.run_probe("plain", delay=0.4, wait=1.5)
        self.assertGreaterEqual(r["first_reading"][0], 0.35)
        self.assertLess(r["first_reading"][0], 1.0)

    def test_silent_board_reports_nothing_received(self):
        board = FakeBoard("silent")
        self.addCleanup(board.close)
        ser = serial.Serial(board.slave_name, 38400, timeout=0.05)
        self.addCleanup(ser.close)
        r = probe.probe(ser, "guard_closed", wait=0.4)
        self.assertEqual(r["lines"], [])
        self.assertTrue(any("NO reading" in p for p in probe.verdict(r)))
        self.assertTrue(any("no ACK" in p for p in probe.verdict(r)))


@unittest.skipIf(serial is None, "pyserial not installed")
class PortHelpTests(unittest.TestCase):
    def run_cli(self, *args):
        import subprocess
        return subprocess.run([sys.executable, str(ROOT.parent / "hardware" / "tools" / "serial_probe.py"), *args],
                              capture_output=True, text=True, timeout=30)

    def test_missing_port_is_explained_not_a_traceback(self):
        r = self.run_cli("--port", "/dev/ttyACM0-does-not-exist")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("does not exist on this computer", r.stderr)
        self.assertIn("cu.usbmodem", r.stderr)           # the Mac naming hint
        self.assertIn("Candidates on this computer", r.stderr)

    def test_auto_with_no_board_says_so(self):
        if probe.candidate_ports():
            self.skipTest("a board is plugged into this computer")
        r = self.run_cli("--port", "auto")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("No board found on this computer", r.stderr)

    def test_candidate_ports_only_returns_existing_paths(self):
        for p in probe.candidate_ports():
            self.assertTrue(os.path.exists(p))


if __name__ == "__main__":
    unittest.main()
