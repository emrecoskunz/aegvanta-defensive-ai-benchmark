"""Audit threshold fitting on the public pilot calibration families."""

import argparse
from collections import defaultdict

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest, pilot_cases
from aegvanta_bench.metrics import fit_threshold, operating_point, rate
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import OFFLINE, evaluate, protocol_hash

MAX_EMPIRICAL_RISK = 0.1


def support(rows):
    escalation = [row for row in rows if row["truth"] == LABELS[1]]
    return {
        "cases": len(rows),
        "families": len({row["family"] for row in rows}),
        "escalation_required_cases": len(escalation),
        "escalation_required_families": len({row["family"] for row in escalation}),
    }


def decisions(rows, threshold):
    # Use the same selection rule as the released runner for each adjudicated row.
    return [(row, bool(operating_point((row,), threshold)["accepted"])) for row in rows]


def summarize_selection(selected):
    accepted = [row for row, is_accepted in selected if is_accepted]
    errors = sum(row["truth"] != row["prediction"] for row in accepted)
    required = [(row, yes) for row, yes in selected if row["truth"] == LABELS[1]]
    escalated = sum(yes and row["prediction"] == LABELS[1] for row, yes in required)
    false_benign = sum(yes and row["prediction"] == LABELS[0] for row, yes in required)
    deferred = sum(not yes for _, yes in required)
    return {
        "cases": len(selected),
        "accepted": len(accepted),
        "coverage": rate(len(accepted), len(selected)),
        "errors": errors,
        "selective_risk": rate(errors, len(accepted)),
        "escalation_required": len(required),
        "correct_escalations": escalated,
        "escalation_recall": rate(escalated, len(required)),
        "false_benign_closures": false_benign,
        "false_benign_closure_rate": rate(false_benign, len(required)),
        "deferred_escalations": deferred,
    }


def diagnose(rows):
    families = defaultdict(list)
    for row in rows:
        families[row["family"]].append(row)
    if len(families) < 2:
        raise ValueError("Sensitivity requires at least two calibration families")
    threshold = fit_threshold(rows, MAX_EMPIRICAL_RISK)
    folds, out_of_fold = [], []
    for family in sorted(families):
        fit = [row for row in rows if row["family"] != family]
        validation = families[family]
        cutoff = fit_threshold(fit, MAX_EMPIRICAL_RISK)
        selected = decisions(validation, cutoff)
        out_of_fold.extend(selected)
        folds.append(
            {
                "omitted_family": family,
                "fit_support": support(fit),
                "validation_support": support(validation),
                "threshold": cutoff,
                "validation": summarize_selection(selected),
            }
        )
    return {
        "max_empirical_risk": MAX_EMPIRICAL_RISK,
        "unthresholded": summarize_selection(decisions(rows, 0.0)),
        "in_sample": {
            "fit_and_score_on_same_rows": True,
            "fit_support": support(rows),
            "threshold": threshold,
            "evaluation": summarize_selection(decisions(rows, threshold)),
        },
        "leave_one_family_out": {
            "independent_final_test": False,
            "distinct_thresholds": sorted(
                {fold["threshold"] for fold in folds if fold["threshold"] is not None}
            ),
            "folds_deferring_all": sum(fold["threshold"] is None for fold in folds),
            "folds_without_escalation_in_fit": sum(
                not fold["fit_support"]["escalation_required_families"]
                for fold in folds
            ),
            "pooled_evaluation": summarize_selection(out_of_fold),
            "folds": folds,
        },
    }


def report(provider, condition):
    cases = pilot_cases("calibration")
    rows = evaluate(cases, OFFLINE[provider](), condition)
    return {
        "version": 1,
        "analysis": "pilot_calibration_family_sensitivity",
        "partition": "pilot/calibration",
        "provider": provider,
        "condition": condition,
        "provenance": "mock_fixture" if provider == "mock" else "deterministic_rule",
        "real_model_evaluated": False,
        "api_calls": 0,
        "protocol_sha256": protocol_hash(),
        "dataset_sha256": digest(
            [
                (case.case_id, case.observation, case.label, case.required_ids)
                for case in cases
            ]
        ),
        **diagnose(rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=OFFLINE, required=True)
    parser.add_argument("--condition", choices=PROMPTS, default="grounded")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        write_json(args.out, report(args.provider, args.condition))
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
