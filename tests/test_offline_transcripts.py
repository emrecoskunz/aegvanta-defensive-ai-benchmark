import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import digest
from experiments.offline_transcripts import (
    fixture_transcript,
    make_plan,
    read_json,
    score_transcript,
)


class TranscriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = make_plan(
            "synthetic_fixture", "unit-run", "openai", "fixture-model", "grounded", 2
        )
        cls.transcript = fixture_transcript(cls.plan)

    def test_scoring_preserves_repeats_without_network(self):
        transcript = deepcopy(self.transcript)
        transcript["records"].reverse()
        transcript["records"][0].update(status="failed", output=None)
        transcript["records"][1]["output"] = "malformed response"
        with (
            patch("socket.socket", side_effect=AssertionError("socket created")),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS called")),
        ):
            report = score_transcript(self.plan, transcript)
        self.assertEqual(report["source_kind"], "synthetic_fixture")
        self.assertEqual(report["metrics"]["cases"], 144)
        self.assertEqual(report["metrics"]["invalid_outputs"], 2)
        self.assertEqual(report["failed_attempts"], 1)
        self.assertEqual([t["metrics"]["cases"] for t in report["trials"]], [72, 72])
        self.assertEqual(report["cluster_intervals"]["trial_count"], 2)
        self.assertEqual(report["api_calls_this_command"], 0)
        self.assertEqual(report["funding_receipts_posted"], 0)
        self.assertFalse(report["provider_origin_verified"])
        self.assertNotIn("malformed response", json.dumps(report))

    def test_rejects_bad_alignment_and_duplicate_slots(self):
        for field, value in (
            ("request_sha256", "wrong"),
            ("case_id", "unplanned-case"),
            ("trial", True),
            ("trial", 3),
            ("provider_request_id", "synthetic-id"),
        ):
            transcript = deepcopy(self.transcript)
            transcript["records"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                score_transcript(self.plan, transcript)
        for operation in (
            lambda rows: rows.pop(),
            lambda rows: rows.append(deepcopy(rows[0])),
            lambda rows: rows.__setitem__(1, deepcopy(rows[0])),
        ):
            transcript = deepcopy(self.transcript)
            operation(transcript["records"])
            with self.assertRaises(ValueError):
                score_transcript(self.plan, transcript)

    def test_rejects_plan_drift_even_if_transcript_is_rebound(self):
        plan = deepcopy(self.plan)
        plan["condition"] = "standard"
        transcript = deepcopy(self.transcript)
        transcript["plan_sha256"] = digest(plan)
        with self.assertRaisesRegex(ValueError, "Plan does not match"):
            score_transcript(plan, transcript)
        plan = make_plan(
            "synthetic_fixture",
            "other-capture",
            "openai",
            "fixture-model",
            "grounded",
            2,
        )
        with self.assertRaisesRegex(ValueError, "different capture plan"):
            score_transcript(plan, self.transcript)

    def test_provider_exports_have_declared_but_unverified_receipts(self):
        source = make_plan(
            "synthetic_fixture",
            "unit-anthropic",
            "anthropic",
            "fixture-model",
            "standard",
            1,
        )
        bundle = fixture_transcript(source)
        plan = make_plan(
            "provider_export",
            "unit-anthropic",
            "anthropic",
            "fixture-model",
            "standard",
            1,
        )
        with self.assertRaises(ValueError):
            fixture_transcript(plan)
        bundle["plan_sha256"] = digest(plan)
        with self.assertRaisesRegex(ValueError, "request ID"):
            score_transcript(plan, bundle)
        for index, record in enumerate(bundle["records"]):
            record["provider_request_id"] = f"unit-request-{index}"
        result = score_transcript(plan, bundle)
        self.assertEqual(result["declared_provider_request_ids"], 72)
        self.assertFalse(result["provider_origin_verified"])
        self.assertEqual(result["funding_receipts_posted"], 0)
        bundle["records"][1]["provider_request_id"] = bundle["records"][0][
            "provider_request_id"
        ]
        with self.assertRaisesRegex(ValueError, "Duplicate provider request ID"):
            score_transcript(plan, bundle)

    def test_strict_outer_json(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for data in ('{"records": [], "records": []}', '{"number": NaN}'):
                path.write_text(data, encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_json(path)
