import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path

from aegvanta_bench.ledger import record_usage
from experiments.ledger_integrity import audit_ledgers


def receipt(request_id, *, provider="openai", program="openai_codex_fund"):
    return {
        "provider": provider,
        "experiment": provider,
        "program": program,
        "request_id": request_id,
        "model": "synthetic-model",
        "pricing_reference": "test fixture tariff",
        "line_items": [
            {"kind": "input", "tokens": 1, "usd_per_million": "0.01"},
            {"kind": "cached", "tokens": 7, "usd_per_million": 0.025},
            {"kind": "output", "tokens": 0, "usd_per_million": "1.27"},
        ],
    }


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class LedgerIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.first = self.folder / "first.sqlite"
        self.second = self.folder / "second.sqlite"

    def cli(self, out, *databases):
        arguments = [
            sys.executable,
            "-m",
            "experiments.ledger_integrity",
            "--out",
            str(out),
        ]
        for database in databases:
            arguments.extend(("--database", str(database)))
        return subprocess.run(arguments, capture_output=True, text=True, check=False)

    def meter(self, payload):
        source = self.folder / "receipt.json"
        source.write_text(payload, encoding="utf-8")
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "aegvanta_bench",
                "meter",
                "--receipt",
                str(source),
                "--database",
                str(self.first),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_legacy_receipts_and_separate_provider_namespaces(self):
        record_usage(self.first, receipt("identical-request-string"))
        record_usage(
            self.second,
            receipt(
                "identical-request-string",
                provider="anthropic",
                program="anthropic_external_researcher",
            ),
        )
        before = [sha256(self.first), sha256(self.second)]
        out = self.folder / "report.json"
        result = self.cli(out, self.first, self.second)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["row_outcomes"], {"matched": 2})
        self.assertEqual(report["repeated_provider_requests"], 0)
        self.assertEqual(report["api_calls_this_command"], 0)
        self.assertFalse(report["billing_verified"])
        self.assertEqual(before, [sha256(self.first), sha256(self.second)])
        self.assertEqual(self.cli(self.first, self.first).returncode, 2)
        self.assertEqual(before[0], sha256(self.first))

    def test_changed_estimate_and_two_kinds_of_duplicate_attribution(self):
        for database in (self.first, self.second):
            record_usage(database, receipt("same-program"))
        record_usage(self.first, receipt("different-program"))
        record_usage(
            self.second,
            receipt("different-program", program="openai_cybersecurity_grant"),
        )
        with closing(sqlite3.connect(self.second)) as db, db:
            db.execute(
                "UPDATE usage SET usd_estimate = '1.00' WHERE request_id = ?",
                ("different-program",),
            )
        before = [sha256(self.first), sha256(self.second)]
        out = self.folder / "report.json"
        self.assertEqual(self.cli(out, self.first, self.second).returncode, 1)
        serialized = out.read_text(encoding="utf-8")
        self.assertNotIn("different-program", serialized)
        self.assertNotIn("1.00", serialized)
        report = json.loads(serialized)
        self.assertEqual(report["row_outcomes"], {"amount_mismatch": 1, "matched": 3})
        self.assertEqual(report["repeated_provider_requests"], 2)
        self.assertEqual(report["cross_program_requests"], 1)
        self.assertFalse(report["passed"])
        self.assertEqual(before, [sha256(self.first), sha256(self.second)])

    def test_malformed_rows_and_repeated_path_fail(self):
        for request_id in ("attribution", "json", "buckets", "estimate"):
            record_usage(self.first, receipt(request_id))
        invalid_buckets = receipt("buckets")
        invalid_buckets["line_items"].append(invalid_buckets["line_items"][0])
        with closing(sqlite3.connect(self.first)) as db, db:
            db.execute(
                "UPDATE usage SET experiment = 'other' WHERE request_id = 'attribution'"
            )
            db.execute(
                "UPDATE usage SET receipt = ? WHERE request_id = 'json'",
                ('{"provider":"openai","provider":"openai"}',),
            )
            db.execute(
                "UPDATE usage SET receipt = ? WHERE request_id = 'buckets'",
                (json.dumps(invalid_buckets),),
            )
            db.execute(
                "UPDATE usage SET usd_estimate = 'NaN' WHERE request_id = 'estimate'"
            )
        report = audit_ledgers([self.first])
        self.assertEqual(
            report["row_outcomes"],
            {"invalid_attribution": 1, "invalid_estimate": 1, "invalid_receipt": 2},
        )
        self.assertFalse(report["passed"])
        with self.assertRaisesRegex(ValueError, "more than once"):
            audit_ledgers([self.first, self.first])

    def test_native_json_rates_keep_all_original_digits(self):
        for request_id in ("exact", "float-rounded"):
            entry = receipt(request_id)
            entry["line_items"] = [
                {"kind": "input", "tokens": 1_000_000, "usd_per_million": "0"}
            ]
            record_usage(self.first, entry)
        exact = "0.123456789012345678"
        with closing(sqlite3.connect(self.first)) as db, db:
            for request_id, amount in (
                ("exact", exact),
                ("float-rounded", "0.12345678901234568"),
            ):
                db.execute(
                    "UPDATE usage SET receipt = replace(receipt, ?, ?), usd_estimate = ?"
                    " WHERE request_id = ?",
                    (
                        '"usd_per_million":"0"',
                        f'"usd_per_million":{exact}',
                        amount,
                        request_id,
                    ),
                )
        report = audit_ledgers([self.first])
        self.assertEqual(report["row_outcomes"], {"amount_mismatch": 1, "matched": 1})
        self.assertFalse(report["passed"])

    def test_meter_preserves_json_numbers_and_replays_legacy_receipts(self):
        legacy = receipt("legacy")
        record_usage(self.first, legacy)
        before = sha256(self.first)
        result = self.meter(json.dumps(legacy))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sha256(self.first), before)
        precise = receipt("precise")
        precise["line_items"] = [
            {"kind": "input", "tokens": 1_000_000, "usd_per_million": 0}
        ]
        rate = "0.123456789012345678"
        payload = json.dumps(precise).replace(
            '"usd_per_million": 0', f'"usd_per_million": {rate}'
        )
        result = self.meter(payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(rate, result.stdout)
        before = sha256(self.first)
        result = self.meter(payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sha256(self.first), before)
        self.assertEqual(audit_ledgers([self.first])["row_outcomes"], {"matched": 2})

    def test_meter_sums_exactly_and_rejects_an_altered_stored_amount(self):
        entry = receipt("multiple-rates")
        entry["line_items"] = [
            {"kind": "input", "tokens": 1, "usd_per_million": "1e6"},
            {"kind": "output", "tokens": 1, "usd_per_million": "1e-22"},
        ]
        with localcontext() as context:
            context.prec = 4
            total = record_usage(self.first, entry)
        self.assertEqual(total, Decimal("1.0000000000000000000000000001"))
        self.assertTrue(audit_ledgers([self.first])["passed"])
        with closing(sqlite3.connect(self.first)) as db, db:
            db.execute("UPDATE usage SET usd_estimate='1.00'")
        before = sha256(self.first)
        result = self.meter(json.dumps(entry))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("different gross estimate", result.stderr)
        self.assertEqual(sha256(self.first), before)

    def test_meter_and_record_usage_reject_non_string_program(self):
        for invalid_program in (["openai_codex_fund"], {"id": "openai_codex_fund"}, 1):
            entry = receipt("invalid-program")
            entry["program"] = invalid_program
            with self.subTest(program=invalid_program):
                with self.assertRaisesRegex(ValueError, "funding program"):
                    record_usage(self.first, entry)
                self.assertFalse(self.first.exists())
                result = self.meter(json.dumps(entry))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("funding program", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(self.first.exists())

    def test_meter_rejects_duplicate_fields_and_amounts_that_cannot_be_exact(self):
        entry = receipt("beyond-precision")
        duplicate = json.dumps(entry).replace(
            '"request_id":', '"request_id":"also", "request_id":'
        )
        self.assertEqual(self.meter(duplicate).returncode, 2)
        self.assertFalse(self.first.exists())
        entry["line_items"][0]["usd_per_million"] = "1e-5000"
        self.assertEqual(self.meter(json.dumps(entry)).returncode, 2)
        self.assertFalse(self.first.exists())

    def test_meter_reports_sqlite_errors_with_exit_code_two(self):
        source = self.folder / "receipt.json"
        source.write_text(json.dumps(receipt("sqlite-error")), encoding="utf-8")
        corrupt = self.folder / "corrupt.sqlite"
        corrupt.write_text("not a sqlite database", encoding="utf-8")
        for label, database in (
            ("missing_parent", self.folder / "missing" / "usage.sqlite"),
            ("corrupt_db", corrupt),
        ):
            with self.subTest(case=label):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "aegvanta_bench",
                        "meter",
                        "--receipt",
                        str(source),
                        "--database",
                        str(database),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("aegvanta-bench:", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

