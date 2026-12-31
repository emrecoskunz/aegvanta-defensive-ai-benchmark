"""Verify that separately pinned reports refer to the same frozen study."""

import argparse
import re
import sqlite3
from collections import Counter
from hashlib import sha256
from math import isclose
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import REVIEW_SOURCES
from aegvanta_bench.dataset import canonical, digest
from aegvanta_bench.evidence import CLAIM_SCHEMA
from aegvanta_bench.ledger import FUNDING
from aegvanta_bench.metrics import rate
from experiments.calibration_family_risk import (
    DEFERRED,
    FALSE_CLOSURE,
    FAMILY_COUNT_FIELDS,
    FAMILY_PAIR_INTERVAL,
    FAMILY_STATUSES,
)
from experiments.claim_review import comparison as compare_ratings
from experiments.claim_review_adjudication import seal as seal_adjudication
from experiments.frozen_acquisition import METHOD
from experiments.frozen_acquisition import audit as audit_acquisition
from experiments.frozen_claim_review import BINDINGS as REVIEW_BINDINGS
from experiments.frozen_claim_review import PARTITION as REVIEW_PARTITION
from experiments.frozen_claim_review import validate_review_plan, verify_issued_source
from experiments.frozen_failure_comparison import report_study as compare_failures
from experiments.frozen_study import (
    INTERVAL,
    join_references,
    load_observations,
    score_study,
)
from experiments.frozen_usage import reconcile_study
from experiments.offline_transcripts import (
    PAIRED_CONDITIONS,
    decode_json,
    object_with_fields,
    read_json,
    read_json_bytes,
)
from experiments.paired_comparison import deltas
from experiments.request_budget import STATUSES
from experiments.request_budget import audit as audit_budget
from experiments.study_budget import plan_study
from experiments.study_manifest import (
    DESIGN_FIELDS,
    check_manifest_digest,
    check_settings,
    verify_manifest,
)

REQUIRED_REPORTS = ("manifest", "acquisition", "score", "failures", "budget")
OPTIONAL_REPORTS = ("usage", "review", "review_plan", "review_issue", "adjudication")
ARM_DIGESTS = ("plan_sha256", "transcript_sha256")
PAIRED_FAMILY_OUTCOMES = "exploratory_fixed_cutoff_family_outcomes"


def expect(document, values, role):
    for name, value in values.items():
        if name not in document or digest(document[name]) != digest(value):
            raise ValueError(f"{role} disagrees on {name}")


def mapping(value, role):
    if not isinstance(value, dict):
        raise ValueError(f"Expected a {role} JSON object")
    return value


def count_outcomes(outcomes, expected, role):
    if (
        not isinstance(outcomes, dict)
        or any(type(value) is not int or value < 0 for value in outcomes.values())
        or sum(outcomes.values()) != expected
    ):
        raise ValueError(f"{role} has inconsistent outcome counts")


def check_sha(value, role):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"{role} requires a lowercase SHA-256 digest")


def read_pinned(documents):
    fields = set(REQUIRED_REPORTS) | (documents.keys() & set(OPTIONAL_REPORTS))
    object_with_fields(documents, fields, "study evidence files")
    reports, hashes = {}, {}
    for role, (raw, recorded) in documents.items():
        check_sha(recorded, role)
        actual = sha256(raw).hexdigest()
        if actual != recorded:
            raise ValueError(f"{role} file differs from its recorded SHA-256")
        reports[role] = decode_json(raw)
        if not isinstance(reports[role], dict):
            raise ValueError(f"{role} report must be a JSON object")
        hashes[role] = actual
    return reports, hashes


def check_family_intervals(intervals, table, families):
    role = "fixed-cutoff family intervals"
    object_with_fields(intervals, set(FAMILY_PAIR_INTERVAL) | {"rate_deltas"}, role)
    expect(intervals, FAMILY_PAIR_INTERVAL, role)
    summaries = intervals["rate_deltas"]
    object_with_fields(summaries, set(FAMILY_STATUSES), role)
    for status, result in summaries.items():
        object_with_fields(result, {"defined_draws", "interval_95"}, role)
        if families < 2:
            expect(result, {"defined_draws": 0, "interval_95": None}, role)
            continue
        expect(result, {"defined_draws": FAMILY_PAIR_INTERVAL["draws"]}, role)
        differences = {
            (right == status) - (left == status)
            for left, row in table.items()
            for right, count in row.items()
            if count
        }
        lower, upper = min(differences), max(differences)
        spacing = 2 if differences == {-1, 1} else 1
        bounds = result["interval_95"]
        if (
            not isinstance(bounds, list)
            or len(bounds) != 2
            or any(
                type(value) not in (int, float)
                or not lower <= value <= upper
                or not isclose(
                    value, round(value * families) / families, rel_tol=0, abs_tol=1e-12
                )
                or (round(value * families) - lower * families) % spacing != 0
                for value in bounds
            )
            or bounds[0] > bounds[1]
        ):
            raise ValueError(
                "Fixed-cutoff family interval is outside its transition support"
            )


