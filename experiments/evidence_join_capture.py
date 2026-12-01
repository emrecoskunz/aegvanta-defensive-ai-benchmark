"""Prepare and compare offline provider captures for matched development joins."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import protocol_hash
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED
from experiments.evidence_join_controls import DESIGN, development_controls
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
    validate_output_token_cap,
)
from experiments.paired_comparison import deltas, paired_intervals, summarize_blocks
from experiments.provider_capture import identifier

PARTITION = "pilot/development/matched_evidence_joins"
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
    "development_sha256",
    "development_observations_sha256",
    "control_references_sha256",
}


def load_controls(root):
    by_axis, _, fingerprint = development_controls(root)
    return [case for cases in by_axis.values() for case in cases], fingerprint


def capture_plan(controls, settings):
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
    bodies = {
        case.case_id: request_body(provider, model, case.observation, condition, cap)
        for case in cases
    }
    plan = {
        "version": 2,
        "design": DESIGN,
        "partition": PARTITION,
        **settings,
        "protocol_sha256": protocol_hash(),
        "prompt_sha256": digest(PROMPTS[condition]),
        "development_observations_sha256": fingerprint,
        "development_sha256": digest(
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
    object_with_fields(plan, FIELDS, "join capture plan")
    expected, requests = capture_plan(controls, {key: plan[key] for key in SETTINGS})
    if digest(expected) != digest(plan):
        raise ValueError("Plan does not match the public development join controls")
    return requests


def score_capture(controls, plan, raw, recorded_sha256):
    verify_plan(controls, plan)
    if sha256(raw).hexdigest() != recorded_sha256:
        raise ValueError("Capture file differs from its recorded SHA-256")
    capture = decode_json(raw)
    transcript = normalize_capture_records(plan, capture)
    cases, _ = controls
    by_id = {case.case_id: case for case in cases}
    scored = {}
    for row in transcript["records"]:
        slot = row["trial"], row["case_id"]
        result = adjudicate(by_id[row["case_id"]], row["output"])
        result["acquisition_failed"] = row["status"] == "failed"
        scored[slot] = result
    body_ids = {
        row["response"]["id"]
        for row in capture["records"]
        if row["response"] is not None
    }
    return scored, transcript, body_ids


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


def compare(controls, standard, grounded):
    standard_plan, _, _ = standard
    grounded_plan, _, _ = grounded
    check_plan_pair(standard_plan, grounded_plan)
    left, right = (score_capture(controls, *arm) for arm in (standard, grounded))
    check_disjoint_request_ids(left[1], right[1])
    if not left[2].isdisjoint(right[2]):
        raise ValueError("A saved response body ID is reused across the two join arms")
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
    requests_parser = sub.add_parser("requests")
    requests_parser.add_argument("--plan", required=True)
    comparison = sub.add_parser("compare")
    for name in PAIRED_CONDITIONS:
        comparison.add_argument(
            "--" + name, nargs=3, required=True, metavar=("PLAN", "CAPTURE", "SHA256")
        )
    for command in (plan_parser, requests_parser, comparison):
        command.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        controls = load_controls(Path(__file__).resolve().parents[1])
        if args.command == "plan":
            result, _ = capture_plan(
                controls, {key: getattr(args, key) for key in SETTINGS}
            )
        elif args.command == "requests":
            result = verify_plan(controls, read_json(args.plan))
        else:
            arms = [
                (read_json(plan), read_json_bytes(raw), checksum)
                for plan, raw, checksum in (args.standard, args.grounded)
            ]
            result = compare(controls, *arms)
        write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
