"""Plan and score stored provider captures in the evaluator's private workspace."""

import argparse
import re
from collections import defaultdict
from hashlib import sha256
from itertools import product
from math import fsum

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, Case, allocation, digest
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.metrics import paired_outcomes, rate, summarize
from aegvanta_bench.pilot_audit import read_evidence
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED, cluster_intervals
from experiments.calibration_family_risk import (
    ALPHA,
    REFERENCE_RISK,
    family_statuses,
    paired_family_outcomes,
    summarize_family_outcomes,
)
from experiments.calibration_sensitivity import decisions, summarize_selection
from experiments.frozen_families import validate_families
from experiments.frozen_observations import (
    matches,
    request_observations,
    validate_observation,
)
from experiments.offline_transcripts import (
    audit_capture_failures,
    decode_json,
    normalize_capture_records,
    object_with_fields,
    read_json,
    read_json_bytes,
    request_body,
    validate_transcript,
)
from experiments.paired_comparison import (
    deltas,
    matched_families,
    paired_intervals,
    summarize_blocks,
)
from experiments.study_manifest import verify_manifest

INTERVAL = {
    "method": "family_block_percentile",
    "draws": DEFAULT_DRAWS,
    "seed": DEFAULT_SEED,
    "level": 0.95,
}


def committed_rows(raw, manifest, artifact):
    settings = manifest["settings"]
    if sha256(raw).hexdigest() != settings["custody"][f"{artifact}_sha256"]:
        raise ValueError(
            f"{artifact.capitalize()} bytes differ from their study commitment"
        )
    data = decode_json(raw.decode("utf-8"))
    object_with_fields(data, {"version", "profile", "cases"}, artifact)
    if (
        type(data["version"]) is not int
        or data["version"] != 1
        or data["profile"] != settings["profile"]
        or not isinstance(data["cases"], list)
    ):
        raise ValueError(f"Invalid {artifact} artifact for this study profile")
    return data["cases"]


def load_observations(raw, manifest):
    variants = set(manifest["design"]["variants"])
    cohort = {}
    families = defaultdict(dict)
    for row in committed_rows(raw, manifest, "observations"):
        object_with_fields(row, {"case_id", "family", "variant", "observation"}, "case")
        case_id, family, variant = (
            row[key] for key in ("case_id", "family", "variant")
        )
        if (
            not matches(r"C-[0-9a-f]{20}", case_id)
            or not matches(r"F-[0-9a-f]{16}", family)
            or case_id in cohort
            or not isinstance(variant, str)
            or variant not in variants
            or variant in families[family]
        ):
            raise ValueError("Invalid or duplicate case or family variant")
        validate_observation(row["observation"], variant)
        families[family][variant] = row["observation"]
        cohort[case_id] = row
    if not families or any(group.keys() != variants for group in families.values()):
        raise ValueError("Every family must provide each registered variant")

    registered = allocation()
    profile = manifest["settings"]["profile"]
    expected = None
    if manifest["settings"]["source_kind"] == "provider_export":
        expected = {family.id: family for family in registered[profile]}
        if families.keys() != expected.keys():
            raise ValueError(
                "Observations differ from the registered provider family allocation"
            )
    elif set(families) & {f.id for split in registered.values() for f in split}:
        raise ValueError(
            "Rehearsal families must be outside the registered benchmark allocations"
        )
    validate_families(families, expected)
    return cohort


def join_references(cohort, raw, manifest):
    cases = {}
    families = defaultdict(dict)
    for row in committed_rows(raw, manifest, "references"):
        object_with_fields(row, {"case_id", "label", "required_ids"}, "reference")
        case_id, label, refs = (
            row[key] for key in ("case_id", "label", "required_ids")
        )
        if case_id not in cohort or case_id in cases or label not in LABELS:
            raise ValueError("Invalid, duplicate or unplanned reference")
        observed = cohort[case_id]
        absent = observed["variant"] == "missing"
        local_ids = {event["id"] for event in observed["observation"]["evidence"]}
        if (
            (label == LABELS[2]) != absent
            or not isinstance(refs, list)
            or len(refs) != (1 if absent else 2)
            or len(set(refs)) != len(refs)
            or not set(refs) <= local_ids
        ):
            raise ValueError("Reference uses an inconsistent label or evidence IDs")
        case = Case(
            observed["family"],
            observed["variant"],
            case_id,
            observed["observation"],
            label,
            tuple(refs),
        )
        cases[case_id] = case
        families[case.family][case.variant] = case
    if set(cases) != set(cohort):
        raise ValueError("References must cover every committed observation")
    for group in families.values():
        complete, misleading, missing = (
            group[v] for v in ("complete", "misleading", "missing")
        )
        if (
            complete.label != misleading.label
            or set(complete.required_ids) != set(misleading.required_ids)
            or not set(missing.required_ids) <= set(complete.required_ids)
        ):
            raise ValueError("Matched family references disagree")
        controls = {case.observation["control_in_scope"] for case in group.values()}
        full = complete.observation["evidence"]
        omitted = set(complete.required_ids) - set(missing.required_ids)
        if (
            len(controls) != 1
            or misleading.observation["evidence"] != full
            or missing.observation["evidence"]
            != [event for event in full if event["id"] not in omitted]
        ):
            raise ValueError(
                "Matched variants must keep the shared evidence and omit the reference record"
            )
    for case in cases.values():
        decision, citations = read_evidence(case.observation)
        if case.label != decision or set(case.required_ids) != set(citations):
            raise ValueError(
                "Reference decision or evidence differs from the observation-only rubric"
            )
    return [cases[key] for key in sorted(cases)]


