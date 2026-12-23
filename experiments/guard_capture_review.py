"""Review saved development predictions with a digest-pinned local SOC guard."""

import argparse
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import ModuleType

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, digest, pilot_cases
from aegvanta_bench.evidence import adjudicate, parse_prediction
from aegvanta_bench.metrics import rate
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED
from experiments.development_decision_gate import claim_deferral_reason
from experiments.offline_transcripts import (
    pilot_request_observations,
    read_json,
    validate_transcript,
    verify_plan,
)
from experiments.paired_comparison import deltas, paired_intervals, summarize_blocks

COUNT_FIELDS = (
    "planned",
    "unreviewed_invalid_or_failed",
    "reviewed",
    "accepted",
    "abstained",
    "requires_human_review",
    "guard_integrity_pass",
    "predictions_with_unsupported_claims",
    "guard_integrity_pass_with_unsupported_claims",
    "accepted_with_unsupported_claims",
    "accepted_after_typed_claim_check",
    "accepted_after_decision_evidence_check",
    "escalation_required",
    "accepted_correct_escalations",
    "accepted_false_benign_closures",
    "accepted_correct_escalations_after_typed_claim_check",
    "accepted_false_benign_closures_after_typed_claim_check",
    "accepted_correct_escalations_after_decision_evidence_check",
    "accepted_false_benign_closures_after_decision_evidence_check",
)
DECISION_GATE_POLICIES = ("typed_claim_check", "decision_evidence_check")
DECISION_GATE_ENDPOINTS = {
    "coverage": ("accepted", "planned"),
    "escalation_recall": ("accepted_correct_escalations", "escalation_required"),
    "false_benign_closure_rate": ("accepted_false_benign_closures", "escalation_required"),
}


def load_guard(path, expected_sha256):
    source = Path(path).read_bytes()
    actual = sha256(source).hexdigest()
    if actual != expected_sha256:
        raise ValueError("Guard source digest differs from the recorded digest")
    filename = str(Path(path))
    name = "_aegvanta_pinned_guard_" + actual
    module = ModuleType(name)
    module.__file__ = filename
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        exec(compile(source, filename, "exec"), module.__dict__)
    finally:
        if previous is None:
            del sys.modules[name]
        else:
            sys.modules[name] = previous
    return module


def compare_decision_gates(families):
    blocks = []
    for family in sorted(families):
        counts = families[family]
        blocks.append(
            {
                policy: {
                    endpoint: (counts[f"{numerator}_after_{policy}"], counts[denominator])
                    for endpoint, (numerator, denominator) in DECISION_GATE_ENDPOINTS.items()
                }
                for policy in DECISION_GATE_POLICIES
            }
        )
    endpoints = summarize_blocks(blocks, DECISION_GATE_POLICIES)
    intervals = paired_intervals(blocks, DECISION_GATE_POLICIES)
    for endpoint, (_, denominator) in DECISION_GATE_ENDPOINTS.items():
        supporting = sum(counts[denominator] > 0 for counts in families.values())
        intervals[endpoint]["supporting_families"] = supporting
        if supporting < 2:
            intervals[endpoint]["interval_95"] = None
    return {
        "family_count": len(families),
        "endpoints": endpoints,
        "delta_direction": "decision_evidence_check_minus_typed_claim_check",
        "deltas": deltas(endpoints, DECISION_GATE_POLICIES),
        "intervals": {
            "method": "paired_family_block_percentile",
            "seed": DEFAULT_SEED,
            "draws": DEFAULT_DRAWS,
            "endpoints": intervals,
        },
    }


