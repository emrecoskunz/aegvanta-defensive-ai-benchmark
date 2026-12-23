"""Replay saved calibration and matched stress captures without a transport."""

import argparse
from collections import Counter
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest
from aegvanta_bench.metrics import rate
from experiments.calibration_sensitivity import decisions, support
from experiments.calibration_stress import summarize
from experiments.capture_calibration import MATCHED_FIELDS, fit_capture
from experiments.evidence_join_capture import (
    CALIBRATION_STRESS,
    decode_locked_capture,
    load_controls,
    response_ids,
    score_capture,
)
from experiments.offline_transcripts import (
    check_disjoint_request_ids,
    normalize_capture,
    read_json,
    read_json_bytes,
)


ESCALATION_OUTCOMES = (
    "correct_escalation",
    "false_benign_closure",
    "model_abstention",
    "below_cutoff_deferral",
    "no_cutoff_deferral",
    "acquisition_failed",
    "invalid_output",
)
UNAVAILABLE = ("acquisition_failed", "invalid_output")


def escalation_outcomes(rows, cutoffs):
    """Separate operating outcomes and bound the effect of unavailable decisions."""
    counts = dict.fromkeys(ESCALATION_OUTCOMES, 0)
    unavailable_with_cutoff = 0
    for row in rows:
        if row["truth"] != LABELS[1]:
            continue
        cutoff = cutoffs[row["family"]]
        if row["acquisition_failed"]:
            outcome = "acquisition_failed"
        elif not row["valid"]:
            outcome = "invalid_output"
        elif row["prediction"] == LABELS[2]:
            outcome = "model_abstention"
        elif cutoff is None:
            outcome = "no_cutoff_deferral"
        else:
            ((_, accepted),) = decisions((row,), cutoff)
            if not accepted:
                outcome = "below_cutoff_deferral"
            elif row["prediction"] == LABELS[1]:
                outcome = "correct_escalation"
            else:
                outcome = "false_benign_closure"
        counts[outcome] += 1
        unavailable_with_cutoff += cutoff is not None and outcome in UNAVAILABLE
    planned = sum(counts.values())
    return {
        "planned_escalation_slots": planned,
        "observed_counts": counts,
        "unavailable_with_active_cutoff": unavailable_with_cutoff,
        "hypothetical_valid_replacements_at_fixed_cutoffs": {
            outcome: {
                "lower_count": counts[outcome],
                "upper_count": counts[outcome] + unavailable_with_cutoff,
                "lower_rate": rate(counts[outcome], planned),
                "upper_rate": rate(counts[outcome] + unavailable_with_cutoff, planned),
            }
            for outcome in ("correct_escalation", "false_benign_closure")
        },
    }


def replay(controls, calibration, recorded_fit, stress):
    calibration_plan, calibration_raw, calibration_sha = calibration
    stress_plan, _, stress_sha = stress
    if (
        not isinstance(calibration_plan, dict)
        or calibration_plan.get("partition") != "pilot/calibration"
    ):
        raise ValueError("Use an original public pilot calibration plan")
    if (
        not isinstance(stress_plan, dict)
        or stress_plan.get("design") != CALIBRATION_STRESS
    ):
        raise ValueError("Use a public calibration stress capture plan")
    if calibration_plan["capture_id"] == stress_plan["capture_id"]:
        raise ValueError("Calibration and stress require separate capture IDs")
    for field in (*MATCHED_FIELDS, "output_token_cap"):
        if calibration_plan.get(field) != stress_plan.get(field):
            raise ValueError(f"Calibration and stress captures disagree on {field}")

    capture = decode_locked_capture(calibration_raw, calibration_sha)
    calibration_transcript = normalize_capture(
        calibration_plan, capture, partition="calibration"
    )
    verified_fit = fit_capture(calibration_plan, calibration_transcript)
    if digest(recorded_fit) != digest(verified_fit):
        raise ValueError("Fit receipt differs from the verified calibration capture")
    scored, stress_transcript, stress_body_ids = score_capture(controls, *stress)
    check_disjoint_request_ids(calibration_transcript, stress_transcript)
    if not response_ids(capture).isdisjoint(stress_body_ids):
        raise ValueError("Calibration and stress reuse a provider response body ID")
    rows = list(scored.values())
    families = {row["family"] for row in rows}
    folds = {
        entry["omitted_family"]: entry
        for entry in verified_fit["leave_one_family_out"]["folds"]
    }
    if families != folds.keys():
        raise ValueError(
            "Stress controls and calibration fit use different source families"
        )
    threshold = verified_fit["in_sample"]["threshold"]
    fixed_cutoffs = dict.fromkeys(families, threshold)
    excluded_cutoffs = {family: fold["threshold"] for family, fold in folds.items()}
    reference_counts = Counter(row["truth"] for row in rows)
    return {
        "version": 1,
        "analysis": "exploratory_saved_calibration_stress",
        "fit_partition": calibration_plan["partition"],
        "stress_partition": stress_plan["partition"],
        **{field: stress_plan[field] for field in MATCHED_FIELDS},
        "output_token_cap": stress_plan["output_token_cap"],
        "calibration_handoff_policy": calibration_plan.get("handoff_policy"),
        "stress_handoff_policy": "no_handoff",
        "calibration": {
            "capture_id": calibration_plan["capture_id"],
            "plan_sha256": digest(calibration_plan),
            "capture_file_sha256": calibration_sha,
            "fit_sha256": digest(verified_fit),
            "repeats": calibration_plan["repeats"],
            "failed_attempts": verified_fit["failed_attempts"],
            "fit_support": verified_fit["in_sample"]["fit_support"],
        },
        "stress": {
            "capture_id": stress_plan["capture_id"],
            "plan_sha256": digest(stress_plan),
            "capture_file_sha256": stress_sha,
            "transcript_sha256": digest(stress_transcript),
            "calibration_export_sha256": stress_plan["calibration_export_sha256"],
            "control_references_sha256": stress_plan["control_references_sha256"],
            "repeats": stress_plan["repeats"],
            "failed_attempts": sum(row["acquisition_failed"] for row in rows),
            "invalid_outputs": sum(not row["valid"] for row in rows),
            "support": support(rows),
            "reference_counts": {label: reference_counts[label] for label in LABELS},
        },
        "fixed_original_fit": {
            "threshold": threshold,
            **summarize(rows, fixed_cutoffs),
            "escalation_outcomes": escalation_outcomes(rows, fixed_cutoffs),
        },
        "exclude_source_family_from_fit": {
            **summarize(rows, excluded_cutoffs),
            "escalation_outcomes": escalation_outcomes(rows, excluded_cutoffs),
            "fits": {
                family: {field: fold[field] for field in ("threshold", "fit_support")}
                for family, fold in folds.items()
            },
        },
        "stress_controls_used_for_fitting": False,
        "independent_final_test": False,
        "registered_cutoff_changed": False,
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in ("calibration", "stress"):
        parser.add_argument(
            f"--{arm}", nargs=3, required=True, metavar=("PLAN", "CAPTURE", "SHA256")
        )
    parser.add_argument("--fit-receipt", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        calibration, stress = [
            (read_json(plan), read_json_bytes(capture), checksum)
            for plan, capture, checksum in (args.calibration, args.stress)
        ]
        result = replay(
            load_controls(root, CALIBRATION_STRESS),
            calibration,
            read_json(args.fit_receipt),
            stress,
        )
        write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