def check_family_comparisons(score, manifest):
    calibration = manifest.get("calibration")
    if not isinstance(calibration, list) or any(
        not isinstance(arm, dict)
        or "model" not in arm
        or "condition" not in arm
        or "threshold" not in arm
        for arm in calibration
    ):
        raise ValueError("Invalid manifest calibration entries")
    checked = {}
    for model, detail in score["models"].items():
        comparison = mapping(detail.get("comparison", {}), "score comparison")
        if PAIRED_FAMILY_OUTCOMES not in comparison:
            continue
        pairing = comparison[PAIRED_FAMILY_OUTCOMES]
        role = "fixed-cutoff family comparison"
        object_with_fields(
            pairing,
            {
                "escalation_required_families",
                "delta_direction",
                "transitions_standard_to_grounded",
                "rate_deltas",
                "intervals",
            },
            role,
        )
        expect(pairing, {"delta_direction": "grounded_minus_standard"}, role)
        families = pairing["escalation_required_families"]
        if type(families) is not int or not 0 <= families <= score["families_scored"]:
            raise ValueError("Invalid fixed-cutoff escalation-required family count")
        table = pairing["transitions_standard_to_grounded"]
        object_with_fields(table, set(FAMILY_STATUSES), "fixed-cutoff transition rows")
        for row in table.values():
            object_with_fields(
                row, set(FAMILY_STATUSES), "fixed-cutoff transition columns"
            )
        count_outcomes(
            {
                (left, right): count
                for left, row in table.items()
                for right, count in row.items()
            },
            families,
            "fixed-cutoff family transitions",
        )
        standard = {status: sum(table[status].values()) for status in FAMILY_STATUSES}
        grounded = {
            status: sum(row[status] for row in table.values())
            for status in FAMILY_STATUSES
        }
        policy_thresholds = {
            arm["condition"]: arm["threshold"]
            for arm in calibration
            if arm["model"] == model
        }
        for condition, counts in zip(
            PAIRED_CONDITIONS, (standard, grounded), strict=True
        ):
            if condition not in policy_thresholds:
                raise ValueError("Manifest calibration coverage is incomplete")
            arm = mapping(detail["arms"][condition], "score arm")
            policy = mapping(arm.get("selective_policy", {}), "fixed-cutoff arm policy")
            threshold = policy_thresholds[condition]
            expect(
                policy,
                {"threshold": threshold, "fit_partition": "pilot/calibration"},
                "fixed-cutoff arm policy",
            )
            expect(
                mapping(
                    policy.get("exploratory_family_false_closure", {}),
                    "fixed-cutoff arm totals",
                ),
                {
                    "escalation_required_families": families,
                    "confidence_cutoff": threshold,
                    "observed_false_closure_rate": rate(
                        counts[FALSE_CLOSURE], families
                    ),
                    **{
                        field: counts[status]
                        for status, field in FAMILY_COUNT_FIELDS.items()
                    },
                },
                "fixed-cutoff arm totals",
            )
            if threshold is None and counts[DEFERRED] != families:
                raise ValueError(
                    "Fixed-cutoff arm without a threshold must defer every family"
                )
        expected = {
            status: rate(grounded[status], families) - rate(standard[status], families)
            if families
            else None
            for status in FAMILY_STATUSES
        }
        object_with_fields(pairing["rate_deltas"], set(FAMILY_STATUSES), role)
        expect(pairing["rate_deltas"], expected, "fixed-cutoff rate differences")
        check_family_intervals(pairing["intervals"], table, families)
        checked[model] = families
    if checked and (
        checked.keys() != score["models"].keys() or len(set(checked.values())) != 1
    ):
        raise ValueError(
            "Fixed-cutoff comparisons must cover every model and share a family count"
        )
    return checked


