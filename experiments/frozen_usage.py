"""Reconcile all planned study and calibration receipts against one ledger snapshot."""

import argparse
import sqlite3
from collections import Counter
from decimal import Decimal
from hashlib import sha256

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from aegvanta_bench.ledger import FUNDING
from aegvanta_bench.usage_amounts import exact_costs
from experiments.frozen_study import request_ids, verify_captures
from experiments.offline_transcripts import (
    decode_json,
    object_with_fields,
    read_json,
    read_json_bytes,
)
from experiments.study_manifest import verify_manifest
from experiments.usage_reconciliation import fetch_receipts, match_receipt

PLAN_FIELDS = {
    "version",
    "study_manifest_sha256",
    "source_kind",
    "provider",
    "model",
    "condition",
    "capture_id",
    "repeats",
    "observations_sha256",
    "prompt_sha256",
    "requests",
}


def check_report(manifest, content, score_sha256):
    if sha256(content).hexdigest() != score_sha256:
        raise ValueError("Score report differs from the separately recorded SHA-256")
    score = decode_json(content)
    design, settings = manifest["design"], manifest["settings"]
    if (
        not isinstance(score, dict)
        or type(score.get("version")) is not int
        or score.get("version") != 1
        or score.get("analysis") != "declared_held_out_captures"
        or score.get("source_kind") != "provider_export"
        or score.get("study_manifest_sha256") != manifest["manifest_sha256"]
        or score.get("provider") != settings["profile"]
        or type(score.get("families_scored")) is not int
        or score.get("families_scored") != design["held_out_family_count"]
        or not isinstance(score.get("models"), dict)
        or set(score["models"]) != set(design["models"])
        or any(
            not isinstance(model, dict)
            or not isinstance(model.get("arms"), dict)
            or set(model["arms"]) != set(design["conditions"])
            for model in score["models"].values()
        )
    ):
        raise ValueError("Score report differs from the registered provider study")
    return score


def verify_scored_arm(manifest, score, plan, transcript):
    object_with_fields(plan, PLAN_FIELDS, "frozen capture plan")
    model, condition = plan["model"], plan["condition"]
    design, settings = manifest["design"], manifest["settings"]
    if model not in design["models"] or condition not in design["conditions"]:
        raise ValueError("Unregistered accounting arm")
    per_repeat = design["held_out_family_count"] * len(design["variants"])
    expected = {
        "version": 1,
        "source_kind": settings["source_kind"],
        "provider": settings["profile"],
        "repeats": design["repeats"],
        "study_manifest_sha256": manifest["manifest_sha256"],
        "observations_sha256": settings["custody"]["observations_sha256"],
        "prompt_sha256": manifest["prompts_sha256"][condition],
    }
    arm = score["models"][model]["arms"][condition]
    if (
        not isinstance(arm, dict)
        or not isinstance(arm.get("metrics"), dict)
        or type(plan["version"]) is not int
        or type(plan["repeats"]) is not int
        or any(plan[key] != value for key, value in expected.items())
        or not isinstance(plan["requests"], dict)
        or len(plan["requests"]) != per_repeat
        or arm.get("plan_sha256") != digest(plan)
        or arm.get("transcript_sha256") != digest(transcript)
        or arm["metrics"].get("cases") != per_repeat * plan["repeats"]
    ):
        raise ValueError("Capture artifacts differ from the sealed score report")


def receipt_groups(manifest, score, captures, calibration):
    checked = verify_captures(
        manifest,
        captures,
        calibration,
        lambda plan, transcript: verify_scored_arm(manifest, score, plan, transcript),
    )
    groups = {
        ("pilot/calibration", plan["model"], plan["condition"]): transcript
        for plan, transcript, _ in calibration
    }
    for (model, condition), (_, transcript, (_, ids, failures)) in checked.items():
        expected = score["models"][model]["arms"][condition]
        if (
            expected.get("declared_provider_request_ids") != ids
            or expected.get("failed_attempts") != failures
        ):
            raise ValueError("Capture counts differ from the sealed score report")
        groups["study", model, condition] = transcript
    return groups


