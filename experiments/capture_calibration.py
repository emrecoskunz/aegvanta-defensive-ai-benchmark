"""Fit the pilot confidence cutoff from a saved calibration capture."""

import argparse

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from experiments.calibration_sensitivity import decisions, diagnose, summarize_selection
from experiments.offline_transcripts import (
    adjudicated_trials,
    check_disjoint_request_ids,
    read_json,
)

MATCHED_FIELDS = (
    "provider",
    "model",
    "condition",
    "source_kind",
    "protocol_sha256",
    "prompt_sha256",
)


def fit_capture(plan, transcript):
    trials, request_ids, failed = adjudicated_trials(
        plan, transcript, partition="calibration"
    )
    rows = [row for trial in trials for row in trial]
    return {
        "version": 1,
        "analysis": "pilot_capture_calibration",
        "fit_partition": plan["partition"],
        "capture_id": plan["capture_id"],
        **{key: plan[key] for key in MATCHED_FIELDS},
        **(
            {"output_token_cap": plan["output_token_cap"]}
            if "output_token_cap" in plan
            else {}
        ),
        "calibration_sha256": plan["calibration_sha256"],
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "trial_count": len(trials),
        "declared_provider_request_ids": request_ids,
        "failed_attempts": failed,
        "invalid_outputs": sum(not row["valid"] for row in rows),
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        **diagnose(rows),
    }


def transfer_capture(fit, calibration_plan, calibration_transcript, plan, transcript):
    expected_fit = fit_capture(calibration_plan, calibration_transcript)
    if digest(fit) != digest(expected_fit):
        raise ValueError("Fit receipt differs from the verified calibration capture")

    trials, request_ids, failed = adjudicated_trials(plan, transcript)
    if plan["capture_id"] == expected_fit["capture_id"]:
        raise ValueError("Calibration and development need separate capture IDs")
    for key in MATCHED_FIELDS:
        if plan[key] != expected_fit[key]:
            raise ValueError(f"Calibration and development captures disagree on {key}")
    if plan.get("output_token_cap") != expected_fit.get("output_token_cap"):
        raise ValueError(
            "Calibration and development captures disagree on output_token_cap"
        )
    check_disjoint_request_ids(calibration_transcript, transcript)
    fitted_families = {
        fold["omitted_family"] for fold in expected_fit["leave_one_family_out"]["folds"]
    }
    rows = [row for trial in trials for row in trial]
    if fitted_families & {row["family"] for row in rows}:
        raise ValueError("Evaluation families overlap the fitted families")

    threshold = expected_fit["in_sample"]["threshold"]
    return {
        "version": 1,
        "analysis": "exploratory_development_threshold_transfer",
        "fit_sha256": digest(expected_fit),
        "fit_partition": expected_fit["fit_partition"],
        "partition": plan["partition"],
        "capture_id": plan["capture_id"],
        **{key: plan[key] for key in MATCHED_FIELDS},
        **(
            {"output_token_cap": plan["output_token_cap"]}
            if "output_token_cap" in plan
            else {}
        ),
        "development_sha256": plan["development_sha256"],
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "threshold": threshold,
        "trial_count": len(trials),
        "declared_provider_request_ids": request_ids,
        "failed_attempts": failed,
        "invalid_outputs": sum(not row["valid"] for row in rows),
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        "unthresholded": summarize_selection(decisions(rows, 0.0)),
        "evaluation": summarize_selection(decisions(rows, threshold)),
        "trials": [
            {
                "trial": index,
                "evaluation": summarize_selection(decisions(trial, threshold)),
            }
            for index, trial in enumerate(trials, 1)
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    fit = sub.add_parser("fit")
    transfer = sub.add_parser("transfer")
    for command in (fit, transfer):
        command.add_argument("--calibration-plan", required=True)
        command.add_argument("--calibration-transcript", required=True)
        command.add_argument("--out", required=True)
    transfer.add_argument("--fit-receipt", required=True)
    transfer.add_argument("--development-plan", required=True)
    transfer.add_argument("--development-transcript", required=True)
    args = parser.parse_args()
    try:
        plan = read_json(args.calibration_plan)
        transcript = read_json(args.calibration_transcript)
        if args.command == "fit":
            result = fit_capture(plan, transcript)
        else:
            result = transfer_capture(
                read_json(args.fit_receipt),
                plan,
                transcript,
                read_json(args.development_plan),
                read_json(args.development_transcript),
            )
        write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
