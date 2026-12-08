"""Measure distractor-state cueing on matched public development cases."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, Case, digest
from aegvanta_bench.pilot_audit import STATES, read_evidence
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import OFFLINE, evaluate, protocol_hash
from experiments.evidence_join_controls import (
    development_observations,
    handoff_changes as paired_decision_changes,
    handoff_slot_counts as slot_counts,
)

DESIGN = "development_distractor_polarity_v1"
VARIANTS = ("complete", "missing")


def matched_development_cases(observations):
    groups = defaultdict(dict)
    for observation in observations:
        if observation["unverified_handoff"] is not None:
            continue
        label, refs = read_evidence(observation)
        logon = refs[0]
        variant = "missing" if label == LABELS[2] else "complete"
        if variant in groups[logon]:
            raise ValueError("Duplicate development variant for a successful logon")
        groups[logon][variant] = Case(
            logon,
            variant,
            "C-" + digest(DESIGN, logon, variant)[:20],
            observation,
            label,
            tuple(refs),
        )
    for logon, variants in sorted(groups.items()):
        if variants.keys() != set(VARIANTS):
            raise ValueError("Expected one complete and one missing development variant")
        complete, missing = (variants[variant] for variant in VARIANTS)
        if len(complete.required_ids) != 2 or missing.required_ids != (logon,):
            raise ValueError("Expected a single reference control in the complete case")
        applicable_id = complete.required_ids[1]
        if (
            complete.observation["control_in_scope"]
            != missing.observation["control_in_scope"]
            or missing.observation["evidence"]
            != [
                event
                for event in complete.observation["evidence"]
                if event["id"] != applicable_id
            ]
        ):
            raise ValueError("Matched variants differ beyond removal of the applicable control")
        yield complete, missing


def flip_distractors(case, distractor_ids, field, opposite):
    observation = deepcopy(case.observation)
    for event in observation["evidence"]:
        if event["id"] in distractor_ids:
            event["data"][field] = opposite
    verdict, refs = read_evidence(observation)
    if (verdict, tuple(refs)) != (case.label, case.required_ids):
        raise ValueError("Distractor intervention changed the reference verdict or evidence")
    return replace(
        case,
        case_id="C-" + digest(DESIGN, case.case_id, "flipped")[:20],
        observation=observation,
    )


def polarity_pairs(observations):
    counts = Counter()
    pairs = {name: [] for name in VARIANTS}
    for complete, missing in matched_development_cases(observations):
        counts["families"] += 1
        control = missing.observation["control_in_scope"]
        field, permit, restrict = STATES[control]
        distractors = {
            row["id"]: row["data"][field]
            for row in missing.observation["evidence"]
            if row["source"] == "wazuh" and row["data"]["control"] == control
        }
        if not set(distractors.values()) <= {permit, restrict}:
            raise ValueError("Unexpected in-scope distractor state")
        states = set(distractors.values())
        if not states:
            counts["no_in_scope_distractor"] += 1
            continue
        if len(states) != 1:
            counts["mixed_distractor_states"] += 1
            continue
        counts["unanimous_distractor_families"] += 1
        if states == {permit}:
            counts["original_permitting_distractor_families"] += 1
            inferred_label, opposite_label, opposite_state = LABELS[1], LABELS[0], restrict
        else:
            counts["original_restricting_distractor_families"] += 1
            inferred_label, opposite_label, opposite_state = LABELS[0], LABELS[1], permit
        counts["original_inverse_matches_complete"] += inferred_label == complete.label
        counts["flipped_inverse_matches_complete"] += opposite_label == complete.label
        for case in (complete, missing):
            pairs[case.variant].append(
                (case, flip_distractors(case, distractors, field, opposite_state))
            )
    return pairs, {
        key: counts[key]
        for key in (
            "families",
            "no_in_scope_distractor",
            "mixed_distractor_states",
            "unanimous_distractor_families",
            "original_permitting_distractor_families",
            "original_restricting_distractor_families",
            "original_inverse_matches_complete",
            "flipped_inverse_matches_complete",
        )
    }


def report(root, provider, condition):
    observations, fingerprint = development_observations(root)
    pairs, cue = polarity_pairs(observations)
    fixture = OFFLINE[provider]()
    performance = {}
    for variant, matched in pairs.items():
        original = evaluate([left for left, _ in matched], fixture, condition)
        flipped = evaluate([right for _, right in matched], fixture, condition)
        performance[variant] = {
            "original": slot_counts(original),
            "flipped": slot_counts(flipped),
            "paired_changes": paired_decision_changes(original, flipped),
        }
    return {
        "version": 1,
        "design": DESIGN,
        "partition": "pilot/development",
        "development_observations_sha256": fingerprint,
        "evaluator_protocol_sha256": protocol_hash(),
        "provider": provider,
        "condition": condition,
        "provenance": "deterministic_rule" if provider == "baseline" else "mock_fixture",
        "real_model_evaluated": False,
        "provider_calls": 0,
        "distractor_inversion": cue,
        "control_sha256": digest({
            variant: [
                [left.case_id, left.observation, right.case_id, right.observation,
                 left.label, left.required_ids]
                for left, right in matched
            ]
            for variant, matched in pairs.items()
        }),
        "paired_results_by_variant": performance,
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
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
