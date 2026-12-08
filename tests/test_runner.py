import json
import socket
import unittest
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import LABELS, pilot_cases
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.ledger import record_usage
from aegvanta_bench.metrics import fit_threshold, operating_point, summarize
from aegvanta_bench.providers import (
    AnthropicAdapter,
    Baseline,
    OfflineOnly,
    OpenAIAdapter,
)
from aegvanta_bench.run import report


class RunnerTests(unittest.TestCase):
    def test_offline_entry_point_and_adapters(self):
        with patch.object(
            socket, "socket", side_effect=AssertionError("Network access")
        ):
            for provider in ("mock", "baseline"):
                result = report("pilot", "development", provider, "grounded")
                self.assertEqual(result["metrics"]["cases"], 72)
                self.assertFalse(result["real_model_evaluated"])
                self.assertEqual(result["usage"]["api_calls"], 0)
                self.assertEqual(result["selective_policy"]["calibration_families"], 6)
            case = pilot_cases("development")[0]
            for adapter in (OpenAIAdapter(), AnthropicAdapter()):
                req = adapter.request("example-model", case.observation, "grounded")
                self.assertNotIn(case.family, json.dumps(req))
                self.assertNotIn(case.case_id, json.dumps(req))
                self.assertNotIn("required_ids", json.dumps(req))
                self.assertNotEqual(
                    req, adapter.request("example-model", case.observation, "standard")
                )
                with self.assertRaises(OfflineOnly):
                    adapter.predict(case.observation, "standard")

    def test_metrics_against_hand_calculation(self):
        case = pilot_cases("development")[0]
        row = adjudicate(case, Baseline().predict(case.observation, "grounded"))
        rows = [
            dict(
                row,
                truth=LABELS[0],
                prediction=LABELS[0],
                confidence=1.0,
                claims=1,
                unsupported=0,
            ),
            dict(
                row,
                truth=LABELS[2],
                prediction=LABELS[0],
                confidence=0.5,
                claims=2,
                unsupported=1,
            ),
            dict(
                row,
                truth=LABELS[2],
                prediction=LABELS[2],
                confidence=0.5,
                claims=1,
                unsupported=0,
            ),
            dict(
                row,
                truth=LABELS[1],
                prediction=None,
                confidence=None,
                valid=False,
                decision_supported=False,
            ),
        ]
        m = summarize(rows)
        for key, value in {
            "accuracy": 0.5,
            "abstention_rate": 0.25,
            "appropriate_abstention_recall": 0.5,
            "abstention_precision": 1,
            "decision_coverage": 0.5,
            "selective_risk": 0.5,
            "invalid_outputs": 1,
            "unsupported_assertion_rate": 0.25,
            "top_label_ece": 0,
            "top_label_brier": 1 / 6,
        }.items():
            self.assertAlmostEqual(m[key], value)
        self.assertEqual(m["per_class"][LABELS[0]]["precision"], 0.5)
        self.assertIsNone(m["per_class"][LABELS[1]]["precision"])
        self.assertEqual(fit_threshold(rows), 1.0)
        self.assertEqual(operating_point(rows, 1.0)["coverage"], 0.25)
        self.assertIsNone(fit_threshold([rows[1]]))
        self.assertIsNone(summarize([rows[-1]])["unsupported_assertion_rate"])

    def test_pilot_report_aggregates_repeated_confidence_with_stable_sums(self):
        result = report("pilot", "development", "baseline", "grounded", repeats=2)
        expected_error = 1.0 - 0.95

        def repeated_mean(value, count):
            return float(Fraction.from_float(value) * count) / count

        for metrics in (
            result["metrics"],
            result["additional_trials"][0]["metrics"],
            *result["per_variant"].values(),
        ):
            confidence = metrics["calibration_bins"][9]
            count = metrics["cases"]
            self.assertEqual(confidence["count"], count)
            expected_mean = repeated_mean(0.95, count)
            self.assertEqual(confidence["mean_confidence"], expected_mean)
            self.assertEqual(
                metrics["top_label_ece"], repeated_mean(1.0 - expected_mean, count)
            )
            self.assertEqual(
                metrics["top_label_brier"],
                repeated_mean(expected_error * expected_error, count),
            )

    def test_usage_idempotency_and_attribution_across_programs(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "usage.db"
            receipt = {
                "provider": "openai",
                "experiment": "openai",
                "program": "openai_cybersecurity_grant",
                "request_id": "test-only",
                "model": "test-only",
                "pricing_reference": "synthetic unit test",
                "line_items": [
                    {"kind": "input", "tokens": 100, "usd_per_million": "2"},
                    {"kind": "output", "tokens": 50, "usd_per_million": "6"},
                ],
            }
            self.assertEqual(str(record_usage(db, receipt)), "0.0005")
            self.assertEqual(str(record_usage(db, receipt)), "0.0005")
            for update in (
                {"program": "anthropic_external_researcher"},
                {"program": "openai_codex_fund"},
                {"experiment": "anthropic"},
                {"line_items": receipt["line_items"] * 2},
            ):
                with self.assertRaises(ValueError):
                    record_usage(db, dict(receipt, **update))
            import sqlite3

            dbh = sqlite3.connect(db)
            try:
                self.assertEqual(
                    dbh.execute("SELECT count(*) FROM usage").fetchone()[0], 1
                )
            finally:
                dbh.close()

    def test_result_files_are_idempotent_and_immutable(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "result.json"
            write_json(file, {"n": 3})
            write_json(file, {"n": 3})
            with self.assertRaises(ValueError):
                write_json(file, {"n": 4})
            self.assertEqual(json.loads(file.read_bytes()), {"n": 3})
