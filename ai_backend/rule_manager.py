
import asyncio
import argparse
import json

from datetime import datetime, timezone

from ai_backend.service import (
    ROOT,
    mdp_session,
    parse_tool_result,
    redact,
    log,
    log_error
)


VERSION = "1.0.0"

RULE_DIR = ROOT / "rulebooks"

RULE_DIR.mkdir(
    parents=True,
    exist_ok=True
)


# ==================================================
# 1. READ MCP DATA
# ==================================================

READ_ONLY_TOOLS = {
    "get_rule_schema",
    "list_input_rules",
    "simulate_invocation",
    "get_device_contract"
}


async def query_mdp(
    tool_name,
    arguments=None
):

    if tool_name not in READ_ONLY_TOOLS:

        raise PermissionError(
            f"Tool not permitted: {tool_name}"
        )

    async with mdp_session() as (session, info):

        log(
            "MCP CALL",
            tool_name,
            "yellow"
        )

        response = await session.call_tool(
            tool_name,
            arguments=arguments or {}
        )

        data = parse_tool_result(response)

        if response.isError:

            raise RuntimeError(
                redact(str(data))
            )

        if not isinstance(data, dict):

            raise ValueError(
                "Unexpected MCP response format"
            )

        status = str(
            data.get("status", "")
        ).lower()

        if status in {
            "error",
            "failed",
            "denied",
            "refused",
            "blocked",
            "rejected"
        }:

            raise RuntimeError(
                redact(str(data))
            )

        # A simulated refusal is valid simulation
        # evidence, not a failed query.
        if (
            data.get("error")
            and status != "simulated"
        ):

            raise RuntimeError(
                redact(str(data))
            )

        return redact(data)


# ==================================================
# 2. SAVE JSON
# ==================================================

def save_json(filename, data):

    path = RULE_DIR / filename

    with path.open(
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            redact(data),
            file,
            indent=2,
            ensure_ascii=False
        )

    log(
        "RULE MANAGER",
        f"Saved: {path}",
        "green"
    )

    return path


# ==================================================
# 3. FETCH CANONICAL RULE SCHEMA
# ==================================================

async def fetch_rule_schema():

    data = await query_mdp(
        "get_rule_schema"
    )

    required = {
        "invocation_format",
        "rule",
        "trigger_expr",
        "condition"
    }

    if not required.issubset(data):

        raise ValueError(
            "Incomplete canonical rule schema"
        )

    save_json(
        "mdp_rule_schema.json",
        data
    )

    print(json.dumps(
        data,
        indent=2,
        ensure_ascii=False
    ))

    return data


# ==================================================
# 4. DISCOVER ALL MCP TOOLS
# ==================================================

async def fetch_tool_schemas():

    definitions = []

    async with mdp_session() as (session, info):

        cursor = None
        seen_cursors = set()

        while True:

            if cursor is None:
                response = await session.list_tools()
            else:
                response = await session.list_tools(
                    cursor=cursor
                )

            for tool in response.tools:

                definitions.append({

                    "name": tool.name,

                    "description": tool.description,

                    "input_schema": tool.inputSchema
                })

            cursor = response.nextCursor

            if not cursor:
                break

            if cursor in seen_cursors:
                raise RuntimeError(
                    "Repeated MCP pagination cursor"
                )

            seen_cursors.add(cursor)

        data = {

            "server": info.serverInfo.name,

            "server_version": info.serverInfo.version,

            "tool_count": len(definitions),

            "tools": definitions
        }

    save_json(
        "mdp_tool_schemas.json",
        data
    )

    for index, tool in enumerate(
        definitions, start=1
    ):

        print(
            f"{index:02d}. {tool['name']}"
        )

        print(
            redact(str(tool["description"]))
        )

        print()

    print(
        f"Total tools: {len(definitions)}"
    )

    return data


# ==================================================
# 5. LIST REGISTERED RULES
# ==================================================

async def list_rules():

    data = await query_mdp(
        "list_input_rules"
    )

    save_json(
        "registered_rules.json",
        data
    )

    print(json.dumps(
        data,
        indent=2,
        ensure_ascii=False
    ))

    return data


# ==================================================
# 6. GENERATE DISABLED LOCAL RULE DRAFT
# ==================================================

def generate_warning_rule(
    device_id="cell_uno",
    adapter="usb_serial",
    threshold_cm=50
):

    # Only the known demonstration device is
    # supported by this initial rule template.
    if (
        device_id != "cell_uno"
        or adapter != "usb_serial"
    ):

        raise ValueError(
            "Unsupported demonstration device"
        )

    if not 1 <= threshold_cm <= 100:

        raise ValueError(
            "Invalid demonstration threshold"
        )

    return {

        "description": (
            "SafeCell proximity warning demonstrator. "
            "Illuminate the warning LED when a distance "
            "reading is below the configured threshold."
        ),

        # Never automatically activate this draft.
        "enabled": False,

        "when": {

            "telemetry": {

                "device_id": device_id,

                "name": "distance_cm",

                "op": "<",

                "value": threshold_cm,

                "interval_ms": 500
            }
        },

        "execution": {

            "mode": "once",

            "on_conflict": "skip",

            "on_start": [

                {
                    "invoke": (
                        f"{device_id}."
                        f"{adapter}.led_on"
                    )
                }
            ],

            "on_stop": []
        }
    }


