#!/usr/bin/env python3
"""Local mock MDP serial client for testing cell_uno over USB serial."""

import argparse
import sys
import threading
import time

import serial


def read_until_match(ser: serial.Serial, expected_prefix: str, timeout: float) -> str:
    """Read lines until one starts with expected_prefix, printing background telemetry/events."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        print(f"  <- {line}")
        if line.startswith(expected_prefix):
            return line
    raise TimeoutError(f"Timed out waiting for prefix '{expected_prefix}'")


def send_and_expect(
    ser: serial.Serial, command: str, expected_prefix: str, timeout: float = 3.0
) -> str:
    """Send one newline-terminated command and assert the matching response line."""
    print(f"-> {command}")
    ser.write((command + "\n").encode("utf-8"))
    ser.flush()
    return read_until_match(ser, expected_prefix, timeout)


def run_smoke_test(ser: serial.Serial) -> None:
    """Verify boot ID, command ACKs, and distance telemetry on cell_uno."""
    print("[1/3] Waiting 2.0s for UNO bootloader reset...")
    time.sleep(2.0)

    # Drain any startup DEVICE_ID / initial telemetry already buffered.
    while ser.in_waiting:
        line = ser.readline().decode("utf-8", errors="replace").strip()
        if line:
            print(f"  <- (boot) {line}")

    print("[2/3] Running MDP serial protocol smoke test...")
    tests = [
        ("get_device_id", "DEVICE_ID:"),
        ("led_on", "ACK: led_on"),
        ("servo_set:90", "ACK: servo_set:90"),
        ("buzzer_beep:200", "ACK: buzzer_beep:200"),
        ("distance_cm", "ACK: distance_cm"),
        ("led_off", "ACK: led_off"),
    ]
    for cmd, expected in tests:
        send_and_expect(ser, cmd, expected)
        time.sleep(0.2)

    print("[3/3] Waiting for periodic telemetry:distance_cm:...")
    read_until_match(ser, "telemetry:distance_cm:", timeout=3.0)
    print("PASS: UNO serial protocol and telemetry verified.")


def run_interactive(ser: serial.Serial) -> None:
    """Send commands manually while printing live telemetry and button events."""
    stop_event = threading.Event()

    def reader() -> None:
        while not stop_event.is_set():
            raw = ser.readline()
            if raw:
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    print(f"\n<- {line}")

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    print("Interactive mode (type commands like 'led_on' or 'quit' to exit):")
    try:
        while True:
            cmd = input("> ").strip()
            if cmd in {"quit", "exit"}:
                break
            if cmd:
                ser.write((cmd + "\n").encode("utf-8"))
                ser.flush()
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        stop_event.set()
        thread.join(timeout=1.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock MDP USB serial test for cell_uno")
    parser.add_argument("--port", default="/dev/ttyACM0", help="Serial device path")
    parser.add_argument("--baud", type=int, default=38400, help="Baud rate (default: 38400)")
    parser.add_argument(
        "--interactive", action="store_true", help="Enter interactive shell after smoke test"
    )
    args = parser.parse_args()

    try:
        with serial.Serial(args.port, args.baud, timeout=0.5) as ser:
            run_smoke_test(ser)
            if args.interactive:
                run_interactive(ser)
    except serial.SerialException as exc:
        print(f"ERROR: Could not open serial port {args.port}: {exc}", file=sys.stderr)
        return 1
    except TimeoutError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
