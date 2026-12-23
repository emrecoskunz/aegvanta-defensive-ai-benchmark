import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from aegvanta_bench.dataset import CONTROL_FIELDS, LABELS, pilot_cases
from aegvanta_bench.evidence import adjudicate, supports
from aegvanta_bench.providers import Baseline
from experiments.capture_calibration import fit_capture
from experiments.development_decision_gate import (
    DEFAULT_DRAWS,
    claim_deferral_reason,
    compare,
)
from test_capture_calibration import make_capture


def baseline_outputs(partition, transcript):
    cases = {case.case_id: case for case in pilot_cases(partition)}
    for record in transcript["records"]:
        record["output"] = Baseline().predict(
            cases[record["case_id"]].observation, "grounded"
        )
    return cases


class DevelopmentDecisionGateTests(unittest.TestCase):
    def setUp(self):
        self.cal, self.cal_transcript = make_capture("calibration")
        self.dev, self.dev_transcript = make_capture("development")
        self.cases = baseline_outputs("development", self.dev_transcript)

    def report(self):
        fit = fit_capture(self.cal, self.cal_transcript)
        with patch("socket.socket", side_effect=AssertionError("network accessed")):
            return compare(
                fit, self.cal, self.cal_transcript, self.dev, self.dev_transcript
            )

    def test_same_cutoff_retains_failures_and_distinguishes_claim_and_label_risk(self):
        baseline_outputs("calibration", self.cal_transcript)
        records = self.dev_transcript["records"]
        restricting = [
            record
            for record in records
            if record["trial"] == 1
            and self.cases[record["case_id"]].variant == "complete"
            and self.cases[record["case_id"]].label == LABELS[1]
        ]
        for index, record in enumerate(restricting[:3]):
            answer = json.loads(record["output"])
            if index == 0:
                answer["claims"].append(
                    {
                        "predicate": "confirmed_compromise",
                        "evidence_ids": answer["claims"][0]["evidence_ids"],
                    }
                )
            elif index == 1:
                answer["claims"].pop()
            else:
                answer["decision"] = LABELS[0]
            record["output"] = json.dumps(answer)
        missing = [
            row for row in records if self.cases[row["case_id"]].variant == "missing"
        ]
        missing[0].update(status="failed", output=None)
        missing[1]["output"] = "malformed"
        report = self.report()
        base, extra = report["policies"].values()
        self.assertEqual(report["threshold"], 0.95)
        self.assertEqual(report["family_count"], 24)
        self.assertEqual(report["trial_count"], 2)
        self.assertEqual(report["failed_attempts"], 1)
        self.assertEqual(report["invalid_outputs"], 2)
        self.assertEqual(
            report["additional_deferrals_by_reason"],
            {"unsupported_claim": 1, "missing_decision_claim": 2},
        )
        self.assertEqual(base["coverage"]["denominator"], 144)
        self.assertEqual(base["coverage"]["numerator"], 96)
        self.assertEqual(extra["coverage"]["numerator"], 93)
        self.assertEqual(base["selective_label_risk"]["numerator"], 1)
        self.assertEqual(base["unsupported_output_rate_among_accepted"]["numerator"], 1)
        self.assertEqual(
            extra["unsupported_output_rate_among_accepted"]["numerator"], 0
        )
        self.assertEqual(base["false_benign_closure_rate"]["numerator"], 1)
        self.assertEqual(extra["false_benign_closure_rate"]["numerator"], 0)
        self.assertEqual(base["escalation_recall"]["numerator"], 51)
        self.assertEqual(extra["escalation_recall"]["numerator"], 49)
        self.assertLess(report["paired_deltas"]["coverage"], 0)
        self.assertEqual(
            report["intervals"]["endpoints"]["coverage"]["defined_draws"],
            DEFAULT_DRAWS,
        )
        self.assertNotIn(restricting[0]["case_id"], json.dumps(report))
        self.assertFalse(report["auto_action_authorized"])

    def test_predictions_with_conflicting_supported_control_claims_defer(self):
        case = next(case for case in self.cases.values() if case.label == LABELS[0])
        observation = deepcopy(case.observation)
        prediction = json.loads(Baseline().predict(observation, "grounded"))
        win_id, control_id = prediction["claims"][-1]["evidence_ids"]
        original = next(
            row for row in observation["evidence"] if row["id"] == control_id
        )
        opposite = deepcopy(original)
        opposite["id"] = "E-3333333333333333"
        field, _, restricting = CONTROL_FIELDS[observation["control_in_scope"]]
        opposite["data"][field] = restricting
        observation["evidence"].append(opposite)
        prediction["claims"].append(
            {
                "predicate": "control_restricts_logon",
                "evidence_ids": [win_id, opposite["id"]],
            }
        )
        self.assertTrue(
            all(supports(claim, observation) for claim in prediction["claims"])
        )
        self.assertEqual(
            claim_deferral_reason(prediction, observation), "conflicting_control_claims"
        )

    def test_uncited_conflict_defers_only_for_the_cited_logon(self):
        for verdict in LABELS[:2]:
            with self.subTest(verdict=verdict):
                case = next(
                    case
                    for case in self.cases.values()
                    if case.variant == "complete" and case.label == verdict
                )
                observation = deepcopy(case.observation)
                prediction = json.loads(Baseline().predict(observation, "grounded"))
                win_id, control_id = prediction["claims"][-1]["evidence_ids"]
                records = {row["id"]: row for row in observation["evidence"]}
                opposite = deepcopy(records[control_id])
                opposite["id"] = "E-3333333333333333"
                control = observation["control_in_scope"]
                field, permitting, restricting = CONTROL_FIELDS[control]
                opposite["data"][field] = (
                    restricting if verdict == LABELS[0] else permitting
                )
                observation["evidence"].append(opposite)
                self.assertTrue(
                    all(supports(c, observation) for c in prediction["claims"])
                )
                for _ in range(2):
                    self.assertEqual(
                        claim_deferral_reason(prediction, observation),
                        "conflicting_control_evidence",
                    )
                    observation["evidence"].reverse()

                valid_until = opposite["data"]["valid_until"]
                opposite["data"]["valid_until"] = records[win_id]["timestamp"]
                self.assertIsNone(claim_deferral_reason(prediction, observation))
                opposite["data"]["valid_until"] = valid_until

                unrelated = deepcopy(records[win_id])
                unrelated["id"] = "E-6666666666666666"
                unrelated["win"]["system"]["computer"] = "other-host.test"
                opposite["data"]["host"] = "other-host.test"
                observation["evidence"].append(unrelated)
                self.assertIsNone(claim_deferral_reason(prediction, observation))

    def test_selection_does_not_use_reference_verdict(self):
        baseline_outputs("calibration", self.cal_transcript)
        original = self.report()

        def wrong_reference(case, raw):
            row = adjudicate(case, raw)
            return {**row, "truth": LABELS[2], "decision_supported": False}

        source = "experiments.development_decision_gate.adjudicate"
        with patch(source, side_effect=wrong_reference):
            changed = self.report()
        for policy in original["policies"]:
            old, new = original["policies"][policy], changed["policies"][policy]
            self.assertEqual(old["coverage"], new["coverage"])
            self.assertGreater(new["selective_label_risk"]["rate"], 0)
            self.assertEqual(new["supported_decisions_over_planned"]["numerator"], 0)

    def test_no_fitted_cutoff_produces_undefined_conditional_differences(self):
        report = self.report()
        self.assertIsNone(report["threshold"])
        self.assertFalse(report["additional_deferrals_by_reason"])
        self.assertIsNone(report["paired_deltas"]["selective_label_risk"])
        self.assertEqual(
            report["intervals"]["endpoints"]["selective_label_risk"],
            {"interval_95": None, "defined_draws": 0},
        )
