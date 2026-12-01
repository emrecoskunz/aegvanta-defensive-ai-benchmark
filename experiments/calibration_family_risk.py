"""Bound false benign closure risk under an explicit family-sampling assumption."""

import argparse
import math

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest
from aegvanta_bench.metrics import rate
from experiments.calibration_sensitivity import decisions, support
from experiments.capture_calibration import MATCHED_FIELDS
from experiments.offline_transcripts import adjudicated_trials, read_json

CUTOFFS = (0.0, 0.5, 0.7, 0.8, 0.9, 0.95)
ALPHA = 0.05
REFERENCE_RISK = 0.10


def one_sided_upper(errors, families, alpha):
    """Invert the binomial CDF for one-sided Clopper–Pearson coverage."""
    if not families:
        return None
    if errors == families:
        return 1.0

    lower, upper = 0.0, 1.0
    for _ in range(60):
        probability = (lower + upper) / 2
        cdf = math.fsum(
            math.comb(families, count)
            * probability**count
            * (1 - probability) ** (families - count)
            for count in range(errors + 1)
        )
        if cdf > alpha:
            lower = probability
        else:
            upper = probability
    return upper


def family_outcomes(rows, cutoff, *, alpha=ALPHA / len(CUTOFFS)):
    required = {row["family"] for row in rows if row["truth"] == LABELS[1]}
    false_closures, escalated = set(), set()
    for row, accepted in decisions(rows, cutoff):
        if not accepted or row["truth"] != LABELS[1]:
            continue
        if row["prediction"] == LABELS[0]:
            false_closures.add(row["family"])
        else:
            escalated.add(row["family"])

    upper = one_sided_upper(len(false_closures), len(required), alpha)
    return {
        "confidence_cutoff": cutoff,
        "escalation_required_families": len(required),
        "families_with_false_benign_closure": len(false_closures),
        "families_escalated_without_false_closure": len(escalated - false_closures),
        "families_with_all_required_slots_deferred": len(
            required - (false_closures | escalated)
        ),
        "observed_false_closure_rate": rate(len(false_closures), len(required)),
        "one_sided_simultaneous_upper_bound_if_iid": upper,
        "bound_at_or_below_reference_risk": upper is not None
        and upper <= REFERENCE_RISK,
    }


def capture_report(plan, transcript):
    trials, _, failed = adjudicated_trials(plan, transcript, partition="calibration")
    rows = [row for trial in trials for row in trial]
    return {
        "version": 1,
        "analysis": "exploratory_calibration_family_false_closure",
        "partition": plan["partition"],
        **{key: plan[key] for key in MATCHED_FIELDS},
        "calibration_sha256": plan["calibration_sha256"],
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        "iid_sampling_established": False,
        "trial_count": len(trials),
        "failed_attempts": failed,
        "invalid_slots_including_failures": sum(not row["valid"] for row in rows),
        "support": support(rows),
        "simultaneous_confidence_level": 1 - ALPHA,
        "multiplicity_adjustment": "bonferroni_over_fixed_cutoffs_within_arm",
        "illustrative_reference_risk": REFERENCE_RISK,
        "operating_points": [family_outcomes(rows, threshold) for threshold in CUTOFFS],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration-plan", required=True)
    parser.add_argument("--calibration-transcript", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        report = capture_report(
            read_json(args.calibration_plan), read_json(args.calibration_transcript)
        )
        write_json(args.out, report)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