def review_capture(plan, transcript, guard_source, guard_sha256):
    verify_plan(plan)
    outcomes, _, failures = validate_transcript(plan, transcript)
    guard = load_guard(guard_source, guard_sha256)
    scope = guard.ScopeBoundary.from_dict({"allow": ["192.0.2.0/24"], "deny": []})
    policy = guard.AbstentionPolicy()
    families = defaultdict(Counter)
    evidence_deferrals = Counter()
    handoff_policy = plan.get("handoff_policy")
    for trial in range(1, plan["repeats"] + 1):
        trial_cases = pilot_cases("development")
        observations = pilot_request_observations(
            trial_cases, handoff_policy, distractor_policy=plan.get("distractor_policy")
        )
        for reference in trial_cases:
            case = replace(reference, observation=observations[reference.case_id])
            raw = outcomes[trial, case.case_id]
            row = adjudicate(case, raw)
            counts = families[case.family]
            counts["planned"] += 1
            counts["escalation_required"] += case.label == LABELS[1]
            if not row["valid"]:
                counts["unreviewed_invalid_or_failed"] += 1
                continue
            prediction = parse_prediction(raw)
            observation_digest = digest(case.observation)
            prediction_digest = digest(prediction)
            alert = guard.from_aegvanta_bench_observation(
                case.case_id, case.observation
            )
            review = guard.review_prediction(
                alert,
                prediction,
                scope,
                observation=case.observation,
                abstention_policy=policy,
            )
            if digest(case.observation) != observation_digest:
                raise ValueError("Guard changed the benchmark observation")
            if digest(prediction) != prediction_digest:
                raise ValueError("Guard changed the benchmark prediction")
            if (
                review.auto_action_permitted is not False
                or review.triage.auto_action_permitted is not False
            ):
                raise ValueError("Guard violated the review-only contract")
            outcome = review.abstention
            if (
                outcome is None
                or outcome.effective_decision not in LABELS
                or type(outcome.abstained) is not bool
            ):
                raise ValueError("Guard returned no valid selective decision")
            accepted = not outcome.abstained and outcome.effective_decision != LABELS[2]
            if accepted and not review.integrity.valid:
                raise ValueError(
                    "Guard accepted a prediction that failed its integrity check"
                )
            unsupported = row["unsupported"] > 0
            passes_both = accepted and not unsupported
            decision_reason = (
                claim_deferral_reason(
                    {**prediction, "decision": outcome.effective_decision},
                    case.observation,
                )
                if accepted
                else None
            )
            decision_supported = accepted and decision_reason is None
            if decision_reason is not None:
                evidence_deferrals[decision_reason] += 1
            counts["reviewed"] += 1
            counts["accepted"] += accepted
            counts["abstained"] += not accepted
            counts["requires_human_review"] += review.human_review_required
            counts["guard_integrity_pass"] += review.integrity.valid
            counts["predictions_with_unsupported_claims"] += unsupported
            counts["guard_integrity_pass_with_unsupported_claims"] += (
                review.integrity.valid and unsupported
            )
            counts["accepted_with_unsupported_claims"] += accepted and unsupported
            counts["accepted_after_typed_claim_check"] += passes_both
            counts["accepted_after_decision_evidence_check"] += decision_supported
            if accepted and case.label == LABELS[1]:
                escalates = outcome.effective_decision == LABELS[1]
                closes = outcome.effective_decision == LABELS[0]
                counts["accepted_correct_escalations"] += escalates
                counts["accepted_false_benign_closures"] += closes
                counts["accepted_correct_escalations_after_typed_claim_check"] += (
                    passes_both and escalates
                )
                counts["accepted_false_benign_closures_after_typed_claim_check"] += (
                    passes_both and closes
                )
                counts[
                    "accepted_correct_escalations_after_decision_evidence_check"
                ] += decision_supported and escalates
                counts[
                    "accepted_false_benign_closures_after_decision_evidence_check"
                ] += decision_supported and closes
    counts = Counter(dict.fromkeys(COUNT_FIELDS, 0))
    for family_counts in families.values():
        counts.update(family_counts)
    return {
        "version": 1,
        "partition": plan["partition"],
        "source_kind": plan["source_kind"],
        "condition": plan["condition"],
        "repeats": plan["repeats"],
        **({"handoff_policy": handoff_policy} if handoff_policy is not None else {}),
        **({"distractor_policy": plan["distractor_policy"]} if "distractor_policy" in plan else {}),
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "guard_source_sha256": guard_sha256,
        "provider_origin_verified": False,
        "threshold_provenance": "guard_defaults",
        "thresholds": {
            "benign_min_confidence": policy.benign_min_confidence,
            "escalation_min_confidence": policy.escalation_min_confidence,
            "max_abstention_confidence": policy.max_abstention_confidence,
        },
        "failed_attempts": failures,
        "counts": dict(counts),
        "decision_evidence_deferrals_by_reason": dict(sorted(evidence_deferrals.items())),
        "exploratory_decision_gate_comparison": compare_decision_gates(families),
        "coverage_over_planned_slots": rate(counts["accepted"], counts["planned"]),
        "coverage_after_typed_claim_check": rate(
            counts["accepted_after_typed_claim_check"], counts["planned"]
        ),
        "coverage_after_decision_evidence_check": rate(
            counts["accepted_after_decision_evidence_check"], counts["planned"]
        ),
        "all_auto_action_disabled": True,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--plan", "--transcript", "--guard-source", "--guard-sha256", "--out"):
        parser.add_argument(flag, required=True)
    args = parser.parse_args()
    try:
        plan, transcript = read_json(args.plan), read_json(args.transcript)
        write_json(
            args.out,
            review_capture(plan, transcript, args.guard_source, args.guard_sha256),
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        AttributeError,
        SyntaxError,
        RecursionError,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
