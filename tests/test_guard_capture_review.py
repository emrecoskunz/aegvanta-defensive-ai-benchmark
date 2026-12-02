import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS, pilot_cases
from aegvanta_bench.providers import Baseline
from experiments.guard_capture_review import load_guard, review_capture
from experiments.offline_transcripts import fixture_transcript, make_plan


def stand_in(auto_action=False, mutate=False, mutate_prediction=False):
    def review(alert, prediction, scope, *, observation, abstention_policy):
        if mutate:
            observation["control_in_scope"] = "changed"
        if mutate_prediction:
            prediction["claims"].clear()
        return SimpleNamespace(
            auto_action_permitted=auto_action,
            triage=SimpleNamespace(auto_action_permitted=False),
            abstention=SimpleNamespace(
                effective_decision=prediction["decision"],
                abstained=False,
            ),
            integrity=SimpleNamespace(valid=True),
            human_review_required=True,
        )

    return SimpleNamespace(
        ScopeBoundary=SimpleNamespace(from_dict=lambda value: value),
        AbstentionPolicy=lambda: SimpleNamespace(
            benign_min_confidence=0.85,
            escalation_min_confidence=0.55,
            max_abstention_confidence=0.5,
        ),
        from_aegvanta_bench_observation=lambda case_id, observation: case_id,
        review_prediction=review,
    )


class GuardCaptureReviewTests(unittest.TestCase):
    def setUp(self):
        self.plan = make_plan(
            "synthetic_fixture", "guard", "anthropic", "fixture", "grounded", 1
        )
        self.transcript = fixture_transcript(self.plan)

    def test_pinned_source_loads_exact_bytes_only(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "guard.py"
            body = b"from dataclasses import dataclass\n@dataclass\nclass TestGuardType:\n    x: int = 3\n"
            source.write_bytes(body)
            digest = sha256(body).hexdigest()
            self.assertEqual(load_guard(source, digest).TestGuardType().x, 3)
            source.write_bytes(b"raise RuntimeError('this source must not run')\n")
            with self.assertRaisesRegex(ValueError, "recorded digest"):
                load_guard(source, digest)

    def test_structural_success_does_not_replace_semantic_support(self):
        self.transcript["records"][0].update(status="failed", output=None)
        self.transcript["records"][1]["output"] = "invalid"
        with patch(
            "experiments.guard_capture_review.load_guard", return_value=stand_in()
        ):
            result = review_capture(
                self.plan, self.transcript, "stub.py", "fixture-only"
            )
        counts = result["counts"]
        self.assertEqual(counts["planned"], 72)
        self.assertEqual(counts["unreviewed_invalid_or_failed"], 2)
        self.assertEqual(counts["reviewed"], 70)
        self.assertEqual(counts["guard_integrity_pass_with_unsupported_claims"], 70)
        self.assertEqual(counts["accepted_with_unsupported_claims"], 70)
        self.assertEqual(counts["accepted_after_typed_claim_check"], 0)
        self.assertEqual(result["coverage_after_typed_claim_check"], 0)
        self.assertEqual(counts["accepted_after_decision_evidence_check"], 0)
        self.assertEqual(
            result["decision_evidence_deferrals_by_reason"], {"unsupported_claim": 70}
        )
        self.assertEqual(result["failed_attempts"], 1)
        self.assertTrue(result["all_auto_action_disabled"])

    def test_supported_event_alone_does_not_justify_escalation(self):
        cases = {case.case_id: case for case in pilot_cases("development")}
        restricting = next(case for case in cases.values() if case.label == LABELS[1])
        for record in self.transcript["records"]:
            case = cases[record["case_id"]]
            prediction = json.loads(Baseline().predict(case.observation, "grounded"))
            if case.case_id == restricting.case_id:
                prediction["claims"] = [
                    claim
                    for claim in prediction["claims"]
                    if claim["predicate"] == "successful_logon"
                ]
            record["output"] = json.dumps(prediction)

        with patch(
            "experiments.guard_capture_review.load_guard", return_value=stand_in()
        ):
            result = review_capture(self.plan, self.transcript, "stub.py", "fixture-only")

        counts = result["counts"]
        self.assertEqual(counts["accepted_with_unsupported_claims"], 0)
        self.assertEqual(counts["accepted_after_typed_claim_check"], counts["accepted"])
        self.assertEqual(
            result["decision_evidence_deferrals_by_reason"], {"missing_decision_claim": 1}
        )
        self.assertEqual(
            counts["accepted_after_decision_evidence_check"], counts["accepted"] - 1
        )
        self.assertEqual(
            counts["accepted_correct_escalations_after_decision_evidence_check"],
            counts["accepted_correct_escalations"] - 1,
        )
        self.assertEqual(
            result["coverage_after_decision_evidence_check"],
            counts["accepted_after_decision_evidence_check"] / counts["planned"],
        )

    def test_guard_contract_violations_halt_report(self):
        for kwargs, error in (
            ({"auto_action": True}, "review-only"),
            ({"mutate": True}, "changed the benchmark observation"),
            ({"mutate_prediction": True}, "changed the benchmark prediction"),
        ):
            with self.subTest(kwargs=kwargs):
                with patch(
                    "experiments.guard_capture_review.load_guard",
                    return_value=stand_in(**kwargs),
                ):
                    with self.assertRaisesRegex(ValueError, error):
                        review_capture(
                            self.plan, self.transcript, "stub.py", "fixture-only"
                        )
