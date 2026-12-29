import json
import sqlite3
import unittest
from contextlib import closing
from copy import deepcopy
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import digest
from aegvanta_bench.ledger import record_usage
from experiments.frozen_usage import collect_costs, reconcile_study
from experiments.paired_comparison import deltas
from experiments.study_manifest import build_manifest
from test_study_manifest import calibration_sources, settings_for
from test_usage_reconciliation import PROGRAMS, receipt


def declared_study_fixture(profile, *, settings=None):
    if settings is None:
        settings = settings_for(profile, "provider_export")
        settings["calibration_repeats"] = 1
    calibration = calibration_sources(settings)
    manifest = build_manifest(settings, calibration)
    design = manifest["design"]
    cases = design["held_out_family_count"] * len(design["variants"])
    score = {
        "version": 1,
        "analysis": "declared_held_out_captures",
        "study_manifest_sha256": manifest["manifest_sha256"],
        "provider": profile,
        "source_kind": "provider_export",
        "families_scored": design["held_out_family_count"],
        "models": {model: {"arms": {}} for model in design["models"]},
    }
    captures = []
    for index, (model, condition) in enumerate(
        product(design["models"], design["conditions"])
    ):
        plan = {
            "version": 1,
            "study_manifest_sha256": manifest["manifest_sha256"],
            "provider": profile,
            "source_kind": "provider_export",
            "capture_id": f"fixture-{index}",
            "model": model,
            "condition": condition,
            "repeats": design["repeats"],
            "observations_sha256": settings["custody"]["observations_sha256"],
            "prompt_sha256": manifest["prompts_sha256"][condition],
            "requests": {
                f"C-{counter:020x}": digest(profile, index, counter)
                for counter in range(cases)
            },
        }
        records = [
            {
                "trial": trial,
                "case_id": case,
                "request_sha256": key,
                "status": "response",
                "output": "{}",
                "provider_request_id": f"fictional-study-request-{index}-{trial}-{position}",
            }
            for trial in range(1, plan["repeats"] + 1)
            for position, (case, key) in enumerate(plan["requests"].items())
        ]
        if condition == "standard":
            records[0].update(status="failed", output=None)
            records[1].update(status="failed", output=None, provider_request_id=None)
        transcript = {"version": 1, "plan_sha256": digest(plan), "records": records}
        score["models"][model]["arms"][condition] = {
            "plan_sha256": digest(plan),
            "transcript_sha256": digest(transcript),
            "declared_provider_request_ids": sum(
                row["provider_request_id"] is not None for row in records
            ),
            "failed_attempts": sum(row["status"] == "failed" for row in records),
            "metrics": {
                "cases": len(records),
                "invalid_outputs": len(records),
                "claim_count": 0,
                "unsupported_claim_count": 0,
                "unsupported_assertion_rate": None,
                "confidence_n": 0,
            },
        }
        captures.append((plan, transcript))
    complete = design["held_out_family_count"] * design["repeats"]
    slots = cases * design["repeats"]
    for model in score["models"].values():
        totals = {
            condition: {
                "unsupported_assertion_rate": {
                    "numerator": 0, "denominator": 0, "rate": None,
                },
                "complete_case_accuracy": {
                    "numerator": 0, "denominator": complete, "rate": 0.0,
                },
                "invalid_output_rate": {
                    "numerator": slots, "denominator": slots, "rate": 1.0,
                },
                "invalid_or_unsupported_output_rate": {
                    "numerator": slots, "denominator": slots, "rate": 1.0,
                },
            }
            for condition in design["conditions"]
        }
        model["comparison"] = {
            "delta_direction": "grounded_minus_standard",
            "endpoints": totals,
            "deltas": deltas(totals),
            "complete_case_pairs": {
                "both_correct": 0,
                "standard_only_correct": 0,
                "grounded_only_correct": 0,
                "neither_correct": complete,
            },
        }
    return manifest, settings, score, captures, calibration


def seal(score):
    raw = json.dumps(score).encode()
    return raw, sha256(raw).hexdigest()