def check_main_arms(score, failures, acquisition, design, caps):
    models, conditions = design["models"], design["conditions"]
    per_arm = design["main_calls_per_model"] // len(conditions)
    attributes = {name: {model: {} for model in models} for name in ARM_DIGESTS}
    failed, missing = {}, 0
    for role, report in (("score", score), ("failures", failures)):
        object_with_fields(report.get("models"), set(models), f"{role} models")
        for model in models:
            model_entry = mapping(report["models"][model], f"{role} model entry")
            object_with_fields(
                model_entry.get("arms"), set(conditions), f"{role} conditions"
            )
    for model in models:
        for condition in conditions:
            scored = mapping(score["models"][model]["arms"][condition], "score arm")
            diagnosed = mapping(
                failures["models"][model]["arms"][condition], "failure arm"
            )
            arm_failure_count = scored.get("failed_attempts")
            if (
                type(arm_failure_count) is not int
                or not 0 <= arm_failure_count <= per_arm
            ):
                raise ValueError("score has an invalid failed-attempt count")
            expect(
                mapping(scored.get("metrics"), "score arm metrics"),
                {"cases": per_arm},
                "score arm",
            )
            links = {name: scored.get(name) for name in ARM_DIGESTS}
            expect(
                diagnosed,
                {
                    **links,
                    "model": model,
                    "condition": condition,
                    "scheduled_slots": per_arm,
                    "failed_attempts": arm_failure_count,
                    "provider": acquisition["provider"],
                    "source_kind": acquisition["source_kind"],
                },
                "failure arm",
            )
            check_sha(diagnosed.get("capture_sha256"), "failure arm capture")
            if model in caps:
                expect(
                    diagnosed,
                    {
                        "request_caps_by_attempt": [
                            {"output_token_cap": caps[model], "attempts": per_arm}
                        ]
                    },
                    "failure arm",
                )
            for name, value in links.items():
                check_sha(value, f"score arm {name}")
                attributes[name][model][condition] = value
            reasons = diagnosed.get("failed_attempts_by_reason")
            count_outcomes(reasons, arm_failure_count, "failure arm")
            missing += reasons.get("missing_saved_response", 0)
            failed[model, condition] = arm_failure_count
    expect(
        acquisition,
        {
            **attributes,
            "verified_slots": design["main_calls"],
            "failed_attempts": sum(failed.values()),
        },
        "acquisition",
    )
    expect(
        failures,
        {
            "distinct_saved_response_body_count": design["main_calls"] - missing,
        },
        "failures",
    )
    return failed


def check_arm_claim_counts(metrics, slots, failed):
    invalid = metrics.get("invalid_outputs")
    claims = metrics.get("claim_count")
    unsupported = metrics.get("unsupported_claim_count")
    if any(type(value) is not int for value in (invalid, claims, unsupported)):
        raise ValueError("Score arm claim and invalid-output counts must be integers")
    valid = slots - invalid
    if (
        not failed <= invalid <= slots
        or not (
            CLAIM_SCHEMA["minItems"] * valid
            <= claims
            <= CLAIM_SCHEMA["maxItems"] * valid
        )
        or not 0 <= unsupported <= claims
    ):
        raise ValueError("Score arm has inconsistent claim or invalid-output counts")
    expect(
        metrics,
        {
            "confidence_n": valid,
            "unsupported_assertion_rate": rate(unsupported, claims),
        },
        "score arm",
    )
    return invalid, claims, unsupported


def check_score_endpoints(score, design, failed):
    complete = design["held_out_family_count"] * design["repeats"]
    slots = complete * len(design["variants"])
    max_claims = CLAIM_SCHEMA["maxItems"]
    for model, result in score["models"].items():
        comparison = mapping(result.get("comparison"), "score comparison")
        pairs = comparison.get("complete_case_pairs")
        object_with_fields(
            pairs,
            {
                "both_correct",
                "standard_only_correct",
                "grounded_only_correct",
                "neither_correct",
            },
            "complete case pairs",
        )
        count_outcomes(pairs, complete, "complete case pairs")
        actual = comparison.get("endpoints")
        object_with_fields(actual, set(PAIRED_CONDITIONS), "score endpoint arms")
        verified = {}
        for condition in PAIRED_CONDITIONS:
            arm = mapping(result["arms"][condition], "score arm")
            metrics = mapping(arm.get("metrics"), "score arm metrics")
            invalid, claims, unsupported = check_arm_claim_counts(
                metrics, slots, failed[model, condition]
            )
            correct = pairs["both_correct"] + pairs[f"{condition}_only_correct"]
            valid = slots - invalid
            if correct > valid:
                raise ValueError("Complete case correct count exceeds all valid responses")
            endpoint = mapping(actual[condition], "score endpoint arm")
            combined_rate = mapping(
                endpoint.get("invalid_or_unsupported_output_rate"),
                "score invalid-or-unsupported endpoint",
            )
            combined = combined_rate.get("numerator")
            minimum = invalid + (unsupported + max_claims - 1) // max_claims
            maximum = invalid + min(unsupported, valid)
            if type(combined) is not int or not minimum <= combined <= maximum:
                raise ValueError("Score arm has inconsistent invalid-or-unsupported count")
            counts = {
                "unsupported_assertion_rate": (unsupported, claims),
                "complete_case_accuracy": (correct, complete),
                "invalid_output_rate": (invalid, slots),
                "invalid_or_unsupported_output_rate": (combined, slots),
            }
            verified[condition] = {
                name: {
                    "numerator": numerator,
                    "denominator": denominator,
                    "rate": rate(numerator, denominator),
                }
                for name, (numerator, denominator) in counts.items()
            }
        expect(
            comparison,
            {
                "delta_direction": "grounded_minus_standard",
                "endpoints": verified,
                "deltas": deltas(verified),
            },
            "score comparison",
        )