# ==================================================
# 7. BASIC LOCAL RULE VALIDATION
# ==================================================

def validate_warning_draft(rule):

    errors = []

    if rule.get("enabled") is not False:

        errors.append(
            "Draft must remain disabled"
        )

    trigger = rule.get(
        "when", {}
    ).get("telemetry", {})

    if trigger.get("name") != "distance_cm":

        errors.append(
            "Unexpected telemetry capability"
        )

    if trigger.get("device_id") != "cell_uno":

        errors.append(
            "Unexpected device"
        )

    if trigger.get("op") != "<":

        errors.append(
            "Unexpected trigger operator"
        )

    execution = rule.get(
        "execution", {}
    )

    if execution.get("mode") != "once":

        errors.append(
            "Only once mode is supported"
        )

    steps = execution.get(
        "on_start", []
    )

    expected_steps = [
        {
            "invoke":
                "cell_uno.usb_serial.led_on"
        }
    ]

    if steps != expected_steps:

        errors.append(
            "Only the demonstration LED "
            "warning action is permitted"
        )

    return {
        "valid": not errors,
        "errors": errors,
        "server_validated": False
    }


def create_draft(threshold_cm=50):

    rule = generate_warning_rule(
        threshold_cm=threshold_cm
    )

    validation = validate_warning_draft(
        rule
    )

    if not validation["valid"]:

        raise ValueError(
            str(validation["errors"])
        )

    save_json(
        "zone_warning_draft.json",
        rule
    )

    print(json.dumps(
        rule,
        indent=2
    ))

    print(
        "\nLocal validation passed."
    )

    print(
        "Server validation: NOT PERFORMED"
    )

    print(
        "Rule registered: NO"
    )

    print(
        "Rule enabled: NO"
    )

    print(
        "Physical execution: NO"
    )


# ==================================================
# 8. SIMULATE INVOCATION
# ==================================================

async def simulate(invocation):

    data = await query_mdp(
        "simulate_invocation",
        {
            "invocation": invocation
        }
    )

    if data.get("status") != "simulated":

        raise ValueError(
            "Unexpected simulation response"
        )

    decision = data.get("would")

    if decision not in {
        "send",
        "hold",
        "refuse",
        "cannot"
    }:

        raise ValueError(
            "Unknown simulation decision"
        )

    print("\n" + "=" * 60)
    print("MDP SAFETY SIMULATION")
    print("=" * 60)

    print("Invocation:", invocation)
    print("Simulation completed: YES")
    print("Decision:", decision)
    print("Outcome:", data.get("outcome"))
    print("Reason:", data.get("error"))
    print("Detail:", data.get("detail"))
    print("Physical execution: NO")

    print(json.dumps(
        data,
        indent=2,
        ensure_ascii=False
    ))

    report = {

        "timestamp": datetime.now(
            timezone.utc
        ).isoformat(),

        "invocation": invocation,

        "decision": decision,

        "physical_execution": False,

        "mdp_response": data
    }

    save_json(
        "last_simulation.json",
        report
    )

    return report


# ==================================================
# 9. CLI
# ==================================================

async def main():

    parser = argparse.ArgumentParser(
        description=(
            f"SafeCell Rule Manager V{VERSION}"
        )
    )

    subparsers = parser.add_subparsers(
        dest="command",
        required=True
    )

    subparsers.add_parser("schema")

    subparsers.add_parser("tools")

    subparsers.add_parser("list")

    draft_parser = subparsers.add_parser(
        "draft"
    )

    draft_parser.add_argument(
        "--threshold",
        type=int,
        default=50
    )

    simulate_parser = subparsers.add_parser(
        "simulate"
    )

    simulate_parser.add_argument(
        "invocation"
    )

    args = parser.parse_args()

    print("=" * 60)
    print("SAFECELL RULE MANAGER")
    print(f"Version: {VERSION}")
    print("=" * 60)

    if args.command == "schema":

        await fetch_rule_schema()

    elif args.command == "tools":

        await fetch_tool_schemas()

    elif args.command == "list":

        await list_rules()

    elif args.command == "draft":

        create_draft(
            args.threshold
        )

    elif args.command == "simulate":

        await simulate(
            args.invocation
        )


if __name__ == "__main__":

    try:

        asyncio.run(main())

    except KeyboardInterrupt:

        raise SystemExit(130)

    except Exception as error:

        log_error(error)

        raise SystemExit(1)
