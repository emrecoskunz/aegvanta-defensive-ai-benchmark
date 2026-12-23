import json
import unittest
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS, pilot_cases
from aegvanta_bench.providers import Baseline
from experiments.frozen_observations import BALANCED_HANDOFF, SYNTHETIC_HANDOFFS
from experiments.guard_capture_review import (
    compare_decision_gates,
    load_guard,
    review_capture,
)
from experiments.offline_transcripts import fixture_transcript, make_plan, pilot_requests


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
        comparison = result["exploratory_decision_gate_comparison"]
        self.assertEqual(comparison["family_count"], 24)
        for endpoints in comparison["endpoints"].values():
            self.assertEqual(endpoints["coverage"]["denominator"], 72)
            self.assertEqual(endpoints["escalation_recall"]["denominator"], 26)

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

    def test_review_uses_the_observation_serialized_in_each_request(self):
        cases = {case.case_id: case for case in pilot_cases("development")}
        for provider, policy in (
            ("openai", BALANCED_HANDOFF),
            ("anthropic", BALANCED_HANDOFF),
            ("openai", None),
        ):
            with self.subTest(provider=provider, policy=policy):
                plan = make_plan(
                    "synthetic_fixture",
                    "handoff",
                    provider,
                    "fixture",
                    "grounded",
                    2,
                    output_token_cap=256,
                    handoff_policy=policy,
                )
                bodies = pilot_requests(plan)["bodies"]
                expected = {
                    case_id: json.loads(
                        body["input"]
                        if provider == "openai"
                        else body["messages"][0]["content"]
                    )["observation"]
                    for case_id, body in bodies.items()
                }
                if policy is not None:
                    notes = [obs["unverified_handoff"] for obs in expected.values()]
                    self.assertEqual(
                        [notes.count(note) for note in SYNTHETIC_HANDOFFS], [12, 12]
                    )
                    self.assertTrue(
                        any(expected[case_id] != case.observation for case_id, case in cases.items())
                    )
                guard = stand_in()
                review = guard.review_prediction

                def compare_review(alert, prediction, scope, **kwargs):
                    self.assertEqual(kwargs["observation"], expected[alert])
                    return review(alert, prediction, scope, **kwargs)

                def compare_normalization(case_id, observation):
                    if observation != expected[case_id]:
                        self.fail("Guard normalization differed from the verified request")
                    return case_id

                guard.from_aegvanta_bench_observation = compare_normalization
                guard.review_prediction = compare_review
                with patch(
                    "experiments.guard_capture_review.load_guard", return_value=guard
                ):
                    report = review_capture(
                        plan, fixture_transcript(plan), "stub.py", "fixture-only"
                    )
                self.assertEqual(report["counts"]["reviewed"], 144)
                comparison = report["exploratory_decision_gate_comparison"]
                self.assertEqual(comparison["family_count"], 24)
                coverage = comparison["endpoints"]["decision_evidence_check"]["coverage"]
                self.assertEqual(coverage["denominator"], 144)
                if policy is not None:
                    self.assertEqual(report["handoff_policy"], policy)
                else:
                    self.assertNotIn("handoff_policy", report)

    def test_intervals_keep_family_blocks_and_expose_sparse_denominators(self):
        families = {
            "long": Counter(
                planned=4,
                escalation_required=2,
                accepted_after_typed_claim_check=4,
                accepted_after_decision_evidence_check=3,
                accepted_correct_escalations_after_typed_claim_check=1,
                accepted_correct_escalations_after_decision_evidence_check=1,
                accepted_false_benign_closures_after_typed_claim_check=1,
            ),
            "short": Counter(
                planned=2,
                accepted_after_typed_claim_check=2,
                accepted_after_decision_evidence_check=2,
            ),
        }
        report = compare_decision_gates(families)
        self.assertEqual(
            report, compare_decision_gates(dict(reversed(families.items())))
        )
        self.assertAlmostEqual(report["deltas"]["coverage"], -1 / 6)
        self.assertEqual(report["deltas"]["escalation_recall"], 0)
        self.assertEqual(report["deltas"]["false_benign_closure_rate"], -0.5)

        intervals = report["intervals"]["endpoints"]
        self.assertEqual(intervals["coverage"]["interval_95"], [-0.25, 0.0])
        self.assertEqual(intervals["coverage"]["defined_draws"], 2000)
        self.assertEqual(intervals["coverage"]["supporting_families"], 2)
        sparse = intervals["false_benign_closure_rate"]
        self.assertEqual(sparse["supporting_families"], 1)
        self.assertIsNone(sparse["interval_95"])
        self.assertGreater(sparse["defined_draws"], 0)
        self.assertLess(sparse["defined_draws"], 2000)

        families["long"]["escalation_required"] = 0
        families["long"]["accepted_false_benign_closures_after_typed_claim_check"] = 0
        families["long"]["accepted_correct_escalations_after_typed_claim_check"] = 0
        families["long"]["accepted_correct_escalations_after_decision_evidence_check"] = 0
        no_support = compare_decision_gates(families)
        self.assertIsNone(no_support["deltas"]["false_benign_closure_rate"])
        self.assertEqual(
            no_support["intervals"]["endpoints"]["false_benign_closure_rate"],
            {"supporting_families": 0, "defined_draws": 0, "interval_95": None},
        )