def check_budget(budget, acquisition, scope, design):
    expect(
        budget,
        {
            "version": 1,
            "profile": scope["provider"],
            "source_kind": scope["source_kind"],
            "schedule_sha256": acquisition["schedule_sha256"],
            "requests_sha256": acquisition["requests_sha256"],
            "planning_scope_sha256": design["planning_scope_sha256"],
            "execution_authorized": False,
        },
        "budget",
    )
    for name in ("schedule_sha256", "requests_sha256", "budget_assumptions_sha256"):
        check_sha(budget.get(name), f"budget {name}")
    counts = budget.get("main_output_limit_counts_by_model")
    object_with_fields(counts, set(design["models"]), "budget models")
    for outcomes in counts.values():
        object_with_fields(outcomes, set(STATUSES), "budget output limit outcomes")
        count_outcomes(outcomes, design["main_calls_per_model"], "budget model")
    expect(
        budget,
        {
            "main_output_limits_verified": all(
                outcomes["within_assumption"] == design["main_calls_per_model"]
                for outcomes in counts.values()
            )
        },
        "budget",
    )
    if type(budget.get("estimate_within_supplied_budget")) is not bool:
        raise ValueError("budget estimate comparison must be a boolean")


def check_usage(usage, scope, score_file_sha256, design, failed):
    provider = scope["provider"]
    program = usage.get("expected_program")
    if (
        scope["source_kind"] != "provider_export"
        or not isinstance(program, str)
        or FUNDING.get(program) != provider
    ):
        raise ValueError(
            "Usage report requires a matching provider export and funding program"
        )
    expect(
        usage,
        {
            "version": 1,
            "analysis": "frozen_study_usage_reconciliation",
            "study_manifest_sha256": scope["study_manifest_sha256"],
            "provider": provider,
            "score_file_sha256": score_file_sha256,
            "planned_slots": design["calls_before_retry_reserve"],
        },
        "usage",
    )
    phase_sizes = {
        "study": design["main_calls_per_model"],
        "pilot/calibration": design["calibration"]["calls_per_model"],
    }
    object_with_fields(usage.get("phases"), set(phase_sizes), "usage phases")
    total = Counter()
    for name, per_model in phase_sizes.items():
        phase = mapping(usage["phases"][name], "usage phase")
        per_arm = per_model // len(design["conditions"])
        phase_arms = phase.get("arms")
        if not isinstance(phase_arms, list) or any(
            not isinstance(arm, dict)
            or not isinstance(arm.get("model"), str)
            or not isinstance(arm.get("condition"), str)
            or "outcomes" not in arm
            for arm in phase_arms
        ):
            raise ValueError("usage phase arms must be a list of arm objects")
        arms = {(arm["model"], arm["condition"]): arm for arm in phase_arms}
        if arms.keys() != failed.keys() or len(arms) != len(phase_arms):
            raise ValueError("usage phase does not cover every registered arm once")
        phase_counts = Counter()
        for key, arm in arms.items():
            count_outcomes(arm["outcomes"], per_arm, "usage arm")
            if name == "study":
                expect(arm, {"failed_slots": failed[key]}, "usage study arm")
            phase_counts.update(arm["outcomes"])
        expect(
            phase,
            {
                "planned_slots": sum(phase_counts.values()),
                "outcomes": dict(phase_counts),
            },
            "usage phase",
        )
        total.update(phase_counts)
    matched = total["matched"] == design["calls_before_retry_reserve"]
    expect(
        usage, {"outcomes": dict(total), "all_planned_slots_matched": matched}, "usage"
    )
    return {
        "expected_program": program,
        "matched_slots": total["matched"],
        "all_planned_slots_matched": matched,
    }


