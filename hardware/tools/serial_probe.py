#!/usr/bin/env python3
"""Probe a board over USB serial: how fast does it answer, and in what format?

Settles two questions with data instead of guesses:
  1. LATENCY: how many milliseconds from sending a request to the first reading
     and to the ACK? (The MDP waits about 5 s for a reading.)
  2. FORMAT: is each reply plain text `telemetry:<name>:<value>` (the format the
     MDP docs show) or JSON `{"type":"telemetry",...}` (not documented)?

Run it with the board plugged into THIS computer and NOT connected to the station
(only one program can hold the serial port; if the MDP or a serial monitor has it,
you get "multiple access" errors).

    python3 serial_probe.py --port auto                               # pick the one board plugged into this computer
    python3 serial_probe.py --port /dev/ttyACM0                       # Linux name; on a Mac it looks like /dev/cu.usbmodem1101
    python3 serial_probe.py --port /dev/ttyACM0                       # UNO: distance_cm, guard_closed
    python3 serial_probe.py --port /dev/ttyACM0 --listen 5            # also record unsolicited output
    python3 serial_probe.py --port /dev/ttyACM0 --commands distance_cm --repeat 10

Exit code 0 = every reading arrived in the documented plain-text format within the
limit; 1 = a problem was found (details printed).
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
import time

try:
    import serial
except ImportError:  # pragma: no cover
    sys.exit("pyserial is required: pip install pyserial   (or run inside the hardware Docker image)")

MDP_WAIT_S = 5.0
PORT_GLOBS = ("/dev/cu.usbmodem*", "/dev/cu.usbserial*", "/dev/cu.wchusbserial*", "/dev/ttyACM*", "/dev/ttyUSB*")


def candidate_ports() -> list[str]:
    """Serial ports on THIS computer that look like an Arduino or ESP32 board."""
    found: list[str] = []
    for pattern in PORT_GLOBS:
        found += sorted(glob.glob(pattern))
    return found


def open_port(port: str, baud: int):
    """Open the port, or exit with a plain explanation instead of a traceback."""
    ports = candidate_ports()
    if port == "auto":
        if len(ports) != 1:
            sys.exit(("No board found on this computer." if not ports else
                      "More than one board found, pick one with --port: " + ", ".join(ports))
                     + "\nThe board must be plugged into THIS computer (not the station) and not in use by another program.")
        port = ports[0]
        print(f"auto-selected {port}")
    try:
        return serial.Serial(port, baud, timeout=0.05)
    except (serial.SerialException, OSError) as exc:
        lines = [f"Could not open {port}: {exc}", ""]
        if not __import__("os").path.exists(port):
            lines.append("That port does not exist on this computer. Port names differ by system: Linux (and the station) use "
                         "/dev/ttyACM0 or /dev/ttyUSB0, a Mac uses /dev/cu.usbmodem... or /dev/cu.usbserial....")
        else:
            lines.append("The port exists but is busy: another program (a serial monitor, the MDP, an IDE) has it open. Close it first.")
        lines.append("Candidates on this computer: " + (", ".join(ports) if ports else "none (is the board plugged into THIS computer? "
                                                                                     "A board connected to the station cannot be probed from here.)"))
        sys.exit("\n".join(lines))


def classify(line: str) -> str:
    """plain-telemetry | json-telemetry | json-event | ack | device-id | other"""
    if line.startswith("telemetry:"):
        return "plain-telemetry"
    if line.startswith("ACK:"):
        return "ack"
    if line.startswith("DEVICE_ID:"):
        return "device-id"
    if line.startswith("{"):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return "other"
        return {"telemetry": "json-telemetry", "event": "json-event"}.get(obj.get("type"), "other")
    return "other"


def read_lines(ser, until: float, stop=None):
    """Yield (t_received, text) until the deadline or until stop(text) is true."""
    buf = b""
    while time.monotonic() < until:
        chunk = ser.read(256)
        now = time.monotonic()
        if chunk:
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                text = raw.decode("utf-8", errors="replace").strip()
                if text:
                    yield now, text
                    if stop and stop(text):
                        return


def probe(ser, command: str, wait: float = MDP_WAIT_S) -> dict:
    ser.reset_input_buffer()
    t0 = time.monotonic()
    ser.write((command + "\n").encode())
    ser.flush()
    seen, first_reading, ack_at = [], None, None
    for t, text in read_lines(ser, t0 + wait, stop=lambda s: s.startswith("ACK:")):
        kind = classify(text)
        seen.append((round((t - t0) * 1000), kind, text))
        if kind in ("plain-telemetry", "json-telemetry") and first_reading is None:
            first_reading = (t - t0, kind, text)
        if kind == "ack":
            ack_at = t - t0
    return {"command": command, "lines": seen, "first_reading": first_reading, "ack_s": ack_at}


def verdict(r: dict) -> list[str]:
    problems = []
    fr = r["first_reading"]
    if fr is None:
        problems.append(f"{r['command']}: NO reading arrived within {MDP_WAIT_S:.0f} s"
                        + (" (an ACK did arrive: the board answered but sent no value)" if r["ack_s"] is not None else ""))
    else:
        secs, kind, _ = fr
        if kind == "json-telemetry":
            problems.append(f"{r['command']}: reading arrived as JSON. The MDP docs show only plain text "
                            "telemetry:<name>:<value>; flash with TELEMETRY_JSON 0")
        if secs > MDP_WAIT_S * 0.5:
            problems.append(f"{r['command']}: reading took {secs:.2f} s (more than half of the MDP's ~{MDP_WAIT_S:.0f} s window)")
    if r["ack_s"] is None:
        problems.append(f"{r['command']}: no ACK arrived")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=38400)
    ap.add_argument("--commands", nargs="+", default=["distance_cm", "guard_closed"])
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--listen", type=float, default=0, help="seconds to just listen first (unsolicited output)")
    ap.add_argument("--boot-wait", type=float, default=2.5, help="seconds to wait after opening (UNO resets on open)")
    a = ap.parse_args()

    ser = open_port(a.port, a.baud)
    print(f"opened {a.port} at {a.baud}; waiting {a.boot_wait}s for the board to boot...")
    boot = list(read_lines(ser, time.monotonic() + a.boot_wait))
    for _, text in boot:
        print(f"  boot : [{classify(text)}] {text}")

    if a.listen:
        print(f"\nlistening {a.listen}s for unsolicited lines...")
        t0 = time.monotonic()
        kinds: dict[str, int] = {}
        for t, text in read_lines(ser, t0 + a.listen):
            k = classify(text)
            kinds[k] = kinds.get(k, 0) + 1
            if sum(kinds.values()) <= 6:
                print(f"  {t - t0:5.2f}s [{k}] {text}")
        print("  summary:", kinds or "nothing received")

    problems, stats = [], {}
    for cmd in a.commands:
        print(f"\n== {cmd} x{a.repeat}")
        lat = []
        for i in range(a.repeat):
            r = probe(ser, cmd)
            for ms, kind, text in r["lines"]:
                print(f"  #{i + 1} +{ms:5d} ms [{kind}] {text}")
            if not r["lines"]:
                print(f"  #{i + 1} (nothing received in {MDP_WAIT_S:.0f} s)")
            problems += verdict(r)
            if r["first_reading"]:
                lat.append(r["first_reading"][0] * 1000)
            time.sleep(0.3)
        if lat:
            stats[cmd] = (min(lat), sum(lat) / len(lat), max(lat))
    print("\n== latency to first reading (ms): min / avg / max")
    for cmd, (lo, av, hi) in stats.items():
        print(f"  {cmd:14} {lo:7.0f} / {av:7.0f} / {hi:7.0f}   (MDP waits ~{MDP_WAIT_S * 1000:.0f})")
    print("\n== verdict")
    for p in sorted(set(problems)) or ["OK: readings arrive quickly, in the documented plain-text format"]:
        print("  -", p)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