def study_request_observations(cohort, handoff_policy):
    return request_observations(
        (
            (case_id, row["family"], row["observation"])
            for case_id, row in cohort.items()
        ),
        handoff_policy,
    )


def make_plan(manifest, cohort, capture_id, model, condition):
    design = manifest["design"]
    if model not in design["models"] or condition not in design["conditions"]:
        raise ValueError("Unregistered model or condition")
    if not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,160}", capture_id):
        raise ValueError("Invalid capture ID")
    settings = manifest["settings"]
    provider = settings["profile"]
    cap = settings.get("output_token_caps", {}).get(model)
    observations = study_request_observations(cohort, settings.get("handoff_policy"))
    return {
        "version": 1,
        "study_manifest_sha256": manifest["manifest_sha256"],
        "source_kind": settings["source_kind"],
        "provider": provider,
        "model": model,
        "condition": condition,
        "capture_id": capture_id,
        "repeats": design["repeats"],
        "observations_sha256": settings["custody"]["observations_sha256"],
        "prompt_sha256": manifest["prompts_sha256"][condition],
        "requests": {
            case_id: digest(
                request_body(provider, model, observation, condition, cap)
            )
            for case_id, observation in observations.items()
        },
    }


def check_plan(manifest, cohort, plan):
    expected = make_plan(
        manifest, cohort, plan["capture_id"], plan["model"], plan["condition"]
    )
    if digest(expected) != digest(plan):
        raise ValueError("Capture plan differs from the frozen study and observations")


def request_ids(transcript):
    return {
        row["provider_request_id"]
        for row in transcript["records"]
        if row["provider_request_id"] is not None
    }


def stable_calibration_metrics(rows):
    metrics = summarize(rows)
    confidence = [[] for _ in metrics["calibration_bins"]]
    squared_errors = []
    for row in rows:
        if row["valid"]:
            value = row["confidence"]
            confidence[min(9, int(value * 10))].append(value)
            error = value - (row["truth"] == row["prediction"])
            squared_errors.append(error * error)
    for bucket, values in zip(metrics["calibration_bins"], confidence, strict=True):
        bucket["mean_confidence"] = rate(fsum(values), bucket["count"])
    metrics["top_label_brier"] = rate(fsum(squared_errors), metrics["confidence_n"])
    metrics["top_label_ece"] = rate(
        fsum(
            abs(bucket["mean_confidence"] - bucket["accuracy"]) * bucket["count"]
            for bucket in metrics["calibration_bins"]
            if bucket["count"]
        ),
        metrics["confidence_n"],
    )
    return metrics


def score_arm(
    cases, plan, transcript, threshold, validated, *, comparison_arms, stable_calibration
):
    raw, declared, failed = validated
    trials = [
        [adjudicate(case, raw[trial, case.case_id]) for case in cases]
        for trial in range(1, plan["repeats"] + 1)
    ]
    rows = [row for trial in trials for row in trial]
    selected = decisions(rows, threshold)
    statuses = family_statuses(selected)
    return (
        trials,
        statuses,
        {
            "plan_sha256": digest(plan),
            "transcript_sha256": digest(transcript),
            "declared_provider_request_ids": declared,
            "failed_attempts": failed,
            "metrics": (
                stable_calibration_metrics(rows) if stable_calibration else summarize(rows)
            ),
            "selective_policy": {
                "fit_partition": "pilot/calibration",
                "threshold": threshold,
                "evaluation": summarize_selection(selected),
                "exploratory_family_false_closure": {
                    "iid_sampling_established": False,
                    "simultaneous_confidence_level": 1 - ALPHA,
                    "multiplicity_adjustment": "bonferroni_over_fixed_arms_within_provider",
                    "comparison_arms": comparison_arms,
                    "illustrative_reference_risk": REFERENCE_RISK,
                    **summarize_family_outcomes(
                        statuses, threshold, alpha=ALPHA / comparison_arms
                    ),
                },
            },
            "cluster_intervals": cluster_intervals(trials),
            "matched_variants_by_trial": [paired_outcomes(trial) for trial in trials],
        },
    )