def check_review(review, manifest, acquisition, design, failed, sampling_plan=None):
    arms = sorted(failed)
    expect(
        review,
        {
            "version": 1,
            "partition": REVIEW_PARTITION,
            "study_manifest_sha256": manifest["manifest_sha256"],
            "transcript_source": manifest["settings"]["source_kind"],
            "review_plan_sha256": manifest["settings"]["semantic_review_plan_sha256"],
            "human_independence_verified": False,
            "provider_origin_verified": False,
            **{
                field: digest(
                    [acquisition[field][model][condition] for model, condition in arms]
                )
                for field in ARM_DIGESTS
            },
        },
        "review",
    )
    trial, families, claims = (
        review.get(field) for field in ("trial", "sampled_families", "claim_count")
    )
    if (
        review.get("ratings_source") not in REVIEW_SOURCES
        or type(trial) is not int
        or not 1 <= trial <= design["repeats"]
        or type(families) is not int
        or not 1 <= families <= design["held_out_family_count"]
        or type(claims) is not int
        or claims < 0
    ):
        raise ValueError("review has an invalid ratings source or sample scope")
    if sampling_plan is not None:
        expect(
            review,
            {
                "trial": sampling_plan["trial"],
                "sampled_families": sampling_plan["families"],
            },
            "review frozen sample",
        )
    if "family_cluster_agreement" in review:
        if sampling_plan is None:
            raise ValueError(
                "Family-cluster agreement requires its committed review plan"
            )
        claim_families = review.get("claim_families")
        minimum_families = 1 if claims else 0
        if type(
            claim_families
        ) is not int or not minimum_families <= claim_families <= min(families, claims):
            raise ValueError(
                "Review has an inconsistent number of families with claims"
            )
        expect(
            mapping(review["family_cluster_agreement"], "review interval scope"),
            {"sampled_families": families, "families_with_claims": claim_families},
            "review interval scope",
        )
    planned = families * len(design["variants"]) * len(arms)
    counts = review.get("response_counts")
    object_with_fields(
        counts,
        {"planned", "failed", "invalid_prediction", "valid_prediction"},
        "review response counts",
    )
    expect(counts, {"planned": planned}, "review")
    count_outcomes(
        {name: count for name, count in counts.items() if name != "planned"},
        planned,
        "review responses",
    )
    valid = counts["valid_prediction"]
    if (
        counts["failed"] > sum(failed.values())
        or not valid <= claims <= valid * CLAIM_SCHEMA["maxItems"]
    ):
        raise ValueError("review response counts disagree with its study or claims")
    inputs = review.get("file_sha256")
    object_with_fields(
        inputs, {"packet", "custodian", "first", "second"}, "review input digests"
    )
    for name, checksum in inputs.items():
        check_sha(checksum, f"review {name}")
    commitments = (
        {"rating_file_commitments_checked": True}
        if "rating_file_commitments_checked" in review
        else {}
    )
    expect(review, commitments, "review")
    return {
        "ratings_source": review["ratings_source"],
        "trial": trial,
        "sampled_families": families,
        "planned_slots": planned,
        "claim_count": claims,
        "sampling_plan_bytes_verified": sampling_plan is not None,
        "human_independence_verified": False,
        **commitments,
    }


def replay_content_sha(recorded, rebuilt, role):
    content = canonical(rebuilt)
    if content != canonical(recorded):
        raise ValueError(f"Recorded {role} differs from deterministic replay")
    return sha256(content).hexdigest()


def check_review_issue(issue, review):
    role = "review issue receipt"
    object_with_fields(
        issue,
        set(REVIEW_BINDINGS)
        | {
            "version",
            "packet_sha256",
            "blank_sha256",
            "custodian_sha256",
            "human_independence_verified",
        },
        role,
    )
    expect(
        issue,
        {
            "version": 1,
            **{field: review[field] for field in REVIEW_BINDINGS},
            "packet_sha256": review["file_sha256"]["packet"],
            "custodian_sha256": review["file_sha256"]["custodian"],
            "human_independence_verified": False,
        },
        role,
    )
    check_sha(issue["blank_sha256"], "review issue blank template")


def replay_review_content(recorded, issue, paths):
    ratings = (
        {
            f"{name}_sha256": recorded["file_sha256"][name]
            for name in ("first", "second")
        }
        if "rating_file_commitments_checked" in recorded
        else {}
    )
    rebuilt = compare_ratings(
        *paths,
        issue["packet_sha256"],
        issue["custodian_sha256"],
        recorded["ratings_source"],
        partition=REVIEW_PARTITION,
        binding_fields=REVIEW_BINDINGS,
        include_family_intervals="family_cluster_agreement" in recorded,
        **ratings,
    )
    return replay_content_sha(recorded, rebuilt, "semantic review")


def replay_adjudication_content(recorded, review, original_paths, adjudication_paths):
    packet, _, first, second = original_paths
    directory, ratings = adjudication_paths
    inputs = {
        name: (path, review["file_sha256"][name])
        for name, path in (("packet", packet), ("first", first), ("second", second))
    }
    rebuilt = seal_adjudication(
        inputs,
        Path(directory),
        recorded["issue_receipt_sha256"],
        (ratings, recorded["adjudicator_ratings_sha256"]),
        recorded["adjudication_source"],
    )
    content_sha256 = replay_content_sha(recorded, rebuilt, "semantic adjudication")
    return {
        "content_sha256": content_sha256,
        "adjudication_source": rebuilt["adjudication_source"],
        "disputed_claims": rebuilt["disputed_claims"],
        "outcomes": rebuilt["outcomes"],
        "human_independence_verified": False,
    }


