import unittest
from collections import Counter
from itertools import product

from aegvanta_bench.dataset import LABELS
from aegvanta_bench.metrics import fit_threshold
from experiments.calibration_family_refits import capture_report, refit_distribution
from experiments.offline_transcripts import fixture_transcript, make_plan
from test_study_manifest import calibration_sources, settings_for


class CalibrationFamilyRefitTests(unittest.TestCase):
    def test_exact_family_weights_match_ordered_sampling_and_retain_rare_errors(self):
        def row(family, truth, prediction, confidence):
            return {
                "family": family,
                "truth": truth,
                "prediction": prediction,
                "confidence": confidence,
                "valid": True,
            }

        benign, escalation, insufficient = LABELS
        blocks = {
            family: [
                row(family, label, benign, probability),
                row(family, insufficient, insufficient, probability),
            ]
            for family, label, probability in (
                ("A", benign, 0.6),
                ("B", benign, 0.6),
                ("C", escalation, 0.95),
            )
        }
        result = refit_distribution(sum(blocks.values(), []))
        self.assertIsNone(result["full_fit_cutoff"])
        resampling = result["family_resampling"]
        self.assertEqual(resampling["ordered_resamples"], 27)
        self.assertEqual(resampling["distinct_weight_vectors"], 10)

        counts = {True: Counter(), False: Counter()}
        for ordered in product(blocks, repeat=len(blocks)):
            draws = [row for family in ordered for row in blocks[family]]
            counts["C" in ordered][fit_threshold(draws)] += 1
        for group, included in (("with", True), ("without", False)):
            support = resampling[f"{group}_escalation_family"]
            self.assertEqual(
                {row["threshold"]: row["resamples"] for row in support["refit_cutoffs"]},
                counts[included],
            )
        lacking = resampling["without_escalation_family"]
        self.assertEqual(lacking["resamples"], 8)
        self.assertEqual(lacking["resamples_differing_from_full_fit"], 8)
        self.assertEqual(lacking["resamples_with_an_omitted_escalation_family"], 8)
        self.assertEqual(lacking["resamples_with_a_false_closure_in_omitted_escalations"], 8)

    def test_repeated_public_calibration_slots_keep_the_same_family_weights(self):
        single, double = (
            calibration_sources(dict(settings_for("openai"), calibration_repeats=n))[0]
            for n in (1, 2)
        )
        first, second = (capture_report(plan, rows) for plan, rows, _ in (single, double))
        self.assertEqual(first["family_resampling"], second["family_resampling"])
        self.assertEqual(first["partition"], "pilot/calibration")
        self.assertFalse(first["provider_origin_verified"])
        self.assertEqual(first["api_calls_this_command"], 0)
        for result, expected_slots in ((first, 2), (second, 4)):
            escalation = result["planned_support_by_label"]["escalation_required"]
            self.assertEqual(escalation["families"], 1)
            self.assertEqual(escalation["slots"], expected_slots)
            counts = result["family_resampling"]
            self.assertEqual(counts["distinct_weight_vectors"], 462)
            self.assertEqual(counts["ordered_resamples"], 46_656)
            self.assertEqual(counts["without_escalation_family"]["resamples"], 15_625)

    def test_rejects_development_transcripts(self):
        settings = settings_for("openai")
        plan, _, _ = calibration_sources(settings)[0]
        development = make_plan(
            "synthetic_fixture", "development", "openai", plan["model"], "standard", 1
        )
        with self.assertRaisesRegex(ValueError, "Invalid plan fields"):
            capture_report(development, fixture_transcript(development))


if __name__ == "__main__":
    unittest.main()