def collect_costs(groups, receipts, provider, program):
    outcomes = {}
    amounts = {}
    failures = Counter()
    matched_failures = Counter()
    for group, transcript in sorted(groups.items()):
        _, model, _ = group
        counts = Counter()
        terms = []
        for row in transcript["records"]:
            status, amount = match_receipt(
                receipts, provider, row["provider_request_id"], model, program
            )
            counts[status] += 1
            if row["status"] == "failed":
                failures[group] += 1
                matched_failures[group] += status == "matched"
            if amount is not None:
                terms.append((Decimal(1), amount))
        outcomes[group] = counts
        amounts[group] = terms
    per_arm, total = exact_costs(amounts, denominator=1)
    phase_names = ("pilot/calibration", "study")
    per_phase, _ = exact_costs(
        {
            phase: [
                (Decimal(1), value)
                for (key, _, _), value in per_arm.items()
                if key == phase
            ]
            for phase in phase_names
        },
        denominator=1,
    )
    phases = {}
    combined = Counter()
    for phase in phase_names:
        counts = Counter()
        arms = []
        for group, statuses in outcomes.items():
            label, model, condition = group
            if label != phase:
                continue
            counts.update(statuses)
            arms.append(
                {
                    "model": model,
                    "condition": condition,
                    "outcomes": dict(statuses),
                    "failed_slots": failures[group],
                    "failed_slots_with_matched_receipts": matched_failures[group],
                    "matched_gross_usd_estimate": str(per_arm[group])
                    if statuses["matched"]
                    else None,
                }
            )
        phases[phase] = {
            "planned_slots": sum(counts.values()),
            "outcomes": dict(counts),
            "failed_slots": sum(arm["failed_slots"] for arm in arms),
            "failed_slots_with_matched_receipts": sum(
                arm["failed_slots_with_matched_receipts"] for arm in arms
            ),
            "matched_gross_usd_estimate": str(per_phase[phase])
            if counts["matched"]
            else None,
            "arms": arms,
        }
        combined.update(counts)
    slots = sum(combined.values())
    return {
        "planned_slots": slots,
        "outcomes": dict(combined),
        "phases": phases,
        "matched_gross_usd_estimate": str(total) if combined["matched"] else None,
        "all_planned_slots_matched": combined["matched"] == slots,
        "planned_slots_gross_usd_estimate": str(total)
        if combined["matched"] == slots
        else None,
    }


def reconcile_study(
    manifest, settings, content, score_sha256, captures, calibration, database, program
):
    if settings["source_kind"] != "provider_export":
        raise ValueError(
            "Only declared provider exports can be reconciled to the ledger"
        )
    provider = settings["profile"]
    if FUNDING.get(program) != provider:
        raise ValueError("Expected funding program must match the study provider")
    verify_manifest(manifest, settings, calibration)
    score = check_report(manifest, content, score_sha256)
    groups = receipt_groups(manifest, score, captures, calibration)
    identifiers = sorted(
        set().union(*(request_ids(transcript) for transcript in groups.values()))
    )
    receipts = fetch_receipts(database, provider, identifiers)
    return {
        "version": 1,
        "analysis": "frozen_study_usage_reconciliation",
        "study_manifest_sha256": manifest["manifest_sha256"],
        "score_file_sha256": score_sha256,
        "provider": provider,
        "expected_program": program,
        "declared_provider_request_ids": len(identifiers),
        **collect_costs(groups, receipts, provider, program),
        "billing_verified": False,
        "provider_origin_verified": False,
        "outside_plan_usage_reconciled": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("manifest", "settings", "score", "score-sha256", "database", "out"):
        parser.add_argument(f"--{field}", required=True)
    parser.add_argument("--program", choices=FUNDING, required=True)
    parser.add_argument(
        "--calibration",
        nargs=3,
        action="append",
        required=True,
        metavar=("PLAN", "TRANSCRIPT", "FIT"),
    )
    parser.add_argument(
        "--arm", nargs=2, action="append", required=True, metavar=("PLAN", "TRANSCRIPT")
    )
    args = parser.parse_args()
    try:
        result = reconcile_study(
            read_json(args.manifest),
            read_json(args.settings),
            read_json_bytes(args.score),
            args.score_sha256,
            (tuple(read_json(path) for path in arm) for arm in args.arm),
            [tuple(read_json(path) for path in arm) for arm in args.calibration],
            args.database,
            args.program,
        )
        write_json(args.out, result)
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
