import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from aegvanta_bench.dataset import digest
from aegvanta_bench.ledger import record_usage
from experiments.offline_transcripts import fixture_transcript, make_plan
from experiments.usage_reconciliation import reconcile

PROGRAMS = {
    "openai": "openai_codex_fund",
    "anthropic": "anthropic_external_researcher",
}


def declared_fixture(provider, repeats=1):
    plan = make_plan(
        "provider_export",
        "reconciliation-test",
        provider,
        "fixture-model",
        "grounded",
        repeats,
    )
    records = [
        {
            "trial": trial,
            "case_id": case_id,
            "request_sha256": request,
            "status": "response",
            "output": "{}",
            "provider_request_id": f"local-request-fixture-{trial}-{index}",
        }
        for trial in range(1, repeats + 1)
        for index, (case_id, request) in enumerate(plan["requests"].items())
    ]
    return plan, {"version": 1, "plan_sha256": digest(plan), "records": records}


def receipt(request_id, provider="openai", **overrides):
    return {
        "provider": provider,
        "experiment": provider,
        "program": PROGRAMS[provider],
        "model": "fixture-model",
        "request_id": request_id,
        "pricing_reference": "fictitious pricing",
        "line_items": [{"tokens": 1, "kind": "input", "usd_per_million": "0.01"}],
        **overrides,
    }


