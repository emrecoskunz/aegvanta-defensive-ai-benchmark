import unittest
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS
from aegvanta_bench.run import report as runner_report
from experiments.calibration_sensitivity import diagnose, report


class CalibrationSensitivityTests(unittest.TestCase):
    def test_refitting_without_restricting_family_exposes_false_closure(self):
        benign, escalate, _ = LABELS
        rows = [
            {
                "family": "a",
                "truth": benign,
                "prediction": benign,
                "confidence": 0.9,
                "valid": True,
            },
            {
                "family": "b",
                "truth": benign,
                "prediction": benign,
                "confidence": 0.6,
                "valid": True,
            },
            {
                "family": "c",
                "truth": escalate,
                "prediction": benign,
                "confidence": 0.7,
                "valid": True,
            },
            {
                "family": "c",
                "truth": escalate,
                "prediction": None,
                "confidence": None,
                "valid": False,
            },
        ]
        result = diagnose(rows)
        self.assertEqual(result["in_sample"]["threshold"], 0.9)
        self.assertEqual(result["in_sample"]["evaluation"]["selective_risk"], 0)
        self.assertEqual(result["in_sample"]["evaluation"]["deferred_escalations"], 2)
        loo = result["leave_one_family_out"]
        self.assertEqual(loo["folds_without_escalation_in_fit"], 1)
        self.assertEqual(loo["folds_deferring_all"], 1)
        omitted = next(fold for fold in loo["folds"] if fold["omitted_family"] == "c")
        self.assertEqual(omitted["fit_support"]["cases"], 2)
        self.assertEqual(omitted["validation_support"]["cases"], 2)
        self.assertEqual(omitted["threshold"], 0.6)
        self.assertEqual(loo["pooled_evaluation"]["false_benign_closures"], 1)
        self.assertEqual(loo["pooled_evaluation"]["deferred_escalations"], 1)
        self.assertEqual(loo["pooled_evaluation"]["false_benign_closure_rate"], 0.5)
        self.assertEqual(loo["pooled_evaluation"]["selective_risk"], 1.0)

    def test_pilot_report_preserves_runner_policy_and_marks_scope(self):
        with patch("socket.socket", side_effect=AssertionError("network access")):
            for provider in ("baseline", "mock"):
                with self.subTest(provider=provider):
                    result = report(provider, "grounded")
                    built_in = runner_report(
                        "pilot", "calibration", provider, "grounded"
                    )
                    self.assertEqual(
                        result["dataset_sha256"], built_in["dataset_sha256"]
                    )
                    self.assertFalse(result["real_model_evaluated"])
                    in_sample = result["in_sample"]
                    self.assertTrue(in_sample["fit_and_score_on_same_rows"])
                    self.assertEqual(
                        in_sample["fit_support"]["escalation_required_families"], 1
                    )
                    reference = built_in["selective_policy"]["evaluation"]
                    self.assertEqual(in_sample["threshold"], reference["threshold"])
                    for key in ("accepted", "selective_risk", "coverage", "errors"):
                        self.assertEqual(in_sample["evaluation"][key], reference[key])
                    self.assertEqual(
                        result["leave_one_family_out"][
                            "folds_without_escalation_in_fit"
                        ],
                        1,
                    )
                    self.assertFalse(
                        result["leave_one_family_out"]["independent_final_test"]
                    )
