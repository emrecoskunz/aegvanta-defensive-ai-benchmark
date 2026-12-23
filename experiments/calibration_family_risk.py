"""Bound false benign closure risk under an explicit family-sampling assumption."""

import argparse
import math
from collections import Counter

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest
from aegvanta_bench.metrics import rate
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED
from experiments.calibration_sensitivity import decisions, support
from experiments.capture_calibration import MATCHED_FIELDS
from experiments.offline_transcripts import (
    PAIRED_CONDITIONS,
    adjudicated_trials,
    read_json,
)
from experiments.paired_comparison import deltas, paired_intervals, summarize_blocks

CUTOFFS = (0.0, 0.5, 0.7, 0.8, 0.9, 0.95)
ALPHA = 0.05
REFERENCE_RISK = 0.10
FALSE_CLOSURE = "false_benign_closure"
ESCALATED = "escalated_without_false_closure"
DEFERRED = "all_required_slots_deferred"
FAMILY_STATUSES = (FALSE_CLOSURE, ESCALATED, DEFERRED)
FAMILY_COUNT_FIELDS = {
    FALSE_CLOSURE: "families_with_false_benign_closure",
    ESCALATED: "families_escalated_without_false_closure",
    DEFERRED: "families_with_all_required_slots_deferred",
}
FAMILY_PAIR_INTERVAL = {
    "method": "paired_family_block_percentile",
    "confidence_level": 1 - ALPHA,
    "simultaneous": False,
    "iid_sampling_established": False,
    "draws": DEFAULT_DRAWS,
    "seed": DEFAULT_SEED,
}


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


def family_statuses(selected):
    statuses = {}
    for row, accepted in selected:
        if row["truth"] != LABELS[1]:
            continue
        family = row["family"]
        statuses.setdefault(family, DEFERRED)
        if accepted and row["prediction"] == LABELS[0]:
            statuses[family] = FALSE_CLOSURE
        elif accepted and statuses[family] == DEFERRED:
            statuses[family] = ESCALATED
    return statuses


def summarize_family_outcomes(statuses, cutoff, *, alpha):
    counts = Counter(statuses.values())
    families = len(statuses)
    false_closures = counts[FALSE_CLOSURE]
    upper = one_sided_upper(false_closures, families, alpha)
    return {
        "confidence_cutoff": cutoff,
        "escalation_required_families": families,
        **{field: counts[name] for name, field in FAMILY_COUNT_FIELDS.items()},
        "observed_false_closure_rate": rate(false_closures, families),
        "one_sided_simultaneous_upper_bound_if_iid": upper,
        "bound_at_or_below_reference_risk": upper is not None
        and upper <= REFERENCE_RISK,
    }


def family_outcomes(rows, cutoff, *, alpha=ALPHA / len(CUTOFFS)):
    return summarize_family_outcomes(
        family_statuses(decisions(rows, cutoff)), cutoff, alpha=alpha
    )


def paired_family_outcomes(standard, grounded):
    if standard.keys() != grounded.keys():
        raise ValueError("Escalation-required families differ across paired arms")
    pairs = [(standard[family], grounded[family]) for family in sorted(standard)]
    transitions = Counter(pairs)
    blocks = [
        {
            condition: {name: (status == name, 1) for name in FAMILY_STATUSES}
            for condition, status in zip(PAIRED_CONDITIONS, pair, strict=True)
        }
        for pair in pairs
    ]
    return {
        "escalation_required_families": len(pairs),
        "delta_direction": "grounded_minus_standard",
        "transitions_standard_to_grounded": {
            left: {right: transitions[left, right] for right in FAMILY_STATUSES}
            for left in FAMILY_STATUSES
        },
        "rate_deltas": deltas(summarize_blocks(blocks))
        if blocks
        else dict.fromkeys(FAMILY_STATUSES),
        "intervals": {
            **FAMILY_PAIR_INTERVAL,
            "rate_deltas": paired_intervals(blocks)
            if len(blocks) >= 2
            else {
                name: {"interval_95": None, "defined_draws": 0}
                for name in FAMILY_STATUSES
            },
        },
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
