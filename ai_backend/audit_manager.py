
import asyncio
import argparse
import json

from datetime import datetime, timezone
from uuid import uuid4

from ai_backend.service import (
    ROOT,
    mdp_session,
    parse_tool_result,
    redact,
    log,
    log_json,
    log_error
)


# ==================================================
# 1. CONFIGURATION
# ==================================================

VERSION = "2.1.1"

AUDIT_DIR = ROOT / "logs" / "audit"

AUDIT_DIR.mkdir(
    parents=True,
    exist_ok=True
)


# ==================================================
# 2. TIMESTAMP
# ==================================================

def timestamp():

    return datetime.now(
        timezone.utc
    ).isoformat()


# ==================================================
# 3. VALIDATE AUDIT RESPONSE
# ==================================================

def validate_audit_response(
    data,
    correlation_id
):

    if not isinstance(data, dict):

        return False, "Expected a JSON object"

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

        return False, data.get(
            "error",
            status
        )

    if data.get("error"):

        return False, data["error"]

    if data.get("correlation_id") != correlation_id:

        return False, "Correlation ID mismatch"

    if not isinstance(
        data.get("found"), int
    ):

        return False, "Missing audit record count"

    if not isinstance(
        data.get("records"), list
    ):

        return False, "Missing audit records"

    if data["found"] < 0:

        return False, "Invalid record count"

    if not all(
        isinstance(item, dict)
        for item in data["records"]
    ):

        return False, "Invalid audit record format"

    return True, None


# ==================================================
# 4. DIRECT MCP AUDIT QUERY
# ==================================================

async def query_audit(
    correlation_id,
    limit=200
):

    log(
        "AUDIT",
        "Requesting real MCP audit records",
        "cyan"
    )

    try:

        async with mdp_session() as (
            session,
            info
        ):

            arguments = {
                "correlation_id": correlation_id,
                "limit": limit
            }

            log(
                "MCP CALL",
                "get_audit_trail",
                "yellow"
            )

            log_json(
                "ARGUMENTS",
                arguments
            )

            response = await session.call_tool(
                "get_audit_trail",
                arguments=arguments
            )

            data = parse_tool_result(
                response
            )

            if response.isError:

                log(
                    "MCP RESULT",
                    "PROTOCOL ERROR",
                    "red"
                )

                log_json(
                    "MCP DATA",
                    data,
                    "red"
                )

                return None

            valid, error = validate_audit_response(
                data,
                correlation_id
            )

            if not valid:

                log(
                    "AUDIT",
                    f"Invalid response: {error}",
                    "red"
                )

                log_json(
                    "MCP DATA",
                    data
                )

                return None

            log(
                "MCP RESULT",
                "SUCCESS",
                "green"
            )

            log_json(
                "MCP DATA",
                data,
                "green"
            )

            return {
                "success": True,
                "response_received": True,
                "server": info.serverInfo.name,
                "server_version": (
                    info.serverInfo.version
                ),
                "result": data
            }

    except Exception as error:

        log_error(error)

        return None


# ==================================================
# 5. AUDIT HASH LINK CHECK
# ==================================================

def check_hash_links(records):

    checked = 0
    matched = 0
    mismatches = []
    missing = 0

    for index in range(1, len(records)):

        previous = records[index - 1]
        current = records[index]

        previous_hash = previous.get(
            "hash"
        )

        current_prev = current.get(
            "prev"
        )

        if not previous_hash or not current_prev:

            missing += 1

            continue

        checked += 1

        if previous_hash == current_prev:

            matched += 1

        else:

            mismatches.append({
                "index": index,
                "previous_event": previous.get(
                    "event"
                ),
                "current_event": current.get(
                    "event"
                ),
                "expected_prev": previous_hash,
                "actual_prev": current_prev
            })

    if checked == 0:

        status = "INSUFFICIENT_DATA"

    elif mismatches:

        status = "NON_CONTIGUOUS_OR_MISMATCH"

    elif missing:

        status = "PARTIAL_LINK_MATCH"

    else:

        status = "LINKS_MATCH"

    return {
        "status": status,
        "checked_links": checked,
        "matched_links": matched,
        "missing_links": missing,
        "mismatched_links": len(mismatches),
        "details": mismatches,
        "cryptographic_integrity_verified": False,
        "note": (
            "Only adjacent hash references were checked. "
            "Filtered audit results may omit intervening "
            "records. Hashes and signatures have not "
            "been independently verified."
        )
    }


# ==================================================
# 6. EXECUTION ANALYSIS
# ==================================================

