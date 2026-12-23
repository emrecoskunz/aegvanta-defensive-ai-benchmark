"""Exactly enumerate family-block cutoff refits on saved public calibration slots."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations_with_replacement
from math import factorial, prod

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest
from aegvanta_bench.metrics import fit_threshold
from experiments.calibration_sensitivity import MAX_EMPIRICAL_RISK, decisions
from experiments.capture_calibration import MATCHED_FIELDS, OPTIONAL_REQUEST_FIELDS
from experiments.offline_transcripts import adjudicated_trials, read_json


def refit_distribution(rows):
    by_family = defaultdict(list)
    by_label = defaultdict(list)
    for row in rows:
        by_family[row["family"]].append(row)
        by_label[row["truth"]].append(row)
    families = sorted(by_family)
    count = len(families)
    if count < 2:
        raise ValueError("Family refits require at least two calibration families")
    escalations = defaultdict(list)
    for row in by_label[LABELS[1]]:
        escalations[row["family"]].append(row)

    distributions = {False: Counter(), True: Counter()}
    omitted_resamples = Counter()
    false_closure_resamples = Counter()
    permutations = factorial(count)
    full_cutoff = fit_threshold(rows, MAX_EMPIRICAL_RISK)
    weight_vectors = 0
    for sample in combinations_with_replacement(families, count):
        included = Counter(sample)
        multiplicity = permutations // prod(factorial(n) for n in included.values())
        fit = [row for family in sample for row in by_family[family]]
        has_escalation = any(family in escalations for family in included)
        cutoff = fit_threshold(fit, MAX_EMPIRICAL_RISK)
        distributions[has_escalation][cutoff] += multiplicity
        weight_vectors += 1
        omitted = [
            row
            for family, slots in escalations.items()
            if family not in included
            for row in slots
        ]
        if omitted:
            omitted_resamples[has_escalation] += multiplicity
            if any(
                accepted and row["prediction"] == LABELS[0]
                for row, accepted in decisions(omitted, cutoff)
            ):
                false_closure_resamples[has_escalation] += multiplicity

    scope = {}
    for has_escalation, cutoffs in distributions.items():
        support = (
            "with_escalation_family" if has_escalation else "without_escalation_family"
        )
        scope[support] = {
            "resamples": sum(cutoffs.values()),
            "resamples_differing_from_full_fit": sum(
                n for cutoff, n in cutoffs.items() if cutoff != full_cutoff
            ),
            "refit_cutoffs": [
                {"threshold": cutoff, "resamples": cutoffs[cutoff]}
                for cutoff in sorted(cutoffs, key=lambda cutoff: (cutoff is None, cutoff))
            ],
            "resamples_with_an_omitted_escalation_family": omitted_resamples[
                has_escalation
            ],
            "resamples_with_a_false_closure_in_omitted_escalations": (
                false_closure_resamples[has_escalation]
            ),
        }
    return {
        "max_empirical_risk": MAX_EMPIRICAL_RISK,
        "full_fit_cutoff": full_cutoff,
        "planned_support_by_label": {
            label: {
                "slots": len(by_label[label]),
                "families": len({row["family"] for row in by_label[label]}),
                "families_with_a_valid_slot": len(
                    {row["family"] for row in by_label[label] if row["valid"]}
                ),
            }
            for label in LABELS
        },
        "family_resampling": {
            "families_per_resample": count,
            "ordered_resamples": count**count,
            "distinct_weight_vectors": weight_vectors,
            **scope,
        },
    }


def capture_report(plan, transcript):
    trials, _, failed = adjudicated_trials(plan, transcript, partition="calibration")
    return {
        "version": 1,
        "analysis": "exploratory_exact_calibration_family_refits",
        "partition": plan["partition"],
        **{field: plan[field] for field in MATCHED_FIELDS},
        **{field: plan[field] for field in OPTIONAL_REQUEST_FIELDS if field in plan},
        "calibration_sha256": plan["calibration_sha256"],
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "trials": len(trials),
        "failed_attempts": failed,
        "provider_origin_verified": False,
        "iid_sampling_established": False,
        "api_calls_this_command": 0,
        **refit_distribution([row for trial in trials for row in trial]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration-plan", required=True)
    parser.add_argument("--calibration-transcript", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        result = capture_report(
            read_json(args.calibration_plan), read_json(args.calibration_transcript)
        )
        write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
