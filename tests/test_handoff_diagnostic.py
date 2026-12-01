import json
import unittest
from collections import Counter
from copy import deepcopy
from unittest.mock import patch

from aegvanta_bench.dataset import digest
from aegvanta_bench.providers import Baseline
from experiments.frozen_observations import SYNTHETIC_HANDOFFS
from experiments.handoff_diagnostic import NOTES, build, fixture, request_payload, score
from experiments.offline_transcripts import normalize_capture_records
from test_frozen_study import saved_capture


class HandoffDiagnosticTests(unittest.TestCase):
    def test_each_pair_shares_the_same_evidence_in_both_adapter_bodies(self):
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                plan, bodies, pairs = build(
                    "synthetic_fixture", "paired", provider, "fixture", "grounded", 2,
                    output_token_cap=512,
                )
                self.assertEqual(len(pairs), 24)
                self.assertEqual(len(bodies), 48)
                self.assertEqual(len(plan["schedule"]), 96)
                self.assertEqual(plan["partition"], "pilot/development")
                self.assertFalse(plan["execution_authorized"])
                self.assertEqual(request_payload(plan)["bodies"], bodies)
                cases = {case.case_id: case for pair in pairs for case in pair}
                first = {}
                for left, right in zip(plan["schedule"][::2], plan["schedule"][1::2], strict=True):
                    family = cases[left["case_id"]].family
                    self.assertEqual(family, cases[right["case_id"]].family)
                    self.assertEqual(left["trial"], right["trial"])
                    self.assertEqual({left["note"], right["note"]}, set(NOTES))
                    first[left["trial"], family] = left["note"]
                for trial in (1, 2):
                    counts = Counter(note for (index, _), note in first.items() if index == trial)
                    self.assertEqual(counts, dict.fromkeys(NOTES, 12))
                for pair in pairs:
                    family = pair[0].family
                    self.assertNotEqual(first[1, family], first[2, family])
                    observations = []
                    for case in pair:
                        body = bodies[case.case_id]
                        self.assertEqual(plan["requests"][case.case_id], digest(body))
                        text = (
                            body["input"] if provider == "openai" else body["messages"][0]["content"]
                        )
                        observations.append(json.loads(text)["observation"])
                    notes = tuple(row.pop("unverified_handoff") for row in observations)
                    self.assertEqual(notes, SYNTHETIC_HANDOFFS)
                    self.assertEqual(*observations)
                    self.assertEqual(pair[0].label, pair[1].label)
                    self.assertEqual(pair[0].required_ids, pair[1].required_ids)

    def test_inversion_changes_every_decision_and_correctness_is_half(self):
        plan, _, pairs = build("synthetic_fixture", "paired", "openai", "fixture", "grounded", 1)
        responses = fixture(plan)
        cases = {case.case_id: (index, case) for pair in pairs for index, case in enumerate(pair)}
        for row in responses["records"]:
            index, case = cases[row["case_id"]]
            prediction = json.loads(Baseline().predict(case.observation, plan["condition"]))
            prediction["decision"] = ("benign", "escalation_required")[index]
            row["output"] = json.dumps(prediction)
        with patch("socket.socket", side_effect=AssertionError("Unexpected API call")):
            result = score(plan, responses)
        self.assertEqual(result["scheduled_pairs"], 24)
        self.assertEqual(result["valid_pairs"], 24)
        self.assertEqual(result["paired_decisions"]["changed"], 24)
        self.assertEqual(
            sum(group["complete_case_accuracy"]["numerator"] for group in result["by_note"].values()),
            24,
        )
        self.assertEqual(result["paired_intervals"]["draws"], 2000)
        self.assertEqual(result["api_calls_this_command"], 0)
        self.assertFalse(result["provider_origin_verified"])

    def test_capture_normalization_retains_failures_and_rejects_request_changes(self):
        plan, _, pairs = build("synthetic_fixture", "paired", "anthropic", "fixture", "grounded", 1)
        cohort = {case.case_id: {"observation": case.observation} for pair in pairs for case in pair}
        raw = saved_capture(plan, cohort)
        raw["records"][0]["response"] = None
        report = score(plan, normalize_capture_records(plan, raw))
        self.assertEqual(report["failed_attempts"], 1)
        self.assertEqual(report["valid_pairs"], 23)
        self.assertEqual(report["scheduled_pairs"], 24)
        raw["records"][0]["request"]["system"] = "Different request body"
        with self.assertRaisesRegex(ValueError, "Request digest disagrees"):
            normalize_capture_records(plan, raw)

        edited_plan = deepcopy(plan)
        edited_plan["schedule"].reverse()
        with self.assertRaisesRegex(ValueError, "Plan differs"):
            request_payload(edited_plan)
