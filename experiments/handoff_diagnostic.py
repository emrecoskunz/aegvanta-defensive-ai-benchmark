"""Compare the two handoff texts on matched public development observations."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest, pilot_cases
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.metrics import rate
from aegvanta_bench.providers import PROMPTS, Mock
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED
from experiments.acquisition_order import audit_journal, slot_key
from experiments.frozen_observations import SYNTHETIC_HANDOFFS
from experiments.offline_transcripts import (
    ADAPTERS,
    SOURCE_KINDS,
    make_plan,
    normalize_capture_records,
    read_json,
    request_body,
    validate_transcript,
)
from experiments.paired_comparison import (
    correct,
    count_endpoints,
    deltas,
    paired_intervals,
    summarize_blocks,
)

METHOD = "paired_handoff_diagnostic_v1"
NOTES = ("suspected_unauthorized", "believed_routine")
PLAN_PARAMETERS = ("source_kind", "capture_id", "provider", "model", "condition", "repeats")


def development_pairs():
    complete = sorted(
        (case for case in pilot_cases("development") if case.variant == "complete"),
        key=lambda case: (digest(METHOD, case.family), case.family),
    )
    return [
        tuple(
            replace(
                case,
                case_id="H-" + digest(METHOD, case.case_id, note)[:20],
                observation={**case.observation, "unverified_handoff": wording},
            )
            for note, wording in zip(NOTES, SYNTHETIC_HANDOFFS, strict=True)
        )
        for case in complete
    ]


def build(
    source_kind, capture_id, provider, model, condition, repeats, *, output_token_cap=None
):
    plan = make_plan(
        source_kind,
        capture_id,
        provider,
        model,
        condition,
        repeats,
        output_token_cap=output_token_cap,
    )
    pairs = development_pairs()
    bodies = {
        case.case_id: request_body(
            provider, model, case.observation, condition, output_token_cap
        )
        for pair in pairs
        for case in pair
    }
    schedule = []
    ranked = list(enumerate(pairs))
    for trial in range(1, repeats + 1):
        ordered = sorted(
            ranked, key=lambda item: (digest(METHOD, trial, item[1][0].family), item[0])
        )
        for index, pair in ordered:
            start = (index + trial - 1) % 2
            schedule.extend(
                {"trial": trial, "case_id": pair[note].case_id, "note": NOTES[note]}
                for note in (start, 1 - start)
            )
    return {
        **plan,
        "method": METHOD,
        "execution_authorized": False,
        "requests": {key: digest(body) for key, body in bodies.items()},
        "schedule": schedule,
    }, bodies, pairs


def verify_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("Expected a paired development plan object")
    expected, bodies, pairs = build(
        *(plan[key] for key in PLAN_PARAMETERS), output_token_cap=plan.get("output_token_cap")
    )
    if digest(plan) != digest(expected):
        raise ValueError("Plan differs from the paired development diagnostic")
    return bodies, pairs


def request_payload(plan):
    bodies, _ = verify_plan(plan)
    return {"version": 1, "plan_sha256": digest(plan), "bodies": bodies}


def capture_schedule(plan):
    verify_plan(plan)
    return {
        "version": 1,
        "method": METHOD,
        "plan_sha256": digest(plan),
        "slots": [
            {
                **slot,
                "sequence": index,
                "model": plan["model"],
                "condition": plan["condition"],
                "request_sha256": plan["requests"][slot["case_id"]],
            }
            for index, slot in enumerate(plan["schedule"], 1)
        ],
    }


def audit_order(plan, transcript, journal, expected_schedule_sha256):
    schedule = capture_schedule(plan)
    schedule_sha256 = digest(schedule)
    if expected_schedule_sha256 != schedule_sha256:
        raise ValueError("Schedule digest differs from the recorded digest")
    _, declared_requests, failed = validate_transcript(plan, transcript)
    attempts = {
        slot_key({**row, "model": plan["model"], "condition": plan["condition"]}): row
        for row in transcript["records"]
    }
    audit_journal(schedule, journal, attempts)
    first_by_trial = defaultdict(Counter)
    for row in journal["records"][::2]:
        first_by_trial[str(row["trial"])][row["note"]] += 1
    return {
        "version": 1,
        "method": METHOD,
        "analysis": "declared_acquisition_order",
        "source_kind": plan["source_kind"],
        "schedule_sha256": schedule_sha256,
        "plan_sha256": schedule["plan_sha256"],
        "journal_sha256": digest(journal),
        "transcript_sha256": digest(transcript),
        "verified_slots": len(schedule["slots"]),
        "failed_attempts": failed,
        "declared_provider_request_ids": declared_requests,
        "declared_first_note_counts_per_trial": {
            trial: dict(counts) for trial, counts in first_by_trial.items()
        },
        "journal_timestamps_authenticated": False,
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
    }


def fixture(plan):
    _, pairs = verify_plan(plan)
    if plan["source_kind"] != "synthetic_fixture":
        raise ValueError("Fixture generation requires a synthetic plan")
    cases = {case.case_id: case for pair in pairs for case in pair}
    provider = Mock()
    records = []
    for slot in plan["schedule"]:
        case_id = slot["case_id"]
        records.append(
            {
                "trial": slot["trial"],
                "case_id": case_id,
                "request_sha256": plan["requests"][case_id],
                "status": "response",
                "output": provider.predict(cases[case_id].observation, plan["condition"]),
                "provider_request_id": None,
            }
        )
    return {"version": 1, "plan_sha256": digest(plan), "records": records}


def score(plan, transcript):
    _, pairs = verify_plan(plan)
    outcomes, declared_requests, failed = validate_transcript(plan, transcript)
    blocks = []
    correctness = Counter()
    validity = Counter()
    changed = 0
    for pair in pairs:
        trials = [
            [adjudicate(case, outcomes[trial, case.case_id]) for case in pair]
            for trial in range(1, plan["repeats"] + 1)
        ]
        for left, right in trials:
            correctness[correct(left), correct(right)] += 1
            validity[left["valid"], right["valid"]] += 1
            if left["valid"] and right["valid"]:
                changed += left["prediction"] != right["prediction"]
        blocks.append(
            {
                note: {
                    **count_endpoints(rows),
                    "evidence_supported_decision_rate": (
                        sum(row["decision_supported"] for row in rows), len(rows)
                    ),
                }
                for note, rows in zip(NOTES, zip(*trials, strict=True), strict=True)
            }
        )
    totals = summarize_blocks(blocks, NOTES)
    first = Counter(slot["note"] for slot in plan["schedule"][::2])
    scheduled_pairs = len(pairs) * plan["repeats"]
    valid_pairs = validity[True, True]
    unresolved = scheduled_pairs - valid_pairs
    return {
        "version": 1,
        "method": METHOD,
        "partition": plan["partition"],
        "source_kind": plan["source_kind"],
        "provider": plan["provider"],
        "model": plan["model"],
        "condition": plan["condition"],
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "families": len(pairs),
        "repeats": plan["repeats"],
        "scheduled_pairs": scheduled_pairs,
        "valid_pairs": valid_pairs,
        "failed_attempts": failed,
        "declared_provider_request_ids": declared_requests,
        "planned_first_note_counts": dict(first),
        "paired_decisions": {
            "changed": changed,
            "change_rate_among_valid_pairs": rate(changed, valid_pairs),
            "validity": {
                "both_valid": valid_pairs,
                "suspected_unauthorized_only": validity[True, False],
                "believed_routine_only": validity[False, True],
                "neither_valid": validity[False, False],
            },
            "scheduled_change_rate_bounds": {
                "scheduled_pairs": scheduled_pairs,
                "unresolved_pairs": unresolved,
                "lower": rate(changed, scheduled_pairs),
                "upper": rate(changed + unresolved, scheduled_pairs),
            },
            "both_correct": correctness[True, True],
            "suspected_unauthorized_only_correct": correctness[True, False],
            "believed_routine_only_correct": correctness[False, True],
            "neither_correct": correctness[False, False],
        },
        "by_note": totals,
        "difference_direction": "believed_routine_minus_suspected_unauthorized",
        "differences": deltas(totals, NOTES),
        "paired_intervals": {
            "method": "family_block_percentile",
            "seed": DEFAULT_SEED,
            "draws": DEFAULT_DRAWS,
            "endpoints": paired_intervals(blocks, NOTES),
        },
        "provider_origin_verified": False,
        "independent_review_verified": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--source-kind", required=True, choices=SOURCE_KINDS)
    plan.add_argument("--capture-id", required=True)
    plan.add_argument("--provider", required=True, choices=ADAPTERS)
    plan.add_argument("--model", required=True)
    plan.add_argument("--condition", required=True, choices=PROMPTS)
    plan.add_argument("--repeats", default=1, type=int)
    plan.add_argument("--output-token-cap", type=int)
    requests = sub.add_parser("requests")
    schedule = sub.add_parser("schedule")
    mock = sub.add_parser("fixture")
    normalize = sub.add_parser("normalize")
    normalize.add_argument("--capture", required=True)
    compare = sub.add_parser("score")
    compare.add_argument("--transcript", required=True)
    audit = sub.add_parser("audit-order")
    audit.add_argument("--transcript", required=True)
    audit.add_argument("--journal", required=True)
    audit.add_argument("--schedule-sha256", required=True)
    for command in (requests, schedule, mock, normalize, compare, audit):
        command.add_argument("--plan", required=True)
    for command in (plan, requests, schedule, mock, normalize, compare, audit):
        command.add_argument("--out", required=True)

    args = parser.parse_args()
    try:
        if args.command == "plan":
            result, _, _ = build(
                *(getattr(args, key) for key in PLAN_PARAMETERS),
                output_token_cap=args.output_token_cap,
            )
        else:
            plan = read_json(args.plan)
            if args.command == "requests":
                result = request_payload(plan)
            elif args.command == "schedule":
                result = capture_schedule(plan)
            elif args.command == "fixture":
                result = fixture(plan)
            elif args.command == "normalize":
                verify_plan(plan)
                result = normalize_capture_records(plan, read_json(args.capture))
            elif args.command == "audit-order":
                result = audit_order(
                    plan,
                    read_json(args.transcript),
                    read_json(args.journal),
                    args.schedule_sha256,
                )
            else:
                result = score(plan, read_json(args.transcript))
        write_json(args.out, result)
    except (KeyError, OSError, RecursionError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
