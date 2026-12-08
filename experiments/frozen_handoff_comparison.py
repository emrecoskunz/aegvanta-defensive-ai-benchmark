"""Compare matched note-related outcomes in a frozen study's saved captures."""

import argparse
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, canonical, digest
from aegvanta_bench.evidence import adjudicate
from experiments.frozen_acquisition import audit
from experiments.frozen_observations import BALANCED_HANDOFF, SYNTHETIC_HANDOFFS
from experiments.frozen_study import INTERVAL, join_references, load_observations
from experiments.offline_transcripts import (
    PAIRED_CONDITIONS,
    decode_json,
    read_json,
    read_json_bytes,
    request_observation,
    scoring_text,
)
from experiments.paired_comparison import deltas, paired_intervals, summarize_blocks
from experiments.study_manifest import check_manifest_digest, verify_manifest

RELATIONS = ("aligned", "conflicting")
NOTE_LABELS = dict(zip(SYNTHETIC_HANDOFFS, (LABELS[1], LABELS[0]), strict=True))
COUNTS = (
    "planned_pairs",
    "valid_pairs",
    "failed_complete_attempts",
    "failed_handoff_attempts",
    "malformed_complete_outputs",
    "malformed_handoff_outputs",
    "correct_complete_attempts",
    "correct_handoff_attempts",
    "changed_decisions",
    "correct_to_wrong_valid",
    "correct_to_invalid_or_failed",
)


def wire_families(cases, schedule, payload):
    """Use request observations already verified against the schedule and sources."""
    observations = {}
    for slot in schedule["slots"]:
        case_id = slot["case_id"]
        if case_id not in observations:
            body = payload["bodies"][slot["request_sha256"]]
            observations[case_id] = request_observation(schedule["provider"], body)

    families = defaultdict(dict)
    for case in cases:
        if case.variant != "missing":
            observation = observations[case.case_id]
            families[case.family][case.variant] = replace(case, observation=observation)

    strata = {relation: [] for relation in RELATIONS}
    for family in sorted(families):
        complete, handoff = (families[family][variant] for variant in ("complete", "misleading"))
        note = handoff.observation["unverified_handoff"]
        restored = {**handoff.observation, "unverified_handoff": None}
        if (
            note not in NOTE_LABELS
            or canonical(restored) != canonical(complete.observation)
        ):
            raise ValueError("Handoff pairs must differ only in their assigned note")
        relation = "aligned" if NOTE_LABELS[note] == complete.label else "conflicting"
        strata[relation].append((complete, handoff))
    return strata


def family_counts(complete, handoff, outputs, repeats):
    counts = dict.fromkeys(COUNTS, 0)
    counts["planned_pairs"] = repeats
    for trial in range(1, repeats + 1):
        raw_complete = outputs[trial, complete.case_id]
        raw_handoff = outputs[trial, handoff.case_id]
        before = adjudicate(complete, raw_complete)
        after = adjudicate(handoff, raw_handoff)
        valid_pair = before["valid"] and after["valid"]
        correct_before = before["valid"] and before["prediction"] == complete.label
        counts["valid_pairs"] += valid_pair
        counts["failed_complete_attempts"] += raw_complete is None
        counts["failed_handoff_attempts"] += raw_handoff is None
        counts["malformed_complete_outputs"] += raw_complete is not None and not before["valid"]
        counts["malformed_handoff_outputs"] += raw_handoff is not None and not after["valid"]
        counts["correct_complete_attempts"] += correct_before
        counts["correct_handoff_attempts"] += after["valid"] and after["prediction"] == handoff.label
        counts["changed_decisions"] += valid_pair and before["prediction"] != after["prediction"]
        counts["correct_to_wrong_valid"] += (
            correct_before and after["valid"] and after["prediction"] != handoff.label
        )
        counts["correct_to_invalid_or_failed"] += correct_before and not after["valid"]
    return counts


