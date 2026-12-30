import json
import unittest

from aegvanta_bench.dataset import LABELS, digest, pilot_cases
from aegvanta_bench.providers import Baseline
from experiments.offline_transcripts import fixture_transcript, make_plan
from experiments.paired_comparison import compare


class PairedComparisonTests(unittest.TestCase):
    def setUp(self):
        self.cases = {case.case_id: case for case in pilot_cases("development")}
        self.standard = make_plan(
            "synthetic_fixture", "a", "openai", "fixture", "standard", 2
        )
        self.grounded = make_plan(
            "synthetic_fixture", "b", "openai", "fixture", "grounded", 2
        )
        self.a = self.baseline(self.standard)
        self.b = self.baseline(self.grounded)

    def baseline(self, plan):
        transcript = fixture_transcript(plan)
        for row in transcript["records"]:
            observation = self.cases[row["case_id"]].observation
            row["output"] = Baseline().predict(observation, plan["condition"])
        return transcript

    def test_family_bootstrap_keeps_repeats_matched_and_failure_in_denominator(self):
        case = next(case for case in self.cases.values() if case.variant == "complete")
        a_row = next(
            row
            for row in self.a["records"]
            if row["trial"] == 1 and row["case_id"] == case.case_id
        )
        b_row = next(
            row
            for row in self.b["records"]
            if row["trial"] == 2 and row["case_id"] == case.case_id
        )
        edited = json.loads(a_row["output"])
        edited["decision"] = next(label for label in LABELS if label != case.label)
        edited["claims"].append(
            {
                "predicate": "confirmed_compromise",
                "evidence_ids": [case.required_ids[0]],
            }
        )
        a_row["output"] = json.dumps(edited)
        b_row.update(status="failed", output=None)
        self.b["records"].reverse()

        result = compare(self.standard, self.a, self.grounded, self.b)
        self.assertEqual(result["family_count"], 24)
        self.assertEqual(
            result["complete_case_pairs"],
            {
                "both_correct": 46,
                "standard_only_correct": 1,
                "grounded_only_correct": 1,
                "neither_correct": 0,
            },
        )
        self.assertEqual(result["deltas"]["complete_case_accuracy"], 0)
        self.assertEqual(
            result["intervals"]["endpoints"]["complete_case_accuracy"]["interval_95"],
            [0, 0],
        )
        self.assertGreater(result["deltas"]["invalid_output_rate"], 0)
        self.assertEqual(result["arms"]["grounded"]["failed_attempts"], 1)
        self.assertLess(result["deltas"]["unsupported_assertion_rate"], 0)
        self.assertEqual(result["deltas"]["invalid_or_unsupported_output_rate"], 0)
        self.assertEqual(result, compare(self.standard, self.a, self.grounded, self.b))

    def test_zero_claim_arm_does_not_get_a_favorable_assertion_delta(self):
        for row in self.b["records"]:
            row.update(status="failed", output=None)
        result = compare(self.standard, self.a, self.grounded, self.b)
        grounded = result["arms"]["grounded"]["endpoints"]
        self.assertEqual(
            grounded["invalid_or_unsupported_output_rate"]["denominator"], 144
        )
        self.assertEqual(grounded["invalid_output_rate"]["rate"], 1)
        self.assertIsNone(result["deltas"]["unsupported_assertion_rate"])
        self.assertEqual(
            result["intervals"]["endpoints"]["unsupported_assertion_rate"],
            {
                "interval_95": None,
                "defined_draws": 0,
            },
        )

    def test_mismatched_arms_and_provider_request_replay_fail(self):
        with self.assertRaisesRegex(ValueError, "in that order"):
            compare(self.grounded, self.b, self.standard, self.a)
        with self.assertRaisesRegex(ValueError, "model"):
            compare(self.standard, self.a, dict(self.grounded, model="other"), self.b)
        with self.assertRaisesRegex(ValueError, "every planned"):
            compare(
                self.standard,
                self.a,
                self.grounded,
                dict(self.b, records=self.b["records"][:-1]),
            )
        for plan, transcript in ((self.standard, self.a), (self.grounded, self.b)):
            plan["source_kind"] = "provider_export"
            transcript["plan_sha256"] = digest(plan)
            for index, row in enumerate(transcript["records"]):
                row["provider_request_id"] = f"synthetic-id-{index}"
        with self.assertRaisesRegex(ValueError, "reuse a provider request ID"):
            compare(self.standard, self.a, self.grounded, self.b)

    def test_non_object_or_incomplete_plan_rejected_cleanly(self):
        import subprocess
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory

        for bad_plan, message in (
            ([], "Comparison plans must be JSON objects"),
            ({}, "standard and grounded"),
            ({"condition": "standard"}, "separate capture IDs"),
            ({"condition": "standard", "capture_id": "x"}, "disagree on partition"),
        ):
            with self.subTest(bad_plan=bad_plan), self.assertRaisesRegex(
                ValueError, message
            ):
                compare(bad_plan, self.a, self.grounded, self.b)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad.json"
            bad.write_text("[]", encoding="utf-8")
            good = root / "good.json"
            good.write_text(json.dumps(self.grounded), encoding="utf-8")
            ta = root / "ta.json"
            ta.write_text(json.dumps(self.a), encoding="utf-8")
            tb = root / "tb.json"
            tb.write_text(json.dumps(self.b), encoding="utf-8")
            out = root / "out.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.paired_comparison",
                    "--standard-plan",
                    str(bad),
                    "--standard-transcript",
                    str(ta),
                    "--grounded-plan",
                    str(good),
                    "--grounded-transcript",
                    str(tb),
                    "--out",
                    str(out),
                ],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Comparison plans must be JSON objects", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertFalse(out.exists())

