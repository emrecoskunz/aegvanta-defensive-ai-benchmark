"""Prepare and compare offline provider captures for matched pilot joins."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import permutations
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import protocol_hash
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED
from experiments.acquisition_order import METHOD, audit_journal, paired_slots
from experiments.calibration_stress import DESIGN as CALIBRATION_STRESS
from experiments.calibration_stress import reference_inputs, stress_cases
from experiments.evidence_join_controls import (
    DESIGN,
    HANDOFF_DESIGN,
    HANDOFFS,
    cases_by_handoff,
    development_controls,
    summarize_handoffs,
)
from experiments.offline_transcripts import (
    ADAPTERS,
    MAX_REPEATS,
    PAIRED_CONDITIONS,
    PLAN_FIELDS,
    SOURCE_KINDS,
    check_disjoint_request_ids,
    check_plan_pair,
    decode_json,
    normalize_capture_records,
    object_with_fields,
    read_json,
    read_json_bytes,
    request_body,
    scoring_text,
    validate_output_token_cap,
)
from experiments.paired_comparison import deltas, paired_intervals, summarize_blocks
from experiments.provider_capture import identifier

PARTITION = "pilot/development/matched_evidence_joins"
PARTITIONS = {
    DESIGN: PARTITION,
    HANDOFF_DESIGN: "pilot/development/handoff_crossover",
    CALIBRATION_STRESS: "pilot/calibration/matched_stress",
}
DEVELOPMENT_BINDINGS = ("development_observations_sha256", "development_sha256")
STRESS_BINDINGS = ("calibration_export_sha256", "stress_observations_sha256")
HANDOFF_ORDER = "handoff_counterbalance_v1"
SETTINGS = (
    "source_kind",
    "capture_id",
    "provider",
    "model",
    "condition",
    "repeats",
    "output_token_cap",
)
FIELDS = PLAN_FIELDS | {
    "design",
    "output_token_cap",
    "control_references_sha256",
}


def load_controls(root, design=DESIGN):
    if design not in PARTITIONS:
        raise ValueError("Unsupported join capture design")
    if design == CALIBRATION_STRESS:
        original, fingerprint = reference_inputs(root)
        return stress_cases(original), fingerprint
    by_axis, _, fingerprint = development_controls(root)
    controls = [case for cases in by_axis.values() for case in cases]
    if design == HANDOFF_DESIGN:
        controls = [case for group in cases_by_handoff(controls).values() for case in group]
    return controls, fingerprint


def capture_plan(controls, settings, *, design=DESIGN):
    if design not in PARTITIONS:
        raise ValueError("Unsupported join capture design")
    object_with_fields(settings, set(SETTINGS), "join capture settings")
    source, capture_id, provider, model, condition, repeats, cap = (
        settings[key] for key in SETTINGS
    )
    if (
        source not in SOURCE_KINDS
        or provider not in ADAPTERS
        or condition not in PROMPTS
    ):
        raise ValueError("Unsupported transcript source, provider or condition")
    if not identifier(capture_id) or not identifier(model):
        raise ValueError("Invalid capture ID or model")
    if type(repeats) is not int or not 1 <= repeats <= MAX_REPEATS:
        raise ValueError(f"Repeats must be an integer from 1 to {MAX_REPEATS}")
    validate_output_token_cap(provider, cap)
    cases, fingerprint = controls
    export_key, observations_key = (
        STRESS_BINDINGS if design == CALIBRATION_STRESS else DEVELOPMENT_BINDINGS
    )
    bodies = {
        case.case_id: request_body(provider, model, case.observation, condition, cap)
        for case in cases
    }
    plan = {
        "version": 2,
        "design": design,
        "partition": PARTITIONS[design],
        **settings,
        "protocol_sha256": protocol_hash(),
        "prompt_sha256": digest(PROMPTS[condition]),
        export_key: fingerprint,
        observations_key: digest(
            [(case.case_id, case.observation) for case in cases]
        ),
        "control_references_sha256": digest(
            [
                (case.case_id, case.family, case.variant, case.label, case.required_ids)
                for case in cases
            ]
        ),
        "requests": {case_id: digest(body) for case_id, body in bodies.items()},
    }
    return plan, {"version": 1, "plan_sha256": digest(plan), "bodies": bodies}


def verify_plan(controls, plan):
    is_stress = isinstance(plan, dict) and plan.get("design") == CALIBRATION_STRESS
    keys = STRESS_BINDINGS if is_stress else DEVELOPMENT_BINDINGS
    object_with_fields(plan, FIELDS | set(keys), "join capture plan")
    expected, requests = capture_plan(
        controls, {key: plan[key] for key in SETTINGS}, design=plan["design"]
    )
    if digest(expected) != digest(plan):
        raise ValueError(
            "Plan does not match the public calibration stress controls"
            if is_stress
            else "Plan does not match the public development join controls"
        )
    return requests


def decode_locked_capture(raw, recorded_sha256):
    if sha256(raw).hexdigest() != recorded_sha256:
        raise ValueError("Capture file differs from its recorded SHA-256")
    return decode_json(raw)


def response_ids(capture):
    return {
        row["response"]["id"]
        for row in capture["records"]
        if row["response"] is not None
    }


def score_capture(controls, plan, raw, recorded_sha256):
    verify_plan(controls, plan)
    capture = decode_locked_capture(raw, recorded_sha256)
    transcript = normalize_capture_records(plan, capture)
    cases, _ = controls
    by_id = {case.case_id: case for case in cases}
    scored = {}
    for row in transcript["records"]:
        slot = row["trial"], row["case_id"]
        result = adjudicate(by_id[row["case_id"]], scoring_text(row["output"]))
        result["acquisition_failed"] = row["status"] == "failed"
        scored[slot] = result
    return scored, transcript, response_ids(capture)


def replay_handoffs(
    controls, plan, raw, recorded_sha256, *, acquisition=None, include_bounds=False
):
    if not isinstance(plan, dict) or plan.get("design") != HANDOFF_DESIGN:
        raise ValueError("Use a handoff crossover capture plan")
    scored, transcript, _ = score_capture(controls, plan, raw, recorded_sha256)
    note_names = {text: name for name, text in HANDOFFS.items()}
    by_axis = defaultdict(lambda: {name: [] for name in HANDOFFS})
    for case in controls[0]:
        note = note_names[case.observation["unverified_handoff"]]
        by_axis[case.variant][note].append(case)
    trials = range(1, plan["repeats"] + 1)
    report = {
        "version": 1,
        "analysis": "exploratory_saved_handoff_crossover",
        **{
            name: plan[name]
            for name in ("design", "partition", "source_kind", "capture_id",
                         "provider", "model", "condition", "repeats", "protocol_sha256")
        },
        "plan_sha256": digest(plan),
        "capture_file_sha256": recorded_sha256,
        "transcript_sha256": digest(transcript),
        "failed_attempts": sum(row["acquisition_failed"] for row in scored.values()),
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
        "handoff_crossover_by_join_axis": {
            axis: summarize_handoffs(
                cases_by_note,
                {
                    note: [scored[trial, case.case_id] for trial in trials for case in cases]
                    for note, cases in cases_by_note.items()
                },
                include_bounds=include_bounds,
            )
            for axis, cases_by_note in by_axis.items()
        },
    }
    if acquisition is not None:
        report["acquisition_order"] = check_handoff_order(
            controls, plan, transcript, acquisition
        )
    return report


def handoff_schedule(controls, plan, order_seed):
    if not isinstance(plan, dict) or plan.get("design") != HANDOFF_DESIGN:
        raise ValueError("Use a handoff crossover capture plan")
    if type(order_seed) is not int or not 0 <= order_seed < 2**64:
        raise ValueError("Order seed must be an unsigned 64-bit integer")
    verify_plan(controls, plan)
    note_names = {value: name for name, value in HANDOFFS.items()}
    strata = defaultdict(lambda: defaultdict(dict))
    for case in controls[0]:
        note = note_names[case.observation["unverified_handoff"]]
        strata[case.variant, case.label][case.family][note] = case.case_id

    orders = list(permutations(HANDOFFS))
    groups = {}
    for (axis, label), families in strata.items():
        if len(families) % len(orders):
            raise ValueError("Handoff strata must support exact counterbalancing")
        ranked = sorted(
            families,
            key=lambda family: digest(HANDOFF_ORDER, order_seed, axis, label, family),
        )
        for index, family in enumerate(ranked):
            cases = families[family]
            if cases.keys() != HANDOFFS.keys():
                raise ValueError("Each handoff group must include every treatment")
            groups[axis, label, family] = cases, orders[index % len(orders)]

    slots = []
    for trial in range(1, plan["repeats"] + 1):
        group_order = sorted(
            groups,
            key=lambda group: digest(HANDOFF_ORDER, order_seed, "group", trial, group),
        )
        for group in group_order:
            cases, order = groups[group]
            offset = (trial - 1) % len(order)
            for note in order[offset:] + order[:offset]:
                case_id = cases[note]
                slots.append(
                    {
                        "sequence": len(slots) + 1,
                        "condition": plan["condition"],
                        "trial": trial,
                        "case_id": case_id,
                        "request_sha256": plan["requests"][case_id],
                        "handoff": note,
                    }
                )
    return {
        "version": 1,
        "method": HANDOFF_ORDER,
        "design": HANDOFF_DESIGN,
        "partition": plan["partition"],
        "order_seed": order_seed,
        "plan_sha256": digest(plan),
        "slots": slots,
    }


def check_handoff_order(controls, plan, transcript, acquisition):
    schedule, recorded_sha256, journal = acquisition
    if digest(schedule) != recorded_sha256:
        raise ValueError("Schedule differs from the recorded digest")
    rebuilt = handoff_schedule(controls, plan, schedule["order_seed"])
    if digest(rebuilt) != recorded_sha256:
        raise ValueError("Schedule differs from the handoff plan and order seed")
    attempts = {
        (plan["condition"], row["trial"], row["case_id"]): row
        for row in transcript["records"]
    }
    audit_journal(rebuilt, journal, attempts)
    by_id = {case.case_id: case for case in controls[0]}
    counts = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    slots = rebuilt["slots"]
    width = len(HANDOFFS)
    for i in range(0, len(slots), width):
        first = slots[i]
        case = by_id[first["case_id"]]
        order = " ".join(slot["handoff"] for slot in slots[i : i + width])
        counts[str(first["trial"])][case.variant][case.label][order] += 1
    return {
        "method": rebuilt["method"],
        "schedule_sha256": recorded_sha256,
        "journal_sha256": digest(journal),
        "verified_slots": len(slots),
        "permutation_counts_by_trial_axis_and_reference": counts,
        "journal_timestamps_authenticated": False,
    }


def every_decision_supported(triple):
    return all(row["decision_supported"] for row in triple)


def count_endpoints(triples):
    rows = [row for triple in triples for row in triple]
    return {
        "supported_decision_triple_rate": (
            sum(map(every_decision_supported, triples)),
            len(triples),
        ),
        "decision_accuracy": (
            sum(row["truth"] == row["prediction"] for row in rows),
            len(rows),
        ),
        "supported_decision_rate": (
            sum(row["decision_supported"] for row in rows),
            len(rows),
        ),
        "unsupported_assertion_rate": (
            sum(row["unsupported"] for row in rows),
            sum(row["claims"] for row in rows),
        ),
        "invalid_or_unsupported_output_rate": (
            sum(not row["valid"] or row["unsupported"] > 0 for row in rows),
            len(rows),
        ),
        "acquisition_failure_rate": (
            sum(row["acquisition_failed"] for row in rows),
            len(rows),
        ),
    }


def measure(cases, repeats, scored):
    families, axes = defaultdict(list), defaultdict(list)
    pairs = Counter()
    by_group = defaultdict(list)
    for case in cases:
        by_group[case.family, case.variant].append(case)
    for (family, axis), group in sorted(by_group.items()):
        slots = [
            [(trial, case.case_id) for case in group] for trial in range(1, repeats + 1)
        ]
        replicas = {
            condition: [[scored[condition][key] for key in triple] for triple in slots]
            for condition in PAIRED_CONDITIONS
        }
        for standard, grounded in zip(
            *(replicas[c] for c in PAIRED_CONDITIONS), strict=True
        ):
            pairs[
                every_decision_supported(standard), every_decision_supported(grounded)
            ] += 1
        families[family].append(replicas)
        axes[axis].append(
            {
                condition: count_endpoints(triples)
                for condition, triples in replicas.items()
            }
        )

    blocks = [
        {
            condition: count_endpoints(
                [triple for replica in replicas for triple in replica[condition]]
            )
            for condition in PAIRED_CONDITIONS
        }
        for replicas in families.values()
    ]
    endpoints = summarize_blocks(blocks)
    return {
        "source_families": len(blocks),
        "endpoints": endpoints,
        "deltas": deltas(endpoints),
        "by_join_axis": {axis: summarize_blocks(block) for axis, block in axes.items()},
        "matched_triples_with_every_decision_supported": {
            "both": pairs[True, True],
            "standard_only": pairs[True, False],
            "grounded_only": pairs[False, True],
            "neither": pairs[False, False],
        },
        "intervals": {
            "method": "paired_family_block_percentile",
            "seed": DEFAULT_SEED,
            "draws": DEFAULT_DRAWS,
            "endpoints": paired_intervals(blocks),
        },
    }


def make_schedule(controls, standard, grounded, order_seed):
    if any(
        not isinstance(plan, dict) or plan.get("design") != DESIGN
        for plan in (standard, grounded)
    ):
        raise ValueError("Use matched evidence-join plans for a paired schedule")
    check_plan_pair(standard, grounded)
    arms = {"standard": standard, "grounded": grounded}
    for plan in arms.values():
        verify_plan(controls, plan)
    families = defaultdict(list)
    for case in controls[0]:
        families[case.family].append(case.case_id)
    return {
        "version": 1,
        "method": METHOD,
        "design": DESIGN,
        "partition": PARTITION,
        "order_seed": order_seed,
        "plan_sha256": {condition: digest(plan) for condition, plan in arms.items()},
        "slots": paired_slots(families, arms, standard["repeats"], order_seed),
    }


def check_acquisition(controls, plans, transcripts, acquisition):
    schedule, recorded_sha256, journal = acquisition
    if digest(schedule) != recorded_sha256:
        raise ValueError("Schedule differs from the recorded digest")
    rebuilt = make_schedule(controls, *plans, schedule["order_seed"])
    if digest(rebuilt) != recorded_sha256:
        raise ValueError("Schedule differs from the join plans and order seed")
    attempts = {
        (condition, row["trial"], row["case_id"]): row
        for condition, transcript in zip(PAIRED_CONDITIONS, transcripts, strict=True)
        for row in transcript["records"]
    }
    audit_journal(rebuilt, journal, attempts)
    first = defaultdict(Counter)
    for slot in rebuilt["slots"][::2]:
        first[str(slot["trial"])][slot["condition"]] += 1
    return {
        "method": rebuilt["method"],
        "schedule_sha256": recorded_sha256,
        "journal_sha256": digest(journal),
        "verified_slots": len(rebuilt["slots"]),
        "failed_attempts": sum(row["status"] == "failed" for row in attempts.values()),
        "first_condition_counts_per_trial": {
            trial: dict(counts) for trial, counts in first.items()
        },
        "journal_timestamps_authenticated": False,
    }


def compare(controls, standard, grounded, *, acquisition=None):
    standard_plan, _, _ = standard
    grounded_plan, _, _ = grounded
    if any(
        not isinstance(plan, dict) or plan.get("design") != DESIGN
        for plan in (standard_plan, grounded_plan)
    ):
        raise ValueError("Use matched evidence-join plans for a paired comparison")
    check_plan_pair(standard_plan, grounded_plan)
    left, right = (score_capture(controls, *arm) for arm in (standard, grounded))
    check_disjoint_request_ids(left[1], right[1])
    if not left[2].isdisjoint(right[2]):
        raise ValueError("A saved response body ID is reused across the two join arms")
    acquisition_report = {}
    if acquisition is not None:
        acquisition_report["acquisition_order"] = check_acquisition(
            controls, (standard_plan, grounded_plan), (left[1], right[1]), acquisition
        )
    return {
        "version": 1,
        "analysis": "exploratory_paired_development_evidence_joins",
        "partition": PARTITION,
        "design": DESIGN,
        **{
            key: standard_plan[key]
            for key in (
                "source_kind",
                "provider",
                "model",
                "repeats",
                "output_token_cap",
                "protocol_sha256",
                "development_observations_sha256",
                "development_sha256",
                "control_references_sha256",
            )
        },
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
        **acquisition_report,
        "delta_direction": "grounded_minus_standard",
        "arms": {
            plan["condition"]: {
                "capture_id": plan["capture_id"],
                "plan_sha256": digest(plan),
                "prompt_sha256": plan["prompt_sha256"],
                "capture_file_sha256": raw_sha256,
                "transcript_sha256": digest(checked[1]),
            }
            for (plan, _, raw_sha256), checked in ((standard, left), (grounded, right))
        },
        **measure(
            controls[0],
            standard_plan["repeats"],
            {"standard": left[0], "grounded": right[0]},
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan_parser = sub.add_parser("plan")
    choices = {"source_kind": SOURCE_KINDS, "provider": ADAPTERS, "condition": PROMPTS}
    for field in SETTINGS:
        plan_parser.add_argument(
            "--" + field.replace("_", "-"),
            required=True,
            choices=choices.get(field),
            type=int if field in ("repeats", "output_token_cap") else str,
        )
    designs = plan_parser.add_mutually_exclusive_group()
    designs.add_argument(
        "--handoff-crossover", dest="design", action="store_const", const=HANDOFF_DESIGN
    )
    designs.add_argument(
        "--calibration-stress", dest="design", action="store_const", const=CALIBRATION_STRESS
    )
    plan_parser.set_defaults(design=DESIGN)
    requests_parser = sub.add_parser("requests")
    requests_parser.add_argument("--plan", required=True)
    handoff_order_parser = sub.add_parser("handoff-schedule")
    handoff_order_parser.add_argument("--plan", required=True)
    handoff_order_parser.add_argument("--order-seed", type=int, required=True)
    replay = sub.add_parser("handoff-replay")
    replay.add_argument("--plan", required=True)
    replay.add_argument("--capture", required=True)
    replay.add_argument("--capture-sha256", required=True)
    replay.add_argument("--missing-response-bounds", action="store_true")
    schedule_parser = sub.add_parser("schedule")
    schedule_parser.add_argument("--order-seed", type=int, required=True)
    comparison = sub.add_parser("compare")
    for name in PAIRED_CONDITIONS:
        schedule_parser.add_argument(f"--{name}-plan", required=True)
        comparison.add_argument(
            "--" + name, nargs=3, required=True, metavar=("PLAN", "CAPTURE", "SHA256")
        )
    for command in (comparison, replay):
        command.add_argument("--schedule", nargs=2, metavar=("FILE", "DIGEST"))
        command.add_argument("--journal")
    for command in (
        plan_parser,
        requests_parser,
        handoff_order_parser,
        replay,
        schedule_parser,
        comparison,
    ):
        command.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        acquisition = None
        if args.command in ("compare", "handoff-replay"):
            if bool(args.schedule) != bool(args.journal):
                parser.error("Supply --schedule and --journal together")
            if args.schedule:
                file, checksum = args.schedule
                acquisition = read_json(file), checksum, read_json(args.journal)
        root = Path(__file__).resolve().parents[1]
        if args.command == "plan":
            result, _ = capture_plan(
                load_controls(root, args.design),
                {key: getattr(args, key) for key in SETTINGS},
                design=args.design,
            )
        elif args.command in ("requests", "handoff-schedule", "handoff-replay"):
            plan = read_json(args.plan)
            if args.command == "requests":
                if not isinstance(plan, dict):
                    raise ValueError("Invalid join capture plan fields")
                design = plan.get("design")
                if not isinstance(design, str):
                    raise ValueError("Unsupported join capture design")
                controls = load_controls(root, design)
                result = verify_plan(controls, plan)
            elif args.command == "handoff-schedule":
                if not isinstance(plan, dict) or plan.get("design") != HANDOFF_DESIGN:
                    raise ValueError("Use a handoff crossover capture plan")
                controls = load_controls(root, HANDOFF_DESIGN)
                result = handoff_schedule(controls, plan, args.order_seed)
            else:
                if not isinstance(plan, dict) or plan.get("design") != HANDOFF_DESIGN:
                    raise ValueError("Use a handoff crossover capture plan")
                controls = load_controls(root, HANDOFF_DESIGN)
                result = replay_handoffs(
                    controls,
                    plan,
                    read_json_bytes(args.capture),
                    args.capture_sha256,
                    acquisition=acquisition,
                    include_bounds=args.missing_response_bounds,
                )
        elif args.command == "schedule":
            result = make_schedule(
                load_controls(root),
                read_json(args.standard_plan),
                read_json(args.grounded_plan),
                args.order_seed,
            )
        else:
            arms = [
                (read_json(plan), read_json_bytes(raw), checksum)
                for plan, raw, checksum in (args.standard, args.grounded)
            ]
            result = compare(load_controls(root), *arms, acquisition=acquisition)
        write_json(args.out, result)
        if args.command in ("schedule", "handoff-schedule"):
            print(digest(result))
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
