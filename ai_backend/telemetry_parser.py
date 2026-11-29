
"""
SafeCell Telemetry Parser V1.0

Supports:
- Hardware JSON telemetry
- MDP MCP telemetry responses
- Legacy text telemetry
- Fragmented and multiline messages

No physical actuation.
"""

import json
import math
from datetime import datetime, timezone


VERSION = "1.0.0"

TELEMETRY_CONFIG = {
    "distance_cm": {
        "device_id": "press_cell",
        "adapter": "usb_serial",
        "unit": "cm"
    },
    "guard_closed": {
        "device_id": "press_cell",
        "adapter": "usb_serial",
        "unit": None
    },
    "temp_c": {
        "device_id": "conveyor_line",
        "adapter": "wifi",
        "unit": "°C"
    },
    "humidity_pct": {
        "device_id": "conveyor_line",
        "adapter": "wifi",
        "unit": "%"
    }
}


def timestamp():

    return datetime.now(timezone.utc).isoformat()


def error_result(reason, raw=None):

    return {
        "status": "error",
        "error": reason,
        "raw": raw,
        "received_at": timestamp(),
        "source_freshness_verified": False,
        "machine_permitted": False
    }


# ============================================================
# Validate sensor values
# ============================================================

def validate_value(name, value):

    if type(value) not in (int, float):

        raise ValueError(
            "Telemetry value must be numeric"
        )

    if not math.isfinite(value):

        raise ValueError(
            "Non-finite telemetry value"
        )

    if name == "distance_cm":

        if value < 0:
            raise ValueError("Negative distance")

    elif name == "guard_closed":

        if value not in (0, 1):
            raise ValueError("Invalid guard state")

    elif name == "humidity_pct":

        if not 0 <= value <= 100:
            raise ValueError("Invalid humidity")

    return value


# ============================================================
# Interpret telemetry
# ============================================================

def interpret(name, value):

    if name == "distance_cm":

        if value == 0:
            return "NO_ECHO"

        if value < 30:
            return "DANGER"

        if value <= 50:
            return "WARNING"

        return "NO_HAZARD_REPORTED"

    if name == "guard_closed":

        return (
            "CLOSED" if value == 1 else "OPEN"
        )

    return "VALUE_RECEIVED"


# ============================================================
# Universal telemetry parser
# ============================================================

def parse_telemetry(
    raw,
    expected_device=None,
    expected_name=None
):

    original = raw

    try:

        if isinstance(raw, bytes):

            raw = raw.decode("utf-8")

        # --------------------------------------------
        # Detect message format
        # --------------------------------------------

        if isinstance(raw, str):

            raw = raw.strip()

            if raw.startswith("telemetry:"):

                parts = raw.split(":", 2)

                if len(parts) != 3:

                    return error_result(
                        "Invalid legacy telemetry",
                        original
                    )

                data = {
                    "type": "telemetry",
                    "name": parts[1],
                    "value": float(parts[2])
                }

                source_format = "legacy_text"

            else:

                data = json.loads(raw)

                source_format = "hardware_json"

        elif isinstance(raw, dict):

            data = raw

            source_format = "hardware_json"

        else:

            return error_result(
                "Unsupported message type"
            )

        if not isinstance(data, dict):

            return error_result(
                "Expected JSON object",
                data
            )

        # --------------------------------------------
        # Preserve MCP application errors
        # --------------------------------------------

        if data.get("status") == "error":

            return {
                "status": "error",
                "device_id": data.get("device_id"),
                "telemetry": data.get("telemetry"),
                "error": data.get("error"),
                "source_format": "mcp_error",
                "received_at": timestamp(),
                "source_freshness_verified": False,
                "machine_permitted": False
            }

        # --------------------------------------------
        # Hardware JSON
        # --------------------------------------------

        if data.get("type") == "telemetry":

            name = data.get("name")
            value = data.get("value")

        # --------------------------------------------
        # Original MCP response
        # --------------------------------------------

        elif (
            data.get("status") == "ok"
            and "telemetry" in data
        ):

            name = data.get("telemetry")
            value = data.get("value")

            source_format = "mdp_mcp"

        else:

            return error_result(
                "Unrecognised telemetry message",
                data
            )

        # --------------------------------------------
        # Validate telemetry identity
        # --------------------------------------------

        if name not in TELEMETRY_CONFIG:

            return error_result(
                f"Unknown telemetry: {name}",
                data
            )

        config = TELEMETRY_CONFIG[name]

        configured_device = config["device_id"]

        reported_device = data.get("device_id")

        if (
            reported_device is not None
            and reported_device != configured_device
        ):

            return error_result(
                "Reported device identity mismatch",
                data
            )

        if (
            expected_device is not None
            and expected_device != configured_device
        ):

            return error_result(
                "Unexpected device",
                data
            )

        if (
            expected_name is not None
            and expected_name != name
        ):

            return error_result(
                "Unexpected telemetry interface",
                data
            )

        value = validate_value(
            name,
            value
        )

        # --------------------------------------------
        # Standardised output
        # --------------------------------------------

        return {
            "status": "ok",
            "device_id": configured_device,
            "adapter": config["adapter"],
            "telemetry": name,
            "value": value,
            "unit": config["unit"],
            "interpretation": interpret(
                name,
                value
            ),
            "source_format": source_format,
            "source_timestamp": data.get(
                "timestamp"
            ),
            "received_at": timestamp(),
            "identity_context_provided": (
                expected_device is not None
            ),
            "device_identity_verified": False,
            "source_freshness_verified": False,
            "physical_accuracy_verified": False,
            "machine_permitted": False
        }

    except (
        ValueError,
        TypeError,
        UnicodeDecodeError
    ) as exc:

        return error_result(
            str(exc),
            str(original)
        )