def analyse_execution(data):

    records = data.get(
        "records", []
    )

    events = {
        item.get("event")
        for item in records
        if isinstance(item, dict)
    }

    dispatched = (
        "actuation.dispatched" in events
    )

    action_succeeded = (
        "action.succeeded" in events
    )

    action_failed = (
        "action.failed" in events
    )

    unacknowledged = (
        "action.unacknowledged" in events
    )

    denied = (
        "actuation.denied" in events
    )

    simulated = (
        "actuation.simulated" in events
    )

    lock_acquired = (
        "lock.acquired" in events
    )

    lock_released = (
        "lock.released" in events
    )

    devices = sorted({
        str(item["device_id"])
        for item in records
        if item.get("device_id")
    })

    actors = sorted({
        str(item["actor"])
        for item in records
        if item.get("actor")
    })

    invocations = sorted({
        str(item["invocation"])
        for item in records
        if item.get("invocation")
    })

    # Determine the reported operation status.
    # Do not confuse dispatch with physical execution.

    if not records:

        final_status = "NO_EVIDENCE"

    elif unacknowledged:

        final_status = "UNACKNOWLEDGED"

    elif action_failed:

        final_status = "ACTION_FAILED"

    elif denied and dispatched:

        final_status = "MIXED_OUTCOMES"

    elif denied:

        final_status = "DENIED"

    elif simulated and not dispatched:

        final_status = "SIMULATED"

    elif dispatched:

        final_status = "DISPATCHED"

    elif action_succeeded:

        final_status = "SUCCESS_EVENT_RECORDED"

    else:

        final_status = "UNKNOWN"

    timeout_values = [
        item["timeout_s"]
        for item in records
        if isinstance(
            item.get("timeout_s"),
            (int, float)
        )
    ]

    return {
        "final_status": final_status,

        "audit_records": len(records),

        "records_reported_by_server": data.get(
            "found", 0
        ),

        "devices": devices,

        "actors": actors,

        "invocations": invocations,

        "command_dispatched": dispatched,

        "action_succeeded_event": (
            action_succeeded
        ),

        "action_failed_event": (
            action_failed
        ),

        "hardware_unacknowledged": (
            unacknowledged
        ),

        "hardware_execution_verified": False,

        "policy_denied": denied,

        "simulation_recorded": simulated,

        "lock_acquired": lock_acquired,

        "lock_released": lock_released,

        "ack_timeout_seconds": timeout_values,

        "triggered_rules": data.get(
            "rule_ids", []
        ),

        "triggering_events": data.get(
            "triggering_events", []
        ),

        "policy_checks": data.get(
            "policy_checks", []
        ),

        "hash_link_check": check_hash_links(
            records
        )
    }


# ==================================================
# 7. HUMAN READABLE INTERPRETATION
# ==================================================

def explain_status(analysis):

    status = analysis["final_status"]

    explanations = {

        "UNACKNOWLEDGED": (
            "The broker recorded an acknowledgement "
            "timeout. The physical execution of the "
            "command remains unverified."
        ),

        "ACTION_FAILED": (
            "The audit trail contains an explicit "
            "action failure event."
        ),

        "DENIED": (
            "The audit trail contains a policy "
            "denial event."
        ),

        "MIXED_OUTCOMES": (
            "Both dispatch and denial events were "
            "recorded. Inspect the individual events."
        ),

        "SIMULATED": (
            "A simulation was recorded without "
            "a dispatch event in the returned records."
        ),

        "DISPATCHED": (
            "The broker dispatched the command. "
            "Physical execution has not been "
            "independently verified."
        ),

        "SUCCESS_EVENT_RECORDED": (
            "An action success event was recorded, "
            "but physical execution remains unverified."
        ),

        "NO_EVIDENCE": (
            "No audit records were returned. "
            "This does not establish that an action "
            "was executed or that the system is safe."
        ),

        "UNKNOWN": (
            "The available records are insufficient "
            "to determine the execution status."
        )
    }

    return explanations.get(
        status,
        explanations["UNKNOWN"]
    )


# ==================================================
# 8. PRINT AUDIT SUMMARY
# ==================================================