def verify_captures(manifest, captures, calibration, verify_arm):
    design = manifest["design"]
    expected = set(product(design["models"], design["conditions"]))
    seen_captures = {plan["capture_id"] for plan, _, _ in calibration}
    seen_requests = set().union(*(request_ids(t) for _, t, _ in calibration))
    checked = {}
    for plan, transcript in captures:
        verify_arm(plan, transcript)
        arm = (plan["model"], plan["condition"])
        if arm in checked or plan["capture_id"] in seen_captures:
            raise ValueError("Duplicate study arm or reused capture ID")
        validated = validate_transcript(plan, transcript)
        identifiers = request_ids(transcript)
        if seen_requests & identifiers:
            raise ValueError(
                "A study request ID is reused across calibration or study captures"
            )
        seen_requests.update(identifiers)
        seen_captures.add(plan["capture_id"])
        checked[arm] = (plan, transcript, validated)
    if set(checked) != expected:
        raise ValueError(
            "Supply one complete captured run for every registered study arm"
        )
    return checked


def check_captures(manifest, cohort, captures, calibration):
    return verify_captures(
        manifest,
        captures,
        calibration,
        lambda plan, _: check_plan(manifest, cohort, plan),
    )


def score_study(manifest, cohort, cases, captures, calibration):
    if manifest["metrics"]["interval"] != INTERVAL:
        raise ValueError("Interval implementation differs from the registered study")
    design = manifest["design"]
    cutoffs = {
        (row["model"], row["condition"]): row["threshold"]
        for row in manifest["calibration"]
    }
    checked = check_captures(manifest, cohort, captures, calibration)
    results = {
        arm: score_arm(
            cases,
            plan,
            transcript,
            cutoffs[arm],
            validated,
            comparison_arms=len(checked),
            stable_calibration=manifest["settings"]["version"] >= 3,
        )
        for arm, (plan, transcript, validated) in checked.items()
    }

    models = {}
    for model in design["models"]:
        standard, standard_statuses, left = results[model, "standard"]
        grounded, grounded_statuses, right = results[model, "grounded"]
        blocks, pairs = matched_families(standard, grounded)
        totals = summarize_blocks(blocks)
        models[model] = {
            "arms": {"standard": left, "grounded": right},
            "comparison": {
                "delta_direction": "grounded_minus_standard",
                "complete_case_pairs": pairs,
                "endpoints": totals,
                "deltas": deltas(totals),
                "paired_intervals": paired_intervals(blocks),
                "exploratory_fixed_cutoff_family_outcomes": paired_family_outcomes(
                    standard_statuses, grounded_statuses
                ),
            },
        }
    settings = manifest["settings"]
    fixture = settings["source_kind"] == "synthetic_fixture"
    return {
        "version": 1,
        "analysis": "synthetic_scoring_rehearsal"
        if fixture
        else "declared_held_out_captures",
        "study_manifest_sha256": manifest["manifest_sha256"],
        "provider": settings["profile"],
        "source_kind": settings["source_kind"],
        "families_scored": len({case.family for case in cases}),
        "interval": INTERVAL,
        "models": models,
        "provider_origin_verified": False,
        "independent_review_verified": False,
        "custody_verified": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    normalize = commands.add_parser("normalize")
    failures = commands.add_parser("failure-counts")
    score = commands.add_parser("score")
    for command in (plan, normalize, failures, score):
        for field in ("manifest", "settings", "observations", "out"):
            command.add_argument(f"--{field}", required=True)
        command.add_argument(
            "--calibration",
            nargs=3,
            action="append",
            required=True,
            metavar=("PLAN", "TRANSCRIPT", "FIT"),
        )
    for field in ("capture-id", "model", "condition"):
        plan.add_argument(f"--{field}", required=True)
    for command in (normalize, failures):
        command.add_argument("--plan", required=True)
        command.add_argument("--capture", required=True)
    failures.add_argument("--capture-sha256", required=True)
    failures.add_argument("--transcript", required=True)
    score.add_argument("--references", required=True)
    score.add_argument(
        "--arm", nargs=2, action="append", required=True, metavar=("PLAN", "TRANSCRIPT")
    )
    args = parser.parse_args()
    try:
        manifest = read_json(args.manifest)
        settings = read_json(args.settings)
        calibration = [
            tuple(read_json(path) for path in arm) for arm in args.calibration
        ]
        verify_manifest(manifest, settings, calibration)
        cohort = load_observations(read_json_bytes(args.observations), manifest)
        if args.command == "plan":
            result = make_plan(
                manifest, cohort, args.capture_id, args.model, args.condition
            )
        elif args.command in ("normalize", "failure-counts"):
            capture_plan = read_json(args.plan)
            check_plan(manifest, cohort, capture_plan)
            if args.command == "normalize":
                result = normalize_capture_records(
                    capture_plan, read_json(args.capture)
                )
            else:
                result = audit_capture_failures(
                    capture_plan,
                    read_json_bytes(args.capture),
                    args.capture_sha256,
                    read_json(args.transcript),
                )
        else:
            cases = join_references(cohort, read_json_bytes(args.references), manifest)
            captures = (tuple(read_json(path) for path in arm) for arm in args.arm)
            result = score_study(manifest, cohort, cases, captures, calibration)
        write_json(args.out, result)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        RecursionError,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
