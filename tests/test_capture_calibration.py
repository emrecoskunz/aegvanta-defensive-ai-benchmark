import unittest
from copy import deepcopy
from unittest.mock import patch

from aegvanta_bench.dataset import digest, pilot_cases
from aegvanta_bench.providers import Baseline
from experiments.capture_calibration import fit_capture, transfer_capture
from experiments.offline_transcripts import (
    fixture_transcript,
    make_plan,
    score_transcript,
)


def make_capture(
    partition, *, kind="synthetic_fixture", model="fixture-model", repeats=2
):
    settings = (partition, "anthropic", model, "grounded", repeats)
    plan = make_plan(kind, *settings, partition=partition)
    fixture_plan = make_plan("synthetic_fixture", *settings, partition=partition)
    transcript = fixture_transcript(fixture_plan, partition=partition)
    transcript["plan_sha256"] = digest(plan)
    for index, row in enumerate(transcript["records"]):
        if kind == "provider_export":
            row["provider_request_id"] = f"fixture-{partition}-{index}"
    return plan, transcript


class CaptureCalibrationTests(unittest.TestCase):
    def test_saved_cutoff_applies_to_disjoint_pilot_families(self):
        calibration, captures = make_capture("calibration")
        development, dev_captures = make_capture("development", repeats=1)
        for partition, transcript in (
            ("calibration", captures),
            ("development", dev_captures),
        ):
            cases = {case.case_id: case for case in pilot_cases(partition)}
            for row in transcript["records"]:
                row["output"] = Baseline().predict(
                    cases[row["case_id"]].observation, "grounded"
                )
        captures["records"][1].update(status="failed", output=None)
        captures["records"][-1]["output"] = "unparseable answer"
        with patch("socket.socket", side_effect=AssertionError("Network accessed")):
            fit = fit_capture(calibration, captures)
            result = transfer_capture(
                fit, calibration, captures, development, dev_captures
            )
        self.assertEqual(fit["in_sample"]["fit_support"]["cases"], 36)
        self.assertEqual(fit["in_sample"]["fit_support"]["families"], 6)
        self.assertEqual(fit["in_sample"]["threshold"], 0.95)
        self.assertEqual(fit["failed_attempts"], 1)
        self.assertEqual(fit["invalid_outputs"], 2)
        self.assertEqual(
            fit["leave_one_family_out"]["folds_without_escalation_in_fit"], 1
        )
        self.assertEqual(result["threshold"], 0.95)
        self.assertEqual(result["evaluation"]["cases"], 72)
        self.assertEqual(result["evaluation"]["accepted"], 48)
        self.assertEqual(result["fit_sha256"], digest(fit))
        self.assertEqual(result["source_kind"], "synthetic_fixture")
        self.assertFalse(result["provider_origin_verified"])

    def test_scope_rejects_wrong_partition_before_threshold_fitting(self):
        with patch("experiments.offline_transcripts.pilot_cases") as render:
            with self.assertRaisesRegex(ValueError, "public pilot"):
                make_plan(
                    "synthetic_fixture",
                    "x",
                    "openai",
                    "model",
                    "grounded",
                    1,
                    partition="held_out",
                )
            render.assert_not_called()
        calibration, captures = make_capture("calibration")
        development, dev_captures = make_capture("development")
        with self.assertRaises(ValueError):
            fit_capture(development, dev_captures)
        with self.assertRaises(ValueError):
            score_transcript(calibration, captures)
        calibration["partition"] = "pilot/held_out"
        captures["plan_sha256"] = digest(calibration)
        with self.assertRaisesRegex(ValueError, "calibration partition"):
            fit_capture(calibration, captures)

    def test_receipt_model_and_request_replay_are_checked(self):
        calibration, captures = make_capture("calibration", kind="provider_export")
        development, dev_captures = make_capture("development", kind="provider_export")
        fit = fit_capture(calibration, captures)
        self.assertEqual(fit["declared_provider_request_ids"], 36)
        self.assertFalse(fit["provider_origin_verified"])
        falsified = deepcopy(fit)
        falsified["in_sample"]["threshold"] = 0
        with self.assertRaisesRegex(ValueError, "Fit receipt"):
            transfer_capture(
                falsified, calibration, captures, development, dev_captures
            )
        different, other_captures = make_capture(
            "development", kind="provider_export", model="other-model"
        )
        with self.assertRaisesRegex(ValueError, "disagree on model"):
            transfer_capture(fit, calibration, captures, different, other_captures)
        self.assertIsNone(fit["in_sample"]["threshold"])
        transfer = transfer_capture(
            fit, calibration, captures, development, dev_captures
        )
        self.assertEqual(transfer["evaluation"]["accepted"], 0)
        self.assertIsNone(transfer["evaluation"]["selective_risk"])
        dev_captures["records"][0]["provider_request_id"] = captures["records"][0][
            "provider_request_id"
        ]
        with self.assertRaisesRegex(ValueError, "reuse a provider request ID"):
            transfer_capture(fit, calibration, captures, development, dev_captures)