# ============================================================
# Streaming parser
# Supports fragmented and concatenated JSON objects.
# ============================================================

class TelemetryStreamParser:

    MAX_BUFFER_SIZE = 8192

    def __init__(self, device_id=None):

        self.device_id = device_id

        self.buffer = b""

        self.decoder = json.JSONDecoder()

    def feed(self, chunk):

        if isinstance(chunk, str):

            chunk = chunk.encode("utf-8")

        if not isinstance(chunk, bytes):

            return [
                error_result(
                    "Invalid stream chunk"
                )
            ]

        self.buffer += chunk

        results = []

        if len(self.buffer) > self.MAX_BUFFER_SIZE:

            self.buffer = b""

            return [
                error_result(
                    "Telemetry buffer overflow"
                )
            ]

        while self.buffer:

            self.buffer = self.buffer.lstrip()

            if not self.buffer:
                break

            # JSON may be fragmented across BLE
            # notifications.

            if self.buffer.startswith(b"{"):

                try:

                    text = self.buffer.decode(
                        "utf-8"
                    )

                except UnicodeDecodeError:

                    break

                try:

                    data, end = (
                        self.decoder.raw_decode(text)
                    )

                except json.JSONDecodeError:

                    # If a complete newline-terminated
                    # frame is malformed, reject it.

                    if b"\n" in self.buffer:

                        line, self.buffer = (
                            self.buffer.split(
                                b"\n", 1
                            )
                        )

                        results.append(
                            error_result(
                                "Malformed JSON frame",
                                str(line)
                            )
                        )

                        continue

                    # Otherwise wait for more bytes.

                    break

                consumed = len(
                    text[:end].encode("utf-8")
                )

                self.buffer = (
                    self.buffer[consumed:]
                )

                results.append(
                    parse_telemetry(
                        data,
                        expected_device=self.device_id
                    )
                )

            else:

                # Legacy newline-delimited messages.

                if b"\n" not in self.buffer:
                    break

                line, self.buffer = (
                    self.buffer.split(b"\n", 1)
                )

                if line.strip():

                    results.append(
                        parse_telemetry(
                            line,
                            expected_device=self.device_id
                        )
                    )

        return results


# ============================================================
# Display
# ============================================================

def display(result):

    if result["status"] != "ok":

        print(
            "[ERROR]",
            result.get("error")
        )

        return

    print(
        f"[{result['adapter'].upper()}] "
        f"{result['device_id']} | "
        f"{result['telemetry']} = "
        f"{result['value']} "
        f"{result['unit'] or ''} | "
        f"{result['interpretation']}"
    )


# ============================================================
# Interactive test
# ============================================================

def main():

    print("=" * 65)

    print(
        "SAFECELL UNIVERSAL TELEMETRY PARSER"
    )

    print("Version:", VERSION)

    print("=" * 65)

    print(
        "Paste hardware JSON or MDP responses."
    )

    print("Type exit to quit.\n")

    while True:

        try:

            raw = input("Telemetry > ").strip()

        except (EOFError, KeyboardInterrupt):

            break

        if raw.lower() in {"exit", "quit"}:

            break

        if not raw:
            continue

        result = parse_telemetry(raw)

        display(result)

        print(json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
            default=str
        ))

        print()


if __name__ == "__main__":

    main()
