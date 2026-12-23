"""Compare two review policies on the same saved public development responses."""

import argparse
import random
from collections import Counter, defaultdict
from dataclasses import replace

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, pilot_cases
from aegvanta_bench.evidence import (
    adjudicate, applicable_signal, event_id, parse_prediction, supports,
)
from aegvanta_bench.metrics import operating_point, rate
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED, percentile_interval
from experiments.capture_calibration import transfer_capture
from experiments.offline_transcripts import (
    pilot_request_observations,
    read_json,
    validate_transcript,
)

POLICIES = ("confidence_only", "confidence_and_typed_claims")
DECISION_PREDICATES = {
    LABELS[0]: "control_permits_logon",
    LABELS[1]: "control_restricts_logon",
}
ENDPOINTS = {
    "coverage": ("accepted", "planned"),
    "selective_label_risk": ("accepted_label_errors", "accepted"),
    "unsupported_output_rate_among_accepted": ("accepted_unsupported", "accepted"),
    "supported_decisions_over_planned": ("accepted_supported_decisions", "planned"),
    "escalation_recall": ("accepted_correct_escalations", "escalation_required"),
    "false_benign_closure_rate": ("accepted_false_closures", "escalation_required"),
}


def claim_deferral_reason(prediction, observation):
    """Check a schema-valid decisive prediction against the observation."""
    claims = prediction["claims"]
    if any(not supports(claim, observation) for claim in claims):
        return "unsupported_claim"
    predicates = {claim["predicate"] for claim in claims}
    if predicates.issuperset(DECISION_PREDICATES.values()):
        return "conflicting_control_claims"
    expected = DECISION_PREDICATES[prediction["decision"]]
    if expected not in predicates:
        return "missing_decision_claim"
    opposite = next(value for value in DECISION_PREDICATES.values() if value != expected)
    events = {event["id"]: event for event in observation["evidence"]}
    logon_ids = {
        citation
        for claim in claims if claim["predicate"] == expected
        for citation in claim["evidence_ids"] if event_id(events[citation]) == 4624
    }
    control = observation["control_in_scope"]
    if any(
        applicable_signal(events[logon_id], record, control) == opposite
        for logon_id in logon_ids
        for record in events.values()
    ):
        return "conflicting_control_evidence"
    return None


def count_selection(counts, row, accepted):
    counts["planned"] += 1
    requires_escalation = row["truth"] == LABELS[1]
    counts["escalation_required"] += requires_escalation
    if accepted:
        counts["accepted"] += 1
        counts["accepted_label_errors"] += row["truth"] != row["prediction"]
        counts["accepted_unsupported"] += row["unsupported"] > 0
        counts["accepted_supported_decisions"] += row["decision_supported"]
        counts["accepted_correct_escalations"] += (
            requires_escalation and row["prediction"] == LABELS[1]
        )
        counts["accepted_false_closures"] += (
            requires_escalation and row["prediction"] == LABELS[0]
        )


def summarize(blocks):
    totals = [Counter(), Counter()]
    for block in blocks:
        for total, counts in zip(totals, block, strict=True):
            total.update(counts)
    return {
        policy: {
            name: {
                "numerator": counts[numerator],
                "denominator": counts[denominator],
                "rate": rate(counts[numerator], counts[denominator]),
            }
            for name, (numerator, denominator) in ENDPOINTS.items()
        }
        for policy, counts in zip(POLICIES, totals, strict=True)
    }


def differences(points):
    before, after = (points[policy] for policy in POLICIES)
    changes = {}
    for name in ENDPOINTS:
        left, right = before[name]["rate"], after[name]["rate"]
        changes[name] = None if left is None or right is None else right - left
    return changes


def paired_intervals(blocks):
    rng = random.Random(DEFAULT_SEED)
    samples = defaultdict(list)
    for _ in range(DEFAULT_DRAWS):
        sample = rng.choices(blocks, k=len(blocks))
        for name, change in differences(summarize(sample)).items():
            if change is not None:
                samples[name].append(change)
    return {
        "method": "paired_family_block_percentile",
        "seed": DEFAULT_SEED,
        "draws": DEFAULT_DRAWS,
        "endpoints": {
            name: {
                "interval_95": percentile_interval(samples[name]),
                "defined_draws": len(samples[name]),
            }
            for name in ENDPOINTS
        },
    }


def compare(fit, calibration_plan, calibration_transcript, plan, transcript):
    transfer = transfer_capture(
        fit, calibration_plan, calibration_transcript, plan, transcript
    )
    threshold = transfer["threshold"]
    outputs, _, failures = validate_transcript(plan, transcript)
    cases = pilot_cases("development")
    if "distractor_policy" in plan:
        observations = pilot_request_observations(
            cases, plan["handoff_policy"], distractor_policy=plan["distractor_policy"]
        )
        cases = [replace(case, observation=observations[case.case_id]) for case in cases]
    groups = defaultdict(lambda: (Counter(), Counter()))
    deferred = Counter()
    for trial in range(1, plan["repeats"] + 1):
        for case in cases:
            raw = outputs[trial, case.case_id]
            row = adjudicate(case, raw)
            base = operating_point((row,), threshold)["accepted"] == 1
            reason = (
                claim_deferral_reason(parse_prediction(raw), case.observation)
                if base
                else None
            )
            if reason is not None:
                deferred[reason] += 1
            before, after = groups[case.family]
            count_selection(before, row, base)
            count_selection(after, row, base and reason is None)
    blocks = [groups[family] for family in sorted(groups)]
    policies = summarize(blocks)
    return {
        "version": 1,
        "analysis": "exploratory_development_decision_gate",
        **{
            key: transfer[key]
            for key in (
                "partition",
                "source_kind",
                "provider",
                "model",
                "condition",
                "protocol_sha256",
                "prompt_sha256",
                "fit_sha256",
                "fit_partition",
                "development_sha256",
                "plan_sha256",
                "transcript_sha256",
                "trial_count",
                "invalid_outputs",
            )
        },
        **(
            {"output_token_cap": transfer["output_token_cap"]}
            if "output_token_cap" in transfer
            else {}
        ),
        "family_count": len(blocks),
        "threshold": threshold,
        "failed_attempts": failures,
        "additional_deferrals_by_reason": dict(deferred),
        "policies": policies,
        "delta_direction": "confidence_and_typed_claims_minus_confidence_only",
        "paired_deltas": differences(policies),
        "intervals": paired_intervals(blocks),
        "provider_origin_verified": False,
        "auto_action_authorized": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    flags = (
        "fit-receipt",
        "calibration-plan",
        "calibration-transcript",
        "development-plan",
        "development-transcript",
    )
    for flag in (*flags, "out"):
        parser.add_argument(f"--{flag}", required=True)
    args = parser.parse_args()
    try:
        inputs = [read_json(getattr(args, flag.replace("-", "_"))) for flag in flags]
        write_json(args.out, compare(*inputs))
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
