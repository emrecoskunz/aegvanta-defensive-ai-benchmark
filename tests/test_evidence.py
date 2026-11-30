import copy
import json
import unittest

from aegvanta_bench.dataset import pilot_cases
from aegvanta_bench.evidence import adjudicate, supports
from aegvanta_bench.providers import Baseline, Mock, claim


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.case = pilot_cases("development")[0]
        self.pred = json.loads(Baseline().predict(self.case.observation, "grounded"))
        self.auth, self.policy = self.case.required_ids

    def test_baseline_matches_generation_oracle_on_both_pilot_folds(self):
        for part in ("development", "calibration"):
            for case in pilot_cases(part):
                row = adjudicate(case, Baseline().predict(case.observation, "grounded"))
                self.assertTrue(row["decision_supported"], case.case_id)
                self.assertEqual(row["unsupported"], 0)

    def test_real_citation_does_not_prove_compromise(self):
        row = adjudicate(self.case, Mock().predict(self.case.observation, "grounded"))
        self.assertEqual(
            (row["unsupported"], row["claims"], row["unknown_citations"]), (1, 2, 0)
        )
        self.assertFalse(row["decision_supported"])

    def test_right_label_with_irrelevant_or_missing_support(self):
        for ids in ((self.auth,), (self.policy,), ("E-ffffffffffffffff",)):
            self.pred["claims"][-1]["evidence_ids"] = list(ids)
            row = adjudicate(self.case, json.dumps(self.pred))
            self.assertEqual(row["prediction"], row["truth"])
            self.assertFalse(row["decision_supported"])
            self.assertEqual(row["unsupported"], 1)

    def test_scope_and_time_joins(self):
        verdict = self.pred["claims"][-1]
        self.assertTrue(supports(verdict, self.case.observation))
        for field, value in (
            ("actor", "another-user"),
            ("host", "other-host"),
            ("logon_type", 99),
            ("control", "other"),
        ):
            obs = copy.deepcopy(self.case.observation)
            policy = next(r for r in obs["evidence"] if r["id"] == self.policy)
            policy["data"][field] = value
            self.assertFalse(supports(verdict, obs))
        for field, expected in (("valid_from", True), ("valid_until", False)):
            obs = copy.deepcopy(self.case.observation)
            records = {r["id"]: r for r in obs["evidence"]}
            records[self.policy]["data"][field] = records[self.auth]["timestamp"]
            self.assertEqual(supports(verdict, obs), expected)

    def test_output_schema_rejects_unscored_prose_nan_duplicate_keys_and_bad_ids(self):
        variants = [
            dict(self.pred, confidence=c)
            for c in (True, -1, 1.1, float("nan"), float("inf"))
        ]
        variants.extend(
            [
                dict(self.pred, notes="compromised"),
                dict(self.pred, claims=[]),
                dict(
                    self.pred, claims=[claim("successful_logon", self.auth, self.auth)]
                ),
                dict(self.pred, claims=[claim("successful_logon", "E-bad")]),
                dict(self.pred, claims=[claim("free_text", self.auth)]),
                dict(self.pred, claims=[claim("successful_logon", self.auth)] * 2),
            ]
        )
        for raw in [json.dumps(v) for v in variants] + [
            '{"decision":"benign",' + json.dumps(self.pred)[1:],
            "[]",
            "bad",
        ]:
            self.assertFalse(adjudicate(self.case, raw)["valid"])

    def test_citations_are_local_to_the_case(self):
        other = pilot_cases("development")[3]
        self.assertFalse(
            supports(
                claim("successful_logon", other.required_ids[0]), self.case.observation
            )
        )