def replay_review_source(manifest, documents, paths, *, observations, calibration, arms):
    sources = [tuple(read_json(path) for path in group) for group in calibration]
    verify_manifest(manifest, manifest["settings"], sources)
    cohort = load_observations(read_json_bytes(observations), manifest)
    captures = (tuple(read_json(path) for path in group) for group in arms)
    receipt, receipt_digest = documents["review_issue"]
    packet, custodian, _, _ = paths
    rebuilt = verify_issued_source(
        manifest,
        cohort,
        documents["review_plan"][0],
        captures,
        sources,
        issued=receipt,
        issue_sha256=receipt_digest,
        packet=read_json_bytes(packet),
        custodian=read_json_bytes(custodian),
    )
    return {
        "content_sha256": sha256(canonical(rebuilt)).hexdigest(),
        "observation_cases": len(cohort),
    }


def verify_acquisition_replay(
    manifest, cohort, captures, sources, *, reports, acquisition_inputs, raw_captures
):
    if len(raw_captures) != len(captures):
        raise ValueError("Supply one raw capture per replay arm in the same order")
    schedule_path, request_path, journal_path, assumptions_path = acquisition_inputs
    schedule = read_json(schedule_path)
    requests = read_json_bytes(request_path)
    acquisition = reports["acquisition"]
    schedule_sha, requests_sha = (
        acquisition["schedule_sha256"],
        acquisition["requests_sha256"],
    )
    rebuilt_acquisition = audit_acquisition(
        manifest,
        cohort,
        captures,
        sources,
        schedule,
        schedule_sha,
        requests,
        requests_sha,
        read_json(journal_path),
    )
    verified = {
        "acquisition": replay_content_sha(
            acquisition, rebuilt_acquisition, "acquisition report"
        )
    }
    rebuilt_budget = audit_budget(
        schedule,
        schedule_sha,
        requests,
        requests_sha,
        read_json(assumptions_path),
        manifest["settings"]["calibration_repeats"],
    )
    verified["budget"] = replay_content_sha(
        reports["budget"], rebuilt_budget, "budget report"
    )
    failure_reports = reports["failures"]["models"]
    capture_sources = (
        (
            plan,
            transcript,
            raw_path,
            failure_reports[plan["model"]]["arms"][plan["condition"]]["capture_sha256"],
        )
        for (plan, transcript), raw_path in zip(captures, raw_captures, strict=True)
    )
    rebuilt_failures = compare_failures(manifest, cohort, capture_sources, sources)
    verified["failures"] = replay_content_sha(
        reports["failures"], rebuilt_failures, "failures report"
    )
    return verified


def verify_score_replay(
    manifest, recorded_score, *, custody, calibration, arms, related=None
):
    settings_path, observations_path, references_path = custody
    settings = read_json(settings_path)
    sources = [tuple(read_json(path) for path in group) for group in calibration]
    verify_manifest(manifest, settings, sources)
    cohort = load_observations(read_json_bytes(observations_path), manifest)
    cases = join_references(cohort, read_json_bytes(references_path), manifest)
    captures = tuple(tuple(read_json(path) for path in group) for group in arms)
    rebuilt = score_study(manifest, cohort, cases, captures, sources)
    verified = {
        "score_content_sha256": replay_content_sha(recorded_score, rebuilt, "score"),
        "scored_cases": len(cases),
    }
    if related is not None:
        verified["acquisition_report_content_sha256"] = verify_acquisition_replay(
            manifest, cohort, captures, sources, **related
        )
    return verified


def replay_usage_content(
    manifest, score_file, recorded_usage, *, calibration, arms, database
):
    rebuilt = reconcile_study(
        manifest,
        manifest["settings"],
        *score_file,
        (tuple(read_json(path) for path in group) for group in arms),
        [tuple(read_json(path) for path in group) for group in calibration],
        database,
        recorded_usage["expected_program"],
    )
    return replay_content_sha(recorded_usage, rebuilt, "usage")


