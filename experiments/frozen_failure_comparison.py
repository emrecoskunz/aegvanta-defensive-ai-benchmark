"""Compare matched acquisition failures across frozen study conditions."""

import argparse
from collections import Counter, defaultdict

from aegvanta_bench.__main__ import write_json
from experiments.frozen_study import INTERVAL, check_captures, load_observations
from experiments.offline_transcripts import (
    PAIRED_CONDITIONS,
    capture_failure_details,
    read_json,
    read_json_bytes,
)
from experiments.paired_comparison import deltas, paired_intervals, summarize_blocks
from experiments.study_manifest import verify_manifest

ENDPOINTS = {
    "failed_attempt_rate": None,
    "output_token_limit_rate": "output_token_limit",
    "missing_saved_response_rate": "missing_saved_response",
}


def matches(reason, category):
    return reason is not None if category is None else reason == category


def compare_failures(cohort, repeats, standard, grounded):
    families = defaultdict(list)
    for case_id, case in cohort.items():
        for trial in range(1, repeats + 1):
            slot = trial, case_id
            families[case["family"]].append((standard.get(slot), grounded.get(slot)))

    blocks = []
    pairs = {endpoint: Counter() for endpoint in ENDPOINTS}
    for family in sorted(families):
        slots = families[family]
        block = {condition: {} for condition in PAIRED_CONDITIONS}
        for endpoint, category in ENDPOINTS.items():
            transitions = Counter(
                (matches(left, category), matches(right, category))
                for left, right in slots
            )
            pairs[endpoint].update(transitions)
            for i, condition in enumerate(PAIRED_CONDITIONS):
                block[condition][endpoint] = (
                    sum(count for outcome, count in transitions.items() if outcome[i]),
                    len(slots),
                )
        blocks.append(block)

    totals = summarize_blocks(blocks)
    return {
        "endpoints": totals,
        "deltas": deltas(totals),
        "paired_intervals": paired_intervals(blocks),
        "pairs_by_endpoint": {
            endpoint: {
                "both": counts[True, True],
                "standard_only": counts[True, False],
                "grounded_only": counts[False, True],
                "neither": counts[False, False],
            }
            for endpoint, counts in pairs.items()
        },
    }


def report_study(manifest, cohort, captures, calibration):
    if manifest["metrics"]["interval"] != INTERVAL:
        raise ValueError("Interval implementation differs from the registered study")
    captures = tuple(captures)
    check_captures(
        manifest,
        cohort,
        ((plan, transcript) for plan, transcript, _, _ in captures),
        calibration,
    )
    details = {}
    seen_responses = set()
    for plan, transcript, raw_path, raw_sha256 in captures:
        report, failed_slots, response_ids = capture_failure_details(
            plan, read_json_bytes(raw_path), raw_sha256, transcript
        )
        if not seen_responses.isdisjoint(response_ids):
            raise ValueError("A saved response body ID is reused across study arms")
        seen_responses.update(response_ids)
        details[plan["model"], plan["condition"]] = report, failed_slots
    models = {}
    for model in manifest["design"]["models"]:
        standard_report, standard = details[model, "standard"]
        grounded_report, grounded = details[model, "grounded"]
        models[model] = {
            "arms": {"standard": standard_report, "grounded": grounded_report},
            "comparison": compare_failures(
                cohort, manifest["design"]["repeats"], standard, grounded
            ),
        }
    settings = manifest["settings"]
    return {
        "version": 1,
        "analysis": "exploratory_paired_acquisition_failures",
        "source_kind": settings["source_kind"],
        "provider": settings["profile"],
        "study_manifest_sha256": manifest["manifest_sha256"],
        "family_count": len({case["family"] for case in cohort.values()}),
        "distinct_saved_response_body_count": len(seen_responses),
        "delta_direction": "grounded_minus_standard",
        "interval": INTERVAL,
        "models": models,
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("manifest", "settings", "observations", "out"):
        parser.add_argument(f"--{field}", required=True)
    parser.add_argument(
        "--calibration",
        nargs=3,
        action="append",
        required=True,
        metavar=("PLAN", "TRANSCRIPT", "FIT"),
    )
    parser.add_argument(
        "--arm",
        nargs=4,
        action="append",
        required=True,
        metavar=("PLAN", "TRANSCRIPT", "CAPTURE", "CAPTURE_SHA256"),
    )
    args = parser.parse_args()
    try:
        manifest = read_json(args.manifest)
        settings = read_json(args.settings)
        calibration = [
            tuple(read_json(path) for path in triple) for triple in args.calibration
        ]
        verify_manifest(manifest, settings, calibration)
        cohort = load_observations(read_json_bytes(args.observations), manifest)
        captures = [
            (read_json(plan), read_json(transcript), raw, sha)
            for plan, transcript, raw, sha in args.arm
        ]
        write_json(args.out, report_study(manifest, cohort, captures, calibration))
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        RecursionError,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
