#!/usr/bin/env python3
"""Local mock MDP TCP client for testing cell_wifi (TCP port 3333) and lease expiry."""

import argparse
import socket
import sys
import time


class LineSocket:
    """Buffered line reader/writer over a TCP socket."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buffer = ""

    def send(self, command: str) -> None:
        print(f"-> {command}")
        self.sock.sendall((command + "\n").encode("utf-8"))

    def recv_line(self, timeout: float = 3.0) -> str:
        self.sock.settimeout(timeout)
        deadline = time.monotonic() + timeout
        while "\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for line from board")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ConnectionError("Board closed TCP connection")
            self.buffer += chunk.decode("utf-8", errors="replace")
        line, self.buffer = self.buffer.split("\n", 1)
        line = line.strip()
        print(f"  <- {line}")
        return line

    def send_and_expect(self, command: str, expected_prefix: str, timeout: float = 3.0) -> str:
        self.send(command)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for '{expected_prefix}'")
            line = self.recv_line(timeout=remaining)
            if line.startswith(expected_prefix):
                return line


def run_basic_test(conn: LineSocket) -> None:
    """Verify device ID and basic LED commands."""
    print("[1/2] Testing basic MDP Wi-Fi commands...")
    conn.send_and_expect("get_device_id", "DEVICE_ID:")
    conn.send_and_expect("set_indicator_color:100,0,0", "ACK: set_indicator_color:100,0,0")
    time.sleep(0.3)
    conn.send_and_expect("set_indicator_off", "ACK: set_indicator_off")
    print("PASS: Basic Wi-Fi protocol verified.")


def run_lease_test(conn: LineSocket) -> None:
    """Verify lease start, one renewal, and automatic fail-safe on missed renewal."""
    print("[2/2] Testing MDP lease renewal and no_renewal fail-safe...")
    conn.send_and_expect("set_indicator_color:120,40,0", "ACK: set_indicator_color:120,40,0")
    conn.send_and_expect(
        "lease_start:3000:10000:set_indicator_off",
        "ACK: lease_start:3000:10000:set_indicator_off",
    )
    time.sleep(1.5)
    conn.send_and_expect(
        "lease_renew:set_indicator_off",
        "ACK: lease_renew:set_indicator_off",
    )
    print("  (stopping renewals; expecting lease_expired:set_indicator_off:no_renewal within ~5s)")
    wait_for_prefix(conn, "lease_expired:set_indicator_off:no_renewal", timeout=5.0)
    print("PASS: Lease expiry fail-safe verified.")


def wait_for_prefix(conn: LineSocket, prefix: str, timeout: float) -> str:
    """Wait for an unsolicited message from the board starting with prefix."""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for '{prefix}'")
        line = conn.recv_line(timeout=remaining)
        if line.startswith(prefix):
            return line


def run_interactive(conn: LineSocket) -> None:
    """Interactive command prompt against the connected Wi-Fi board."""
    print("Interactive mode (type commands like 'get_device_id' or 'quit' to exit):")
    while True:
        try:
            cmd = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if cmd in {"quit", "exit"}:
            break
        if not cmd:
            continue
        conn.send(cmd)
        try:
            conn.recv_line(timeout=1.5)
        except TimeoutError:
            print("  (no immediate reply)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock MDP Wi-Fi TCP test for cell_wifi")
    parser.add_argument("--host", default="192.168.1.50", help="ESP32 IP address")
    parser.add_argument("--port", type=int, default=3333, help="TCP port (default: 3333)")
    parser.add_argument("--test-lease", action="store_true", help="Run lease expiry fail-safe test")
    parser.add_argument("--interactive", action="store_true", help="Open interactive command prompt")
    args = parser.parse_args()

    try:
        with socket.create_connection((args.host, args.port), timeout=5.0) as raw_sock:
            conn = LineSocket(raw_sock)
            run_basic_test(conn)
            if args.test_lease:
                run_lease_test(conn)
            if args.interactive:
                run_interactive(conn)
    except (OSError, TimeoutError, ConnectionError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