def verify_reports(
    documents,
    *,
    replay=None,
    acquisition_replay=None,
    review_replay=None,
    review_source_replay=None,
    adjudication_replay=None,
    usage_replay=None,
):
    if acquisition_replay is not None and replay is None:
        raise ValueError("Acquisition replay requires score replay inputs")
    if review_source_replay is not None and review_replay is None:
        raise ValueError("Semantic review source replay requires agreement replay inputs")
    reports, hashes = read_pinned(documents)
    if ("adjudication" in reports) != (adjudication_replay is not None):
        raise ValueError(
            "Supply the pinned adjudication report and its replay inputs together"
        )
    if adjudication_replay is not None and review_replay is None:
        raise ValueError("Semantic adjudication requires replay of the original agreement")
    manifest = reports["manifest"]
    check_manifest_digest(manifest)
    settings = mapping(manifest.get("settings"), "manifest settings")
    check_settings(settings)
    design = plan_study(
        settings["profile"], calibration_repeats=settings["calibration_repeats"]
    )
    expect(
        manifest,
        {
            "version": 1,
            "purpose": "provider_study_preflight",
            "design": {key: design[key] for key in DESIGN_FIELDS},
        },
        "manifest",
    )
    manifest_metrics = mapping(manifest.get("metrics"), "manifest metrics")
    if (
        manifest_metrics.get("interval") != INTERVAL
        or not design["calibration"]["calls"]
    ):
        raise ValueError(
            "Manifest interval or calibration scope differs from the study"
        )
    scope = {
        "study_manifest_sha256": manifest["manifest_sha256"],
        "provider": settings["profile"],
        "source_kind": settings["source_kind"],
    }
    acquisition, score, failures, budget = (
        reports[name] for name in REQUIRED_REPORTS[1:]
    )
    for role in ("acquisition", "score", "failures"):
        expect(reports[role], {"version": 1, **scope}, role)
    expect(acquisition, {"method": METHOD}, "acquisition")
    check_sha(acquisition.get("journal_sha256"), "acquisition journal")
    expect(
        score,
        {
            "analysis": "synthetic_scoring_rehearsal"
            if scope["source_kind"] == "synthetic_fixture"
            else "declared_held_out_captures",
            "families_scored": design["held_out_family_count"],
            "interval": INTERVAL,
        },
        "score",
    )
    expect(
        failures,
        {
            "analysis": "exploratory_paired_acquisition_failures",
            "family_count": design["held_out_family_count"],
            "interval": INTERVAL,
        },
        "failures",
    )
    failed = check_main_arms(
        score, failures, acquisition, design, settings.get("output_token_caps", {})
    )
    check_score_endpoints(score, design, failed)
    family_comparisons = check_family_comparisons(score, manifest)
    check_budget(budget, acquisition, scope, design)
    sampling_plan = reports.get("review_plan")
    if sampling_plan is not None:
        if "review" not in reports:
            raise ValueError("Supply a semantic review comparison with its plan")
        if hashes["review_plan"] != settings["semantic_review_plan_sha256"]:
            raise ValueError("Review plan bytes differ from the frozen commitment")
        validate_review_plan(
            sampling_plan, design["repeats"], design["held_out_family_count"]
        )
    usage = (
        check_usage(reports["usage"], scope, hashes["score"], design, failed)
        if "usage" in reports
        else None
    )
    if usage_replay is not None and usage is None:
        raise ValueError("Usage replay requires a pinned usage report")
    review = (
        check_review(
            reports["review"], manifest, acquisition, design, failed, sampling_plan
        )
        if "review" in reports
        else None
    )
    issue = reports.get("review_issue")
    if issue is not None:
        if review is None or sampling_plan is None:
            raise ValueError(
                "Supply the semantic review and its committed plan with the issue receipt"
            )
        check_review_issue(issue, reports["review"])
        review["issue_receipt_link_verified"] = True
    if review_replay is not None:
        if issue is None:
            raise ValueError("Semantic review replay requires the pinned issue receipt")
        if review_source_replay is not None:
            review["source_replay"] = replay_review_source(
                manifest, documents, review_replay, **review_source_replay
            )
        review["review_content_sha256"] = replay_review_content(
            reports["review"], issue, review_replay
        )
        if adjudication_replay is not None:
            review["adjudication"] = replay_adjudication_content(
                reports["adjudication"],
                reports["review"],
                review_replay,
                adjudication_replay,
            )
    related = (
        {**acquisition_replay, "reports": reports}
        if acquisition_replay is not None
        else None
    )
    replayed = (
        verify_score_replay(manifest, score, **replay, related=related)
        if replay is not None
        else None
    )
    if usage_replay is not None:
        usage["usage_report_content_sha256"] = replay_usage_content(
            manifest, documents["score"], reports["usage"], **usage_replay
        )
    observed_cases = max(
        replayed["scored_cases"] if replayed is not None else 0,
        review["source_replay"]["observation_cases"]
        if review_source_replay is not None
        else 0,
    )
    return {
        "version": 1,
        "purpose": "verified_report_links",
        **scope,
        "report_file_sha256": hashes,
        "scheduled_main_slots": design["main_calls"],
        "failed_main_slots": sum(failed.values()),
        "score_endpoint_totals_checked": True,
        "budget_estimate_within_assumptions": budget["estimate_within_supplied_budget"],
        "main_output_limits_verified": budget["main_output_limits_verified"],
        "declared_usage_coverage": usage,
        **(
            {
                "fixed_cutoff_family_outcomes": {
                    "by_model": family_comparisons,
                    "interval_support_checked": True,
                }
            }
            if family_comparisons
            else {}
        ),
        **({"semantic_review": review} if review is not None else {}),
        **({"score_replay": replayed} if replayed is not None else {}),
        "provider_origin_verified": False,
        "billing_verified": False,
        "execution_authorized": False,
        "api_calls_this_command": 0,
        "held_out_cases_loaded": (
            observed_cases if scope["source_kind"] == "provider_export" else 0
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for role in (*REQUIRED_REPORTS, *OPTIONAL_REPORTS):
        parser.add_argument(
            f"--{role.replace('_', '-')}",
            nargs=2,
            metavar=("FILE", "RECORDED_SHA256"),
            required=role in REQUIRED_REPORTS,
        )
    parser.add_argument(
        "--replay-custody", nargs=3, metavar=("SETTINGS", "OBSERVATIONS", "REFERENCES")
    )
    parser.add_argument(
        "--replay-calibration",
        action="append",
        nargs=3,
        metavar=("PLAN", "TRANSCRIPT", "FIT"),
    )
    parser.add_argument(
        "--replay-arm", action="append", nargs=2, metavar=("PLAN", "TRANSCRIPT")
    )
    parser.add_argument("--replay-usage-ledger", metavar="DATABASE")
    parser.add_argument(
        "--replay-acquisition",
        nargs=4,
        metavar=("SCHEDULE", "REQUESTS", "JOURNAL", "ASSUMPTIONS"),
    )
    parser.add_argument("--replay-raw-capture", action="append", metavar="CAPTURE")
    parser.add_argument(
        "--replay-review", nargs=4, metavar=("PACKET", "CUSTODIAN", "FIRST", "SECOND")
    )
    parser.add_argument("--replay-review-source", metavar="OBSERVATIONS")
    parser.add_argument(
        "--replay-adjudication", nargs=2, metavar=("ISSUED_DIRECTORY", "RATINGS")
    )
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    replay_sources = {
        "calibration": args.replay_calibration,
        "arms": args.replay_arm,
    }
    if args.replay_custody and not all(replay_sources.values()):
        parser.error(
            "--replay-custody, --replay-calibration and --replay-arm are required together"
        )
    if args.replay_usage_ledger and (
        not args.usage or not all(replay_sources.values())
    ):
        parser.error(
            "--replay-usage-ledger requires --usage, --replay-calibration and --replay-arm"
        )
    if args.replay_review_source and (
        not args.replay_review or not all(replay_sources.values())
    ):
        parser.error(
            "--replay-review-source requires --replay-review, --replay-calibration "
            "and --replay-arm"
        )
    if any(replay_sources.values()) and not (
        args.replay_custody or args.replay_usage_ledger or args.replay_review_source
    ):
        parser.error(
            "Supply --replay-custody, --replay-usage-ledger or "
            "--replay-review-source with capture inputs"
        )
    replay = (
        {**replay_sources, "custody": args.replay_custody}
        if args.replay_custody
        else None
    )
    usage_replay = (
        {**replay_sources, "database": args.replay_usage_ledger}
        if args.replay_usage_ledger
        else None
    )
    acquisition_replay = {
        "acquisition_inputs": args.replay_acquisition,
        "raw_captures": args.replay_raw_capture,
    }
    if any(acquisition_replay.values()) and (
        not all(acquisition_replay.values()) or replay is None
    ):
        parser.error(
            "--replay-acquisition and --replay-raw-capture require all score replay options"
        )
    if args.replay_review and not all(
        (args.review, args.review_plan, args.review_issue)
    ):
        parser.error(
            "--replay-review requires --review, --review-plan and --review-issue"
        )
    if bool(args.adjudication) != bool(args.replay_adjudication):
        parser.error("--adjudication and --replay-adjudication are required together")
    if args.replay_adjudication and not args.replay_review:
        parser.error("--replay-adjudication requires --replay-review")
    try:
        documents = {
            role: (read_json_bytes(pair[0]), pair[1])
            for role in (*REQUIRED_REPORTS, *OPTIONAL_REPORTS)
            if (pair := getattr(args, role)) is not None
        }
        write_json(
            args.out,
            verify_reports(
                documents,
                replay=replay,
                acquisition_replay=acquisition_replay
                if args.replay_acquisition
                else None,
                review_replay=args.replay_review,
                review_source_replay=(
                    {**replay_sources, "observations": args.replay_review_source}
                    if args.replay_review_source
                    else None
                ),
                adjudication_replay=args.replay_adjudication,
                usage_replay=usage_replay,
            ),
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        ArithmeticError,
        RecursionError,
        sqlite3.Error,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
