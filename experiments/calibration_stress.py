"""Stress a public pilot cutoff on balanced, matched calibration controls."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest, pilot_cases
from aegvanta_bench.metrics import fit_threshold
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import OFFLINE, evaluate, protocol_hash
from experiments.calibration_sensitivity import (
    MAX_EMPIRICAL_RISK,
    decisions,
    summarize_selection,
    support,
)
from experiments.evidence_join_controls import (
    AXES,
    cue_audit,
    matched_cases,
    public_pilot_rows,
)

DESIGN = "public_calibration_matched_joins_v1"


def reference_inputs(root):
    observations, fingerprint = public_pilot_rows(root, "calibration")
    cases = pilot_cases("calibration")
    expected = [
        {"case_id": case.case_id, "observation": case.observation} for case in cases
    ]
    if observations != expected:
        raise ValueError("Calibration export does not match the generated public pilot")
    return cases, fingerprint


def stress_cases(cases):
    complete = [case for case in cases if case.variant == "complete"]
    families = {case.family for case in cases}
    templates, _ = cue_audit([case.observation for case in complete])
    if len(templates) != len(families) or len(templates) != len(complete):
        raise ValueError("Each calibration family needs one decisive complete template")
    return [
        replace(case, family=source.family)
        for source, template in zip(complete, templates, strict=True)
        for axis in AXES
        for case in matched_cases(template, axis)
    ]


def summarize(rows, cutoff_by_family):
    groups = defaultdict(list)
    by_axis = defaultdict(list)
    for row in rows:
        groups[row["family"]].append(row)
    for family, assigned in groups.items():
        for row, accepted in decisions(assigned, cutoff_by_family[family]):
            by_axis[row["variant"]].append((row, accepted))
    selected = [entry for entries in by_axis.values() for entry in entries]
    return {
        "pooled": summarize_selection(selected),
        "by_join_axis": {axis: summarize_selection(by_axis[axis]) for axis in AXES},
    }


def report(root, provider, condition):
    original, fingerprint = reference_inputs(root)
    constructed = stress_cases(original)
    original_rows = evaluate(original, OFFLINE[provider](), condition)
    controls = evaluate(constructed, OFFLINE[provider](), condition)
    families = sorted({case.family for case in original})
    fixed = fit_threshold(original_rows, MAX_EMPIRICAL_RISK)
    held_family_cutoffs = {}
    for family in families:
        training = [row for row in original_rows if row["family"] != family]
        held_family_cutoffs[family] = {
            "threshold": fit_threshold(training, MAX_EMPIRICAL_RISK),
            "fit_support": support(training),
        }
    reference_counts = Counter(row["truth"] for row in controls)
    return {
        "version": 1,
        "analysis": DESIGN,
        "partition": "pilot/calibration",
        "provider": provider,
        "condition": condition,
        "provenance": "mock_fixture" if provider == "mock" else "deterministic_rule",
        "real_model_evaluated": False,
        "api_calls": 0,
        "registered_cutoff_changed": False,
        "stress_controls_used_for_fitting": False,
        "independent_final_test": False,
        "protocol_sha256": protocol_hash(),
        "calibration_export_sha256": fingerprint,
        "controls_and_references_sha256": digest(
            [
                (
                    case.family,
                    case.variant,
                    case.case_id,
                    case.observation,
                    case.label,
                    case.required_ids,
                )
                for case in constructed
            ]
        ),
        "original_fit_support": support(original_rows),
        "stress_support": support(controls),
        "stress_reference_counts": {label: reference_counts[label] for label in LABELS},
        "fixed_original_fit": {
            "threshold": fixed,
            **summarize(controls, dict.fromkeys(families, fixed)),
        },
        "exclude_source_family_from_fit": {
            "fits": held_family_cutoffs,
            **summarize(
                controls,
                {
                    family: value["threshold"]
                    for family, value in held_family_cutoffs.items()
                },
            ),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=OFFLINE, required=True)
    parser.add_argument("--condition", choices=PROMPTS, default="grounded")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        write_json(args.out, report(root, args.provider, args.condition))
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