def print_audit_summary(
    data,
    analysis
):

    records = data.get(
        "records", []
    )

    print("\n" + "=" * 60)
    print("AUDIT SUMMARY")
    print("=" * 60)

    print(
        "Correlation ID:",
        data.get("correlation_id")
    )

    print(
        "Final status:",
        analysis["final_status"]
    )

    print(
        "Records found:",
        data.get("found", 0)
    )

    print(
        "Records returned:",
        len(records)
    )

    print(
        "Devices:",
        ", ".join(
            analysis["devices"]
        ) or "Unknown"
    )

    print(
        "Actors:",
        ", ".join(
            analysis["actors"]
        ) or "Unknown"
    )

    print(
        "Command dispatched:",
        analysis["command_dispatched"]
    )

    print(
        "Action success event:",
        analysis["action_succeeded_event"]
    )

    print(
        "Hardware acknowledged timeout:",
        analysis["hardware_unacknowledged"]
    )

    print(
        "Physical execution verified:",
        analysis["hardware_execution_verified"]
    )

    print(
        "Lock acquired:",
        analysis["lock_acquired"]
    )

    print(
        "Lock released:",
        analysis["lock_released"]
    )

    print(
        "Triggered rules:",
        len(
            analysis["triggered_rules"]
        )
    )

    print(
        "Policy checks:",
        len(
            analysis["policy_checks"]
        )
    )

    if analysis["ack_timeout_seconds"]:

        print(
            "ACK timeout:",
            analysis["ack_timeout_seconds"],
            "seconds"
        )

    print("\nINTERPRETATION:")

    print(
        explain_status(analysis)
    )

    # ----------------------------------------------
    # Policy decisions
    # ----------------------------------------------

    print("\nPOLICY DECISIONS:")

    for policy in analysis["policy_checks"]:

        print(
            json.dumps(
                redact(policy),
                ensure_ascii=False,
                indent=2
            )
        )

    # ----------------------------------------------
    # Audit event timeline
    # ----------------------------------------------

    print("\nEVENT TIMELINE:")

    for index, item in enumerate(
        records, start=1
    ):

        event = item.get(
            "event", "unknown"
        )

        device = item.get(
            "device_id", "-"
        )

        actor = item.get(
            "actor", "-"
        )

        time = item.get(
            "iso",
            item.get("ts", "-")
        )

        print(
            redact(
                f"{index}. {time} | "
                f"{event} | "
                f"Device: {device} | "
                f"Actor: {actor}"
            )
        )

    # ----------------------------------------------
    # Hash link check
    # ----------------------------------------------

    hash_check = analysis[
        "hash_link_check"
    ]

    print("\nHASH LINK CHECK:")

    print(
        "Status:",
        hash_check["status"]
    )

    print(
        "Checked links:",
        hash_check["checked_links"]
    )

    print(
        "Matched links:",
        hash_check["matched_links"]
    )

    print(
        "Mismatched links:",
        hash_check["mismatched_links"]
    )

    print(
        "Cryptographic integrity verified:",
        False
    )

    print("=" * 60)


# ==================================================
# 9. MARKDOWN REPORT
# ==================================================

def markdown_cell(value):

    return str(value).replace(
        "|", "\\|"
    ).replace(
        "\n", " "
    )


def generate_markdown(report):

    analysis = report[
        "execution_analysis"
    ]

    data = report[
        "audit_data"
    ]

    hash_check = analysis[
        "hash_link_check"
    ]

    lines = [

        "# SafeCell AI - MDP Audit Report",

        "",

        f"**Version:** {VERSION}",

        f"**Collected at:** {report['collected_at']}",

        f"**Correlation ID:** {report['correlation_id']}",

        f"**Source:** NearHuman MDP",

        f"**Server:** {report['server']}",

        f"**Server version:** {report['server_version']}",

        "",

        "## 1. Execution Summary",

        "",

        "| Property | Result |",

        "|---|---|",

        f"| Final status | {analysis['final_status']} |",

        f"| Audit records | {analysis['audit_records']} |",

        f"| Command dispatched | {analysis['command_dispatched']} |",

        f"| Action success event | {analysis['action_succeeded_event']} |",

        f"| Hardware ACK timeout | {analysis['hardware_unacknowledged']} |",

        f"| Physical execution verified | {analysis['hardware_execution_verified']} |",

        f"| Policy denied | {analysis['policy_denied']} |",

        f"| Simulation recorded | {analysis['simulation_recorded']} |",

        f"| Lock acquired | {analysis['lock_acquired']} |",

        f"| Lock released | {analysis['lock_released']} |",

        "",

        "## 2. Interpretation",

        "",

        explain_status(analysis),

        "",

        "## 3. Device Information",

        "",

        "- Devices: " + (
            ", ".join(analysis["devices"])
            or "Unknown"
        ),

        "- Actors: " + (
            ", ".join(analysis["actors"])
            or "Unknown"
        ),

        "- Invocations: " + (
            ", ".join(analysis["invocations"])
            or "Unknown"
        ),

        "",

        "## 4. Policy Decisions",

        "",

        "```json",

        json.dumps(
            analysis["policy_checks"],
            ensure_ascii=False,
            indent=2
        ),

        "```",

        "",

        "## 5. Audit Event Timeline",

        "",

        "| Time | Event | Device | Actor |",

        "|---|---|---|---|"
    ]

    for item in data.get(
        "records", []
    ):

        values = [
            item.get(
                "iso",
                item.get("ts", "-")
            ),
            item.get("event", "-"),
            item.get("device_id", "-"),
            item.get("actor", "-")
        ]

        lines.append(
            "| "
            + " | ".join(
                markdown_cell(value)
                for value in values
            )
            + " |"
        )

    lines.extend([

        "",

        "## 6. Triggered Rules",

        "",

        "```json",

        json.dumps(
            analysis["triggered_rules"],
            ensure_ascii=False,
            indent=2
        ),

        "```",

        "",

        "## 7. Hash Link Check",

        "",

        f"- Status: {hash_check['status']}",

        f"- Checked links: {hash_check['checked_links']}",

        f"- Matched links: {hash_check['matched_links']}",

        f"- Mismatched links: {hash_check['mismatched_links']}",

        "- Cryptographic integrity verified: False",

        "",

        hash_check["note"],

        "",

        "## 8. Limitations",

        "",

        "This report is based on the audit records "
        "returned by the NearHuman MDP broker.",

        "",

        "A successful dispatch does not independently "
        "prove that a physical action occurred.",

        "",

        "This project is a hackathon demonstrator, "
        "not a certified industrial safety controller.",

        "",

        "---",

        "Generated by SafeCell AI Audit Manager."
    ])

    return redact(
        "\n".join(lines)
    )