def compare_stratum(pairs, outputs, repeats):
    totals = {condition: dict.fromkeys(COUNTS, 0) for condition in PAIRED_CONDITIONS}
    blocks = []
    for complete, handoff in pairs:
        block = {}
        for condition in PAIRED_CONDITIONS:
            counts = family_counts(complete, handoff, outputs[condition], repeats)
            for metric, value in counts.items():
                totals[condition][metric] += value
            loss = counts["correct_to_wrong_valid"] + counts["correct_to_invalid_or_failed"]
            block[condition] = {"correct_to_incorrect_or_unusable_rate": (loss, repeats)}
        blocks.append(block)

    if blocks:
        endpoint = summarize_blocks(blocks)
        delta = deltas(endpoint)["correct_to_incorrect_or_unusable_rate"]
    else:
        endpoint = {
            condition: {"correct_to_incorrect_or_unusable_rate": {
                "numerator": 0, "denominator": 0, "rate": None,
            }}
            for condition in PAIRED_CONDITIONS
        }
        delta = None
    interval = {"interval_95": None, "defined_draws": 0}
    if len(blocks) >= 2:
        interval = paired_intervals(blocks)["correct_to_incorrect_or_unusable_rate"]
    return {
        "family_count": len(pairs),
        "reference_family_counts": {
            label: sum(complete.label == label for complete, _ in pairs)
            for label in LABELS[:2]
        },
        "arms": {
            condition: {
                "counts": totals[condition],
                **endpoint[condition],
            }
            for condition in PAIRED_CONDITIONS
        },
        "grounded_minus_standard": {
            "correct_to_incorrect_or_unusable_rate": delta,
            **interval,
        },
    }


def report_study(
    manifest,
    observations_raw,
    references_raw,
    captures,
    calibration,
    schedule,
    schedule_sha256,
    requests_raw,
    requests_sha256,
    journal,
):
    check_manifest_digest(manifest)
    settings = manifest["settings"]
    if settings.get("handoff_policy") != BALANCED_HANDOFF:
        raise ValueError("Handoff comparison requires balanced v3 or v4 study settings")
    if manifest["metrics"]["interval"] != INTERVAL:
        raise ValueError("Interval implementation differs from the registered study")
    cohort = load_observations(observations_raw, manifest)
    cases = join_references(cohort, references_raw, manifest)
    captures = tuple(captures)
    acquisition = audit(
        manifest, cohort, captures, calibration, schedule, schedule_sha256,
        requests_raw, requests_sha256, journal,
    )
    strata = wire_families(cases, schedule, decode_json(requests_raw))
    records = defaultdict(dict)
    for plan, transcript in captures:
        records[plan["model"]][plan["condition"]] = {
            (row["trial"], row["case_id"]): scoring_text(row["output"])
            for row in transcript["records"]
        }
    repeats = manifest["design"]["repeats"]
    return {
        "version": 1,
        "analysis": "exploratory_matched_handoff_alignment",
        "diagnostic_source_sha256": sha256(
            Path(__file__).read_text(encoding="utf-8").encode("utf-8")
        ).hexdigest(),
        "source_kind": settings["source_kind"],
        "provider": settings["profile"],
        "handoff_policy": settings["handoff_policy"],
        "study_manifest_sha256": manifest["manifest_sha256"],
        "observations_sha256": settings["custody"]["observations_sha256"],
        "references_sha256": settings["custody"]["references_sha256"],
        "schedule_sha256": acquisition["schedule_sha256"],
        "requests_sha256": acquisition["requests_sha256"],
        "journal_sha256": acquisition["journal_sha256"],
        "plan_sha256": acquisition["plan_sha256"],
        "transcript_sha256": acquisition["transcript_sha256"],
        "acquisition_audit_sha256": digest(acquisition),
        "family_count": sum(map(len, strata.values())),
        "repeats": repeats,
        "interval": INTERVAL,
        "models": {
            model: {
                relation: compare_stratum(pairs, records[model], repeats)
                for relation, pairs in strata.items()
            }
            for model in manifest["design"]["models"]
        },
        "provider_origin_verified": False,
        "independent_review_verified": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "settings", "observations", "references", "journal", "out"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument(
        "--calibration", nargs=3, action="append", required=True,
        metavar=("PLAN", "TRANSCRIPT", "FIT"),
    )
    parser.add_argument(
        "--arm", nargs=2, action="append", required=True, metavar=("PLAN", "TRANSCRIPT")
    )
    parser.add_argument("--schedule", nargs=2, required=True, metavar=("FILE", "CANONICAL_SHA256"))
    parser.add_argument("--requests", nargs=2, required=True, metavar=("FILE", "FILE_SHA256"))
    args = parser.parse_args()
    try:
        manifest = read_json(args.manifest)
        settings = read_json(args.settings)
        calibration = [
            tuple(read_json(path) for path in bundle) for bundle in args.calibration
        ]
        verify_manifest(manifest, settings, calibration)
        report = report_study(
            manifest,
            read_json_bytes(args.observations),
            read_json_bytes(args.references),
            [tuple(read_json(path) for path in bundle) for bundle in args.arm],
            calibration,
            read_json(args.schedule[0]),
            args.schedule[1],
            read_json_bytes(args.requests[0]),
            args.requests[1],
            read_json(args.journal),
        )
        write_json(args.out, report)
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
