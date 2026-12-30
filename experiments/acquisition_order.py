"""Plan and audit counterbalanced development capture order without a transport."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest, pilot_cases
from experiments.offline_transcripts import (
    MATCHED_PLAN_FIELDS,
    PAIRED_CONDITIONS,
    check_disjoint_request_ids,
    check_plan_pair,
    object_with_fields,
    read_json,
    validate_transcript,
    verify_plan,
)

METHOD = "paired_family_counterbalance_v1"
JOURNAL_FIELDS = {"started_at", "finished_at", "status", "provider_request_id"}


def paired_slots(cases, arms, repeats, order_seed):
    if type(order_seed) is not int or not 0 <= order_seed < 2**64:
        raise ValueError("Order seed must be an unsigned 64-bit integer")
    initial_order = sorted(
        cases, key=lambda family: digest(METHOD, order_seed, "arm", family)
    )
    first_arm = {family: index % 2 for index, family in enumerate(initial_order)}
    slots = []
    for trial in range(1, repeats + 1):
        family_order = sorted(
            cases,
            key=lambda family: digest(METHOD, order_seed, "family", trial, family),
        )
        for family in family_order:
            case_order = sorted(
                cases[family],
                key=lambda case_id: digest(
                    METHOD, order_seed, "variant", trial, family, case_id
                ),
            )
            first = (first_arm[family] + trial - 1) % 2
            order = (PAIRED_CONDITIONS[first], PAIRED_CONDITIONS[1 - first])
            for case_id in case_order:
                for condition in order:
                    slots.append(
                        {
                            "sequence": len(slots) + 1,
                            "condition": condition,
                            "trial": trial,
                            "case_id": case_id,
                            "request_sha256": arms[condition]["requests"][case_id],
                        }
                    )
    return slots


def make_schedule(standard, grounded, order_seed):
    check_plan_pair(standard, grounded)
    verify_plan(standard)
    verify_plan(grounded)
    arms = {"standard": standard, "grounded": grounded}
    cases = defaultdict(list)
    for case in pilot_cases("development"):
        cases[case.family].append(case.case_id)
    return {
        "version": 1,
        "method": METHOD,
        "order_seed": order_seed,
        **{field: standard[field] for field in MATCHED_PLAN_FIELDS},
        "plan_sha256": {condition: digest(plan) for condition, plan in arms.items()},
        "slots": paired_slots(cases, arms, standard["repeats"], order_seed),
    }


def utc_time(value):
    if not isinstance(value, str) or "T" not in value or not value.endswith("Z"):
        raise ValueError("Journal timestamps must be ISO 8601 UTC ending in Z")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def slot_key(slot):
    identity = (slot["condition"], slot["trial"], slot["case_id"])
    return (slot["model"], *identity) if "model" in slot else identity


def audit_journal(schedule, journal, attempts):
    object_with_fields(journal, {"version", "schedule_sha256", "records"}, "journal")
    if type(journal["version"]) is not int or journal["version"] != 1:
        raise ValueError("Unsupported journal version")
    if journal["schedule_sha256"] != digest(schedule):
        raise ValueError("Journal belongs to a different schedule")
    rows, slots = journal["records"], schedule["slots"]
    if not isinstance(rows, list) or len(rows) != len(slots):
        raise ValueError(
            "Journal must include each scheduled attempt, including failures"
        )
    previous_end = None
    for slot, row in zip(slots, rows, strict=True):
        object_with_fields(row, slot.keys() | JOURNAL_FIELDS, "journal record")
        if digest({key: row[key] for key in slot}) != digest(slot):
            raise ValueError(
                f"Journal order or request differs at sequence {slot['sequence']}"
            )
        attempt = attempts[slot_key(slot)]
        if any(row[key] != attempt[key] for key in ("status", "provider_request_id")):
            raise ValueError(f"Journal outcome differs at sequence {slot['sequence']}")
        start, end = utc_time(row["started_at"]), utc_time(row["finished_at"])
        if end < start or (previous_end is not None and start < previous_end):
            raise ValueError(
                f"Journal timestamps overlap or reverse at sequence {slot['sequence']}"
            )
        previous_end = end


def audit(
    schedule,
    expected_digest,
    journal,
    standard,
    grounded,
    standard_transcript,
    grounded_transcript,
):
    schedule_digest = digest(schedule)
    if schedule_digest != expected_digest:
        raise ValueError("Schedule digest differs from the recorded digest")
    if not isinstance(schedule, dict) or "order_seed" not in schedule:
        raise ValueError("Schedule must be a JSON object with order_seed")
    rebuilt = make_schedule(standard, grounded, schedule["order_seed"])
    if digest(rebuilt) != schedule_digest:
        raise ValueError("Schedule does not match the plans and order seed")
    arms = {
        "standard": (standard, standard_transcript),
        "grounded": (grounded, grounded_transcript),
    }
    attempts, failures = {}, {}
    for condition, (plan, transcript) in arms.items():
        _, _, failures[condition] = validate_transcript(plan, transcript)
        for row in transcript["records"]:
            attempts[condition, row["trial"], row["case_id"]] = row
    check_disjoint_request_ids(standard_transcript, grounded_transcript)

    audit_journal(rebuilt, journal, attempts)
    slots = rebuilt["slots"]
    first_counts = defaultdict(Counter)
    for slot in slots[::2]:
        first_counts[slot["trial"]][slot["condition"]] += 1
    return {
        "version": 1,
        "method": METHOD,
        "schedule_sha256": schedule_digest,
        "journal_sha256": digest(journal),
        "plan_sha256": schedule["plan_sha256"],
        "transcript_sha256": {
            condition: digest(transcript) for condition, (_, transcript) in arms.items()
        },
        "source_kind": schedule["source_kind"],
        "verified_slots": len(slots),
        "failed_attempts": failures,
        "first_condition_counts_per_trial": {
            str(trial): dict(counts) for trial, counts in first_counts.items()
        },
        "provider_origin_verified": False,
        "journal_timestamps_authenticated": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    check = commands.add_parser("audit")
    for command in (plan, check):
        for flag in ("--standard-plan", "--grounded-plan", "--out"):
            command.add_argument(flag, required=True)
    plan.add_argument("--order-seed", type=int, required=True)
    for flag in (
        "--schedule",
        "--schedule-sha256",
        "--journal",
        "--standard-transcript",
        "--grounded-transcript",
    ):
        check.add_argument(flag, required=True)
    args = parser.parse_args()
    try:
        standard, grounded = (
            read_json(args.standard_plan),
            read_json(args.grounded_plan),
        )
        if args.command == "plan":
            result = make_schedule(standard, grounded, args.order_seed)
            write_json(args.out, result)
            print(digest(result))
        else:
            result = audit(
                read_json(args.schedule),
                args.schedule_sha256,
                read_json(args.journal),
                standard,
                grounded,
                read_json(args.standard_transcript),
                read_json(args.grounded_transcript),
            )
            write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