class UsageReconciliationTests(unittest.TestCase):
    def test_incomplete_capture_excludes_wrong_program_model_and_provider(self):
        plan, transcript = declared_fixture("openai")
        rows = transcript["records"]
        rows[3].update(status="failed", output=None)
        rows[4].update(status="failed", output=None, provider_request_id=None)
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "usage.sqlite"
            for index, changes in (
                (0, {}),
                (1, {"program": "openai_cybersecurity_grant"}),
                (2, {"model": "different-model"}),
                (3, {}),
                (5, {}),
                (6, {"provider": "anthropic"}),
                (7, {}),
            ):
                record_usage(db, receipt(rows[index]["provider_request_id"], **changes))
            with closing(sqlite3.connect(db)) as edit, edit:
                edit.execute(
                    "UPDATE usage SET usd_estimate='NaN' WHERE request_id=?",
                    (rows[5]["provider_request_id"],),
                )
                edit.execute(
                    "UPDATE usage SET receipt='{}' WHERE request_id=?",
                    (rows[7]["provider_request_id"],),
                )
            before = db.read_bytes()
            report = reconcile(plan, transcript, db, PROGRAMS["openai"])
            self.assertEqual(db.read_bytes(), before)
            self.assertEqual(report["planned_attempts"], 72)
            self.assertEqual(report["declared_provider_request_ids"], 71)
            self.assertEqual(report["failed_attempts"], 2)
            self.assertEqual(
                report["outcomes"],
                {
                    "matched": 2,
                    "program_mismatch": 1,
                    "model_mismatch": 1,
                    "no_request_id": 1,
                    "missing_receipt": 65,
                    "invalid_estimate": 1,
                    "receipt_metadata_mismatch": 1,
                },
            )
            self.assertEqual(
                Decimal(report["matched_gross_usd_estimate"]), Decimal("0.00000002")
            )
            self.assertIsNone(report["capture_gross_usd_estimate"])
            self.assertFalse(report["all_planned_attempts_matched"])
            self.assertFalse(report["billing_verified"])
            self.assertNotIn("local-request-fixture-", json.dumps(report))

    def test_full_anthropic_capture_across_query_batches(self):
        plan, transcript = declared_fixture("anthropic", repeats=8)
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "usage.sqlite"
            for row in transcript["records"]:
                record_usage(db, receipt(row["provider_request_id"], "anthropic"))
            report = reconcile(plan, transcript, db, PROGRAMS["anthropic"])
            self.assertEqual(report["outcomes"], {"matched": 576})
            self.assertTrue(report["all_planned_attempts_matched"])
            self.assertEqual(
                Decimal(report["capture_gross_usd_estimate"]), Decimal("0.00000576")
            )
            self.assertEqual(report["funding_receipts_posted"], 0)
            self.assertFalse(report["provider_origin_verified"])

    def test_amount_mismatch_is_excluded_and_verified_total_is_exact(self):
        plan, transcript = declared_fixture("openai")
        rows = transcript["records"]
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "usage.sqlite"
            for index, rate in enumerate(("1e6", "1e-22", "0.01")):
                record_usage(
                    db,
                    receipt(
                        rows[index]["provider_request_id"],
                        line_items=[
                            {"tokens": 1, "kind": "input", "usd_per_million": rate}
                        ],
                    ),
                )
            with closing(sqlite3.connect(db)) as edit, edit:
                edit.execute(
                    "UPDATE usage SET usd_estimate='1.00' WHERE request_id=?",
                    (rows[2]["provider_request_id"],),
                )
            before = db.read_bytes()
            with localcontext() as context:
                context.prec = 4
                report = reconcile(plan, transcript, db, PROGRAMS["openai"])
            self.assertEqual(db.read_bytes(), before)
        self.assertEqual(
            report["outcomes"],
            {"matched": 2, "amount_mismatch": 1, "missing_receipt": 69},
        )
        self.assertEqual(
            Decimal(report["matched_gross_usd_estimate"]),
            Decimal("1.0000000000000000000000000001"),
        )
        self.assertIsNone(report["capture_gross_usd_estimate"])

    def test_rejects_synthetic_and_wrong_program_without_creating_database(self):
        plan = make_plan(
            "synthetic_fixture", "mock-only", "openai", "fixture", "grounded", 1
        )
        transcript = fixture_transcript(plan)
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "missing.sqlite"
            with self.assertRaisesRegex(ValueError, "declared provider exports"):
                reconcile(plan, transcript, db, PROGRAMS["openai"])
            plan, transcript = declared_fixture("openai")
            with self.assertRaisesRegex(ValueError, "match the capture provider"):
                reconcile(plan, transcript, db, PROGRAMS["anthropic"])
            with self.assertRaises(sqlite3.OperationalError):
                reconcile(plan, transcript, db, PROGRAMS["openai"])
            self.assertFalse(db.exists())

    def test_rejects_corrupt_or_uninitialized_database_without_request_ids(self):
        plan, transcript = declared_fixture("openai")
        for row in transcript["records"]:
            row.update(status="failed", output=None, provider_request_id=None)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            corrupt = root / "corrupt.sqlite"
            corrupt.write_bytes(b"not a sqlite database")
            with self.assertRaises(sqlite3.DatabaseError):
                reconcile(plan, transcript, corrupt, PROGRAMS["openai"])

            empty_db = root / "empty.sqlite"
            with closing(sqlite3.connect(empty_db)):
                pass
            with self.assertRaises(sqlite3.OperationalError):
                reconcile(plan, transcript, empty_db, PROGRAMS["openai"])

            valid_empty = root / "valid-empty.sqlite"
            with closing(sqlite3.connect(valid_empty)) as conn, conn:
                conn.execute(
                    "CREATE TABLE usage ("
                    "provider TEXT, request_id TEXT, experiment TEXT, program TEXT, "
                    "usd_estimate TEXT NOT NULL, receipt TEXT NOT NULL, "
                    "PRIMARY KEY(provider,request_id))"
                )
            report = reconcile(plan, transcript, valid_empty, PROGRAMS["openai"])
            self.assertEqual(report["outcomes"], {"no_request_id": 72})

    def test_cli_reports_sqlite_and_nesting_errors_with_exit_code_two(self):
        plan, transcript = declared_fixture("openai")
        for row in transcript["records"]:
            row.update(status="failed", output=None, provider_request_id=None)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_path = root / "plan.json"
            transcript_path = root / "transcript.json"
            corrupt = root / "corrupt.sqlite"
            out_path = root / "out.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            transcript_path.write_text(json.dumps(transcript), encoding="utf-8")
            corrupt.write_bytes(b"not a sqlite database")
            res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.usage_reconciliation",
                    "--plan",
                    str(plan_path),
                    "--transcript",
                    str(transcript_path),
                    "--database",
                    str(corrupt),
                    "--program",
                    PROGRAMS["openai"],
                    "--out",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 2)
            self.assertNotIn("Traceback", res.stderr)
            self.assertFalse(out_path.exists())

            nested_path = root / "nested.json"
            nested_path.write_text("[" * 10000 + "0" + "]" * 10000, encoding="utf-8")
            nested_res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.usage_reconciliation",
                    "--plan",
                    str(nested_path),
                    "--transcript",
                    str(transcript_path),
                    "--database",
                    str(corrupt),
                    "--program",
                    PROGRAMS["openai"],
                    "--out",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(nested_res.returncode, 2)
            self.assertNotIn("Traceback", nested_res.stderr)
            self.assertFalse(out_path.exists())

