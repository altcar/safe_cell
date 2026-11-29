#!/usr/bin/env python3
"""Local mock MDP serial client for testing press_cell (Arduino UNO) over USB serial."""

import argparse
import json
import sys
import threading
import time

import serial


def is_telemetry_line(line: str, name: str | None = None) -> bool:
    """Return True if line is plain-text or JSON telemetry (optionally matching name)."""
    prefix = f"telemetry:{name}:" if name else "telemetry:"
    if line.startswith(prefix):
        return True
    if not line.startswith("{"):
        return False
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return False
    return (
        isinstance(obj, dict)
        and obj.get("type") == "telemetry"
        and "value" in obj
        and (name is None or obj.get("name") == name)
    )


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


def read_until_telemetry(ser: serial.Serial, name: str, timeout: float) -> str:
    """Read lines until plain-text or JSON telemetry for name arrives."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = ser.readline()
        if not raw:
            continue
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        print(f"  <- {line}")
        if is_telemetry_line(line, name):
            return line
    raise TimeoutError(f"Timed out waiting for telemetry '{name}'")


def send_and_expect(
    ser: serial.Serial, command: str, expected_prefix: str, timeout: float = 3.0
) -> str:
    """Send one newline-terminated command and assert the matching response line."""
    print(f"-> {command}")
    ser.write((command + "\n").encode("utf-8"))
    ser.flush()
    return read_until_match(ser, expected_prefix, timeout)


def run_smoke_test(ser: serial.Serial) -> None:
    """Verify boot ID, press_cell command ACKs, and distance/guard telemetry."""
    print("[1/3] Waiting 2.0s for UNO bootloader reset...")
    time.sleep(2.0)

    while ser.in_waiting:
        line = ser.readline().decode("utf-8", errors="replace").strip()
        if line:
            print(f"  <- (boot) {line}")

    print("[2/3] Running press_cell MDP serial protocol smoke test...")
    tests = [
        ("get_device_id", "DEVICE_ID:press_cell"),
        ("run_led_on", "ACK: run_led_on"),
        ("alarm_beep:200", "ACK: alarm_beep:200"),
        ("press_set:90", "ACK: press_set:90"),
        ("lcd_status:2", "ACK: lcd_status:2"),
        ("distance_cm", "ACK: distance_cm"),
        ("guard_closed", "ACK: guard_closed"),
        ("press_stop", "ACK: press_stop"),
    ]
    for cmd, expected in tests:
        send_and_expect(ser, cmd, expected)
        time.sleep(0.2)

    print("[3/3] Waiting for periodic distance_cm and guard_closed telemetry...")
    read_until_telemetry(ser, "distance_cm", timeout=3.0)
    read_until_telemetry(ser, "guard_closed", timeout=3.0)
    print("PASS: press_cell UNO serial protocol and telemetry verified.")


def run_interactive(ser: serial.Serial, show_telemetry: bool = False) -> None:
    """Send commands manually while printing ACKs, events, and optional live telemetry."""
    stop_event = threading.Event()
    telemetry_enabled = threading.Event()
    if show_telemetry:
        telemetry_enabled.set()
    state_lock = threading.Lock()
    show_once_until = 0.0

    def reader() -> None:
        while not stop_event.is_set():
            raw = ser.readline()
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if is_telemetry_line(line):
                with state_lock:
                    allow_once = time.monotonic() < show_once_until
                if not telemetry_enabled.is_set() and not allow_once:
                    continue
            print(f"\r\x1b[K<- {line}\n> ", end="", flush=True)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    print(
        "Interactive mode ready. Periodic 1s telemetry is hidden so typing stays clean.\n"
        "Commands: run_led_on | run_led_off | press_set:90 | press_stop | "
        "alarm_beep:200 | distance_cm | guard_closed | lcd_status:2\n"
        "Shortcuts: t = toggle live 1s telemetry "
        f"(currently {'ON' if show_telemetry else 'OFF'}), quit = exit"
    )
    try:
        while True:
            cmd = input("> ").strip()
            if cmd in {"quit", "exit"}:
                break
            if cmd in {"t", "telemetry"}:
                if telemetry_enabled.is_set():
                    telemetry_enabled.clear()
                    print("Live 1s telemetry display: OFF")
                else:
                    telemetry_enabled.set()
                    print("Live 1s telemetry display: ON")
                continue
            if cmd:
                if cmd in {"distance_cm", "guard_closed"}:
                    with state_lock:
                        show_once_until = time.monotonic() + 1.5
                ser.write((cmd + "\n").encode("utf-8"))
                ser.flush()
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        stop_event.set()
        thread.join(timeout=1.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock MDP USB serial test for press_cell")
    parser.add_argument("--port", default="/dev/ttyACM0", help="Serial device path")
    parser.add_argument("--baud", type=int, default=38400, help="Baud rate (default: 38400)")
    parser.add_argument(
        "--interactive", action="store_true", help="Enter interactive shell after smoke test"
    )
    parser.add_argument(
        "--show-telemetry",
        action="store_true",
        help="Show periodic 1s telemetry in interactive mode by default",
    )
    args = parser.parse_args()

    try:
        with serial.Serial(args.port, args.baud, timeout=0.5) as ser:
            run_smoke_test(ser)
            if args.interactive:
                run_interactive(ser, show_telemetry=args.show_telemetry)
    except serial.SerialException as exc:
        print(f"ERROR: Could not open serial port {args.port}: {exc}", file=sys.stderr)
        return 1
    except TimeoutError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
