import unittest
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS, pilot_cases
from aegvanta_bench.providers import Baseline
from experiments.calibration_family_risk import (
    ALPHA,
    CUTOFFS,
    DEFERRED,
    ESCALATED,
    FALSE_CLOSURE,
    capture_report,
    family_outcomes,
    one_sided_upper,
    paired_family_outcomes,
)
from experiments.offline_transcripts import fixture_transcript, make_plan


class FamilyRiskTests(unittest.TestCase):
    def test_binomial_bound_and_multiplicity(self):
        self.assertIsNone(one_sided_upper(0, 0, ALPHA))
        self.assertEqual(one_sided_upper(2, 2, ALPHA), 1.0)
        self.assertAlmostEqual(one_sided_upper(0, 1, ALPHA), 0.95)
        self.assertAlmostEqual(one_sided_upper(1, 3, ALPHA), 0.8646496378)
        self.assertLessEqual(one_sided_upper(0, 29, ALPHA), 0.10)
        adjusted = ALPHA / len(CUTOFFS)
        self.assertGreater(one_sided_upper(0, 45, adjusted), 0.10)
        self.assertLessEqual(one_sided_upper(0, 46, adjusted), 0.10)

    def test_false_closure_precedes_escalation_in_the_same_family(self):
        wrong = dict(
            family="a",
            truth=LABELS[1],
            prediction=LABELS[0],
            confidence=0.8,
            valid=True,
        )
        right = dict(wrong, prediction=LABELS[1], confidence=0.95)
        failed = dict(right, family="b", confidence=None, valid=False)
        rows = [wrong, right, wrong, failed]
        loose = family_outcomes(rows, 0.8)
        self.assertEqual(loose["families_with_false_benign_closure"], 1)
        self.assertEqual(loose["families_escalated_without_false_closure"], 0)
        self.assertEqual(loose["families_with_all_required_slots_deferred"], 1)
        self.assertEqual(loose["observed_false_closure_rate"], 0.5)
        strict = family_outcomes(rows, 0.9)
        self.assertEqual(strict["families_with_false_benign_closure"], 0)
        self.assertEqual(strict["families_escalated_without_false_closure"], 1)
        self.assertEqual(strict["families_with_all_required_slots_deferred"], 1)
        fixed = family_outcomes(rows, 0.9, alpha=0.05 / 4)
        self.assertEqual(fixed["escalation_required_families"], 2)
        self.assertAlmostEqual(
            fixed["one_sided_simultaneous_upper_bound_if_iid"], 1 - (0.05 / 4) ** 0.5
        )

    def test_paired_outcomes_expose_discordance_with_unchanged_marginals(self):
        standard = {"a": FALSE_CLOSURE, "b": ESCALATED, "c": DEFERRED}
        grounded = {"c": FALSE_CLOSURE, "b": DEFERRED, "a": ESCALATED}
        report = paired_family_outcomes(standard, grounded)
        self.assertEqual(report["escalation_required_families"], 3)
        transitions = report["transitions_standard_to_grounded"]
        self.assertEqual(transitions[FALSE_CLOSURE][ESCALATED], 1)
        self.assertEqual(transitions[ESCALATED][DEFERRED], 1)
        self.assertEqual(transitions[DEFERRED][FALSE_CLOSURE], 1)
        self.assertEqual(sum(row[status] for status, row in transitions.items()), 0)
        self.assertEqual(set(report["rate_deltas"].values()), {0.0})
        uncertainty = report["intervals"]
        self.assertFalse(uncertainty["simultaneous"])
        for interval in uncertainty["rate_deltas"].values():
            self.assertEqual(interval["interval_95"], [-1.0, 1.0])
            self.assertEqual(interval["defined_draws"], uncertainty["draws"])
        self.assertEqual(
            report, paired_family_outcomes(dict(reversed(standard.items())), grounded)
        )
        with self.assertRaisesRegex(ValueError, "differ across paired arms"):
            paired_family_outcomes(standard, {"a": ESCALATED})

    def test_zero_or_one_restricting_family_has_no_paired_interval(self):
        for standard, grounded, difference in (
            ({}, {}, None),
            ({"a": FALSE_CLOSURE}, {"a": DEFERRED}, -1.0),
        ):
            report = paired_family_outcomes(standard, grounded)
            self.assertEqual(report["rate_deltas"][FALSE_CLOSURE], difference)
            for interval in report["intervals"]["rate_deltas"].values():
                self.assertEqual(interval, {"interval_95": None, "defined_draws": 0})

    def test_repeats_do_not_inflate_pilot_support_and_scope_is_enforced(self):
        for repeats in (1, 3):
            plan = make_plan(
                "synthetic_fixture",
                f"risk-{repeats}",
                "openai",
                "fixture-only",
                "grounded",
                repeats,
                partition="calibration",
            )
            transcript = fixture_transcript(plan, partition="calibration")
            cases = {case.case_id: case for case in pilot_cases("calibration")}
            for row in transcript["records"]:
                row["output"] = Baseline().predict(
                    cases[row["case_id"]].observation, "grounded"
                )
            transcript["records"][0].update(status="failed", output=None)
            with patch("socket.socket", side_effect=AssertionError("Network accessed")):
                result = capture_report(plan, transcript)
            self.assertEqual(
                result["support"]["escalation_required_cases"], 2 * repeats
            )
            self.assertEqual(result["support"]["escalation_required_families"], 1)
            self.assertEqual(result["failed_attempts"], 1)
            self.assertEqual(result["invalid_slots_including_failures"], 1)
            self.assertFalse(result["iid_sampling_established"])
            for point in result["operating_points"]:
                self.assertAlmostEqual(
                    point["one_sided_simultaneous_upper_bound_if_iid"], 1 - ALPHA / 6
                )
                self.assertFalse(point["bound_at_or_below_reference_risk"])
            with (
                patch(
                    "experiments.offline_transcripts.pilot_cases", wraps=pilot_cases
                ) as render,
                self.assertRaisesRegex(ValueError, "calibration partition"),
            ):
                capture_report(dict(plan, partition="pilot/held_out"), transcript)
            render.assert_called_once_with("calibration")
