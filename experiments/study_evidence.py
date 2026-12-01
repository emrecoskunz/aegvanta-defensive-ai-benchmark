"""Verify that separately pinned reports refer to the same frozen study."""

import argparse
import re
from collections import Counter
from hashlib import sha256

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import REVIEW_SOURCES
from aegvanta_bench.dataset import digest
from aegvanta_bench.evidence import CLAIM_SCHEMA
from aegvanta_bench.ledger import FUNDING
from experiments.frozen_acquisition import METHOD
from experiments.frozen_claim_review import PARTITION as REVIEW_PARTITION
from experiments.frozen_claim_review import validate_review_plan
from experiments.frozen_study import INTERVAL
from experiments.offline_transcripts import (
    decode_json,
    object_with_fields,
    read_json_bytes,
)
from experiments.request_budget import STATUSES
from experiments.study_budget import plan_study
from experiments.study_manifest import (
    DESIGN_FIELDS,
    check_manifest_digest,
    check_settings,
)

REQUIRED_REPORTS = ("manifest", "acquisition", "score", "failures", "budget")
OPTIONAL_REPORTS = ("usage", "review", "review_plan")
ARM_DIGESTS = ("plan_sha256", "transcript_sha256")


def expect(document, values, role):
    for name, value in values.items():
        if name not in document or digest(document[name]) != digest(value):
            raise ValueError(f"{role} disagrees on {name}")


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


def check_main_arms(score, failures, acquisition, design, caps):
    models, conditions = design["models"], design["conditions"]
    per_arm = design["main_calls_per_model"] // len(conditions)
    attributes = {name: {model: {} for model in models} for name in ARM_DIGESTS}
    failed, missing = {}, 0
    for role, report in (("score", score), ("failures", failures)):
        object_with_fields(report["models"], set(models), f"{role} models")
        for model in models:
            object_with_fields(
                report["models"][model]["arms"], set(conditions), f"{role} conditions"
            )
    for model in models:
        for condition in conditions:
            scored = score["models"][model]["arms"][condition]
            diagnosed = failures["models"][model]["arms"][condition]
            arm_failure_count = scored["failed_attempts"]
            if (
                type(arm_failure_count) is not int
                or not 0 <= arm_failure_count <= per_arm
            ):
                raise ValueError("score has an invalid failed-attempt count")
            expect(scored["metrics"], {"cases": per_arm}, "score arm")
            links = {name: scored[name] for name in ARM_DIGESTS}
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
            check_sha(diagnosed["capture_sha256"], "failure arm capture")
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
            reasons = diagnosed["failed_attempts_by_reason"]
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
        check_sha(budget[name], f"budget {name}")
    counts = budget["main_output_limit_counts_by_model"]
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
    if type(budget["estimate_within_supplied_budget"]) is not bool:
        raise ValueError("budget estimate comparison must be a boolean")


def check_usage(usage, scope, score_file_sha256, design, failed):
    provider = scope["provider"]
    program = usage["expected_program"]
    if scope["source_kind"] != "provider_export" or FUNDING.get(program) != provider:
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
    object_with_fields(usage["phases"], set(phase_sizes), "usage phases")
    total = Counter()
    for name, per_model in phase_sizes.items():
        phase = usage["phases"][name]
        per_arm = per_model // len(design["conditions"])
        arms = {(arm["model"], arm["condition"]): arm for arm in phase["arms"]}
        if arms.keys() != failed.keys() or len(arms) != len(phase["arms"]):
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
        review[field] for field in ("trial", "sampled_families", "claim_count")
    )
    if (
        review["ratings_source"] not in REVIEW_SOURCES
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
        claim_families = review["claim_families"]
        minimum_families = 1 if claims else 0
        if (
            type(claim_families) is not int
            or not minimum_families <= claim_families <= min(families, claims)
        ):
            raise ValueError(
                "Review has an inconsistent number of families with claims"
            )
        expect(
            review["family_cluster_agreement"],
            {"sampled_families": families, "families_with_claims": claim_families},
            "review interval scope",
        )
    planned = families * len(design["variants"]) * len(arms)
    counts = review["response_counts"]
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
    inputs = review["file_sha256"]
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


def verify_reports(documents):
    reports, hashes = read_pinned(documents)
    manifest = reports["manifest"]
    check_manifest_digest(manifest)
    settings = manifest["settings"]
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
    if (
        manifest["metrics"]["interval"] != INTERVAL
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
    check_sha(acquisition["journal_sha256"], "acquisition journal")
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
    return {
        "version": 1,
        "purpose": "verified_report_links",
        **scope,
        "report_file_sha256": hashes,
        "scheduled_main_slots": design["main_calls"],
        "failed_main_slots": sum(failed.values()),
        "budget_estimate_within_assumptions": budget["estimate_within_supplied_budget"],
        "main_output_limits_verified": budget["main_output_limits_verified"],
        "declared_usage_coverage": usage,
        **(
            {
                "semantic_review": check_review(
                    reports["review"],
                    manifest,
                    acquisition,
                    design,
                    failed,
                    sampling_plan,
                )
            }
            if "review" in reports
            else {}
        ),
        "provider_origin_verified": False,
        "billing_verified": False,
        "execution_authorized": False,
        "api_calls_this_command": 0,
        "held_out_cases_loaded": 0,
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
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        documents = {
            role: (read_json_bytes(pair[0]), pair[1])
            for role in (*REQUIRED_REPORTS, *OPTIONAL_REPORTS)
            if (pair := getattr(args, role)) is not None
        }
        write_json(args.out, verify_reports(documents))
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