# ==================================================
# 10. SAVE AUDIT EVIDENCE
# ==================================================

def save_audit(
    correlation_id,
    response
):

    data = response[
        "result"
    ]

    analysis = analyse_execution(
        data
    )

    now = datetime.now(
        timezone.utc
    )

    report = {

        "project": "SafeCell AI",

        "audit_manager_version": VERSION,

        "source": "NearHuman MDP",

        "collected_at": now.isoformat(),

        "correlation_id": correlation_id,

        "server": response.get(
            "server"
        ),

        "server_version": response.get(
            "server_version"
        ),

        "mcp_response_received": response.get(
            "response_received", False
        ),

        "execution_analysis": analysis,

        "audit_data": data
    }

    filename = (
        f"audit_"
        f"{now.strftime('%Y%m%d_%H%M%S')}_"
        f"{uuid4().hex[:8]}"
    )

    json_path = AUDIT_DIR / (
        filename + ".json"
    )

    markdown_path = AUDIT_DIR / (
        filename + ".md"
    )

    # Save raw audit records and analysis.

    with json_path.open(
        "x",
        encoding="utf-8"
    ) as file:

        json.dump(
            redact(report),
            file,
            ensure_ascii=False,
            indent=2
        )

    # Save human-readable evidence.

    with markdown_path.open(
        "x",
        encoding="utf-8"
    ) as file:

        file.write(
            generate_markdown(report)
        )

    log(
        "AUDIT",
        "Evidence saved successfully",
        "green"
    )

    print("\nJSON evidence:")

    print(json_path)

    print("\nMarkdown report:")

    print(markdown_path)

    print_audit_summary(
        data,
        analysis
    )

    return {
        "json": str(json_path),
        "markdown": str(markdown_path),
        "analysis": analysis
    }


# ==================================================
# 11. COLLECT AUDIT
# ==================================================

async def collect_audit(
    correlation_id,
    limit=200
):

    print("=" * 60)
    print("SAFECELL AUDIT MANAGER")
    print(f"Version: {VERSION}")
    print("=" * 60)

    print(
        "Correlation ID:",
        correlation_id
    )

    print(
        "Record limit:",
        limit
    )

    response = await query_audit(
        correlation_id,
        limit
    )

    if response is None:

        log(
            "AUDIT",
            "Query failed",
            "red"
        )

        return None

    try:

        return save_audit(
            correlation_id,
            response
        )

    except Exception as error:

        log_error(error)

        return None


# ==================================================
# 12. COMMAND LINE INTERFACE
# ==================================================

async def main():

    parser = argparse.ArgumentParser(

        description=(
            "SafeCell AI MDP Audit Manager "
            f"V{VERSION}"
        )
    )

    parser.add_argument(

        "correlation_id",

        help="MDP invocation correlation ID"
    )

    parser.add_argument(

        "--limit",

        type=int,

        default=200,

        help="Maximum audit records to retrieve"
    )

    args = parser.parse_args()

    correlation_id = (
        args.correlation_id.strip()
    )

    if not correlation_id:

        parser.error(
            "Correlation ID cannot be empty"
        )

    if not 1 <= args.limit <= 1000:

        parser.error(
            "Limit must be between 1 and 1000"
        )

    result = await collect_audit(
        correlation_id,
        args.limit
    )

    if result is None:

        raise SystemExit(1)

    log(
        "SYSTEM",
        "Audit Manager completed",
        "green"
    )


# ==================================================
# 13. APPLICATION ENTRY POINT
# ==================================================

if __name__ == "__main__":

    try:

        asyncio.run(main())

    except KeyboardInterrupt:

        print(
            "\nAudit Manager stopped."
        )

        raise SystemExit(130)