class FrozenUsageTests(unittest.TestCase):
    def test_partial_study_reconciliation_keeps_funding_and_phase_boundaries(self):
        manifest, settings, score, captures, calibration = declared_study_fixture(
            "openai"
        )
        plan, main = next(
            pair for pair in captures if pair[0]["condition"] == "standard"
        )
        cal_plan, cal, _ = calibration[0]
        rows = main["records"]
        with TemporaryDirectory() as folder:
            db = Path(folder) / "shared.sqlite"
            for index, overrides in (
                (0, {}),
                (2, {}),
                (3, {"program": "openai_cybersecurity_grant"}),
                (4, {"model": "wrong-model"}),
                (6, {}),
            ):
                record_usage(
                    db,
                    receipt(
                        rows[index]["provider_request_id"],
                        **{"model": plan["model"], **overrides},
                    ),
                )
            record_usage(db, receipt(rows[5]["provider_request_id"], "anthropic"))
            record_usage(
                db,
                receipt(
                    cal["records"][0]["provider_request_id"], model=cal_plan["model"]
                ),
            )
            with closing(sqlite3.connect(db)) as edit, edit:
                edit.execute(
                    "UPDATE usage SET usd_estimate='1.00' WHERE request_id=?",
                    (rows[6]["provider_request_id"],),
                )
            before = db.read_bytes()
            with patch("socket.socket", side_effect=AssertionError("network accessed")):
                result = reconcile_study(
                    manifest,
                    settings,
                    *seal(score),
                    captures,
                    calibration,
                    db,
                    PROGRAMS["openai"],
                )
            self.assertEqual(db.read_bytes(), before)
        self.assertEqual(result["planned_slots"], 3276)
        self.assertEqual(result["outcomes"]["matched"], 3)
        self.assertEqual(result["outcomes"]["program_mismatch"], 1)
        self.assertEqual(result["outcomes"]["model_mismatch"], 1)
        self.assertEqual(result["outcomes"]["no_request_id"], 1)
        self.assertEqual(result["outcomes"]["amount_mismatch"], 1)
        self.assertEqual(result["outcomes"]["missing_receipt"], 3269)
        self.assertEqual(
            result["phases"]["study"]["failed_slots_with_matched_receipts"], 1
        )
        self.assertEqual(
            result["phases"]["pilot/calibration"]["outcomes"]["matched"], 1
        )
        self.assertEqual(
            Decimal(result["matched_gross_usd_estimate"]), Decimal("0.00000003")
        )
        self.assertIsNone(result["planned_slots_gross_usd_estimate"])
        self.assertFalse(result["outside_plan_usage_reconciled"])
        self.assertNotIn("fictional-study-request", json.dumps(result))
        self.assertNotIn(rows[0]["case_id"], json.dumps(result))

    def test_sealed_artifact_changes_and_cross_phase_replay_fail_before_ledger_reads(
        self,
    ):
        m, settings, score, captures, calibration = declared_study_fixture("openai")
        raw, checksum = seal(score)
        program = PROGRAMS["openai"]
        with patch(
            "experiments.frozen_usage.fetch_receipts",
            side_effect=AssertionError("ledger opened"),
        ):
            for content, name, regex in (
                (raw + b" ", program, "recorded SHA-256"),
                (raw, PROGRAMS["anthropic"], "match the study provider"),
            ):
                with (
                    self.subTest(regex=regex),
                    self.assertRaisesRegex(ValueError, regex),
                ):
                    reconcile_study(
                        m,
                        settings,
                        content,
                        checksum,
                        captures,
                        calibration,
                        "missing.sqlite",
                        name,
                    )
            damaged = deepcopy(captures)
            plan, transcript = damaged[0]
            transcript["records"][0]["output"] = "changed"
            with self.assertRaisesRegex(ValueError, "sealed score report"):
                reconcile_study(
                    m,
                    settings,
                    raw,
                    checksum,
                    damaged,
                    calibration,
                    "missing.sqlite",
                    program,
                )
            transcript["records"][0]["output"] = "{}"
            transcript["records"][0]["provider_request_id"] = calibration[0][1][
                "records"
            ][0]["provider_request_id"]
            score["models"][plan["model"]]["arms"][plan["condition"]][
                "transcript_sha256"
            ] = digest(transcript)
            with self.assertRaisesRegex(ValueError, "request ID is reused"):
                reconcile_study(
                    m,
                    settings,
                    *seal(score),
                    damaged,
                    calibration,
                    "missing.sqlite",
                    program,
                )

    def test_cross_phase_totals_preserve_exact_stored_amounts(self):
        groups = {
            (phase, "fixture-model", "grounded"): {
                "records": [{"status": "response", "provider_request_id": key}]
            }
            for phase, key in (("pilot/calibration", "one"), ("study", "fraction"))
        }
        program = PROGRAMS["openai"]
        receipts = {
            key: (
                "openai",
                program,
                amount,
                json.dumps(
                    receipt(
                        key,
                        line_items=[
                            {"tokens": 1, "kind": "input", "usd_per_million": rate}
                        ],
                    )
                ),
            )
            for key, amount, rate in (
                ("one", "1", "1e6"),
                ("fraction", "1e-28", "1e-22"),
            )
        }
        with localcontext() as context:
            context.prec = 4
            result = collect_costs(groups, receipts, "openai", program)
        self.assertEqual(
            Decimal(result["planned_slots_gross_usd_estimate"]),
            Decimal("1.0000000000000000000000000001"),
        )
        self.assertTrue(result["all_planned_slots_matched"])

    def test_rejects_malformed_score_report_structures(self):
        m, settings, score, captures, calibration = declared_study_fixture("openai")
        program = PROGRAMS["openai"]
        model = m["design"]["models"][0]
        bad_reports = [
            (b"[]\n", "registered provider study"),
            (b"{}\n", "registered provider study"),
            (
                json.dumps({**score, "models": m["design"]["models"]}).encode(),
                "registered provider study",
            ),
            (
                json.dumps(
                    {**score, "models": {model: {"arms": m["design"]["conditions"]}}}
                ).encode(),
                "registered provider study",
            ),
        ]
        arm_bad = deepcopy(score)
        arm_bad["models"][model]["arms"]["standard"] = []
        bad_reports.append((json.dumps(arm_bad).encode(), "sealed score report"))
        metrics_bad = deepcopy(score)
        metrics_bad["models"][model]["arms"]["standard"]["metrics"] = []
        bad_reports.append((json.dumps(metrics_bad).encode(), "sealed score report"))
        with patch(
            "experiments.frozen_usage.fetch_receipts",
            side_effect=AssertionError("ledger opened"),
        ):
            for content, pattern in bad_reports:
                with (
                    self.subTest(content=content),
                    self.assertRaisesRegex(ValueError, pattern),
                ):
                    reconcile_study(
                        m,
                        settings,
                        content,
                        sha256(content).hexdigest(),
                        captures,
                        calibration,
                        "missing.sqlite",
                        program,
                    )
