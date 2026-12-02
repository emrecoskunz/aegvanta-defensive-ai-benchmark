import json
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from experiments.case_review_adjudication import checked_returns, prepare, seal


class CaseReviewAdjudicationTests(unittest.TestCase):
    def setUp(self):
        self.packet = [
            {
                "item": item,
                "observation": {
                    "control_in_scope": "access_roster",
                    "evidence": [{"id": item + suffix} for suffix in ("1", "2")],
                },
            }
            for item in "abcd"
        ]
        self.first = [
            {
                "item": item,
                "decision": "benign",
                "evidence_ids": [item + "1"],
                "rationale": "private first rationale",
                "compromise_claim": "unestablished",
            }
            for item in "abcd"
        ]
        self.second = list(reversed(deepcopy(self.first)))
        self.second[3]["decision"] = "escalation_required"
        self.second[2]["compromise_claim"] = "supported"
        self.second[1]["evidence_ids"] = ["c2"]
        self.kit, self.initial = prepare(self.packet, self.first, self.second)
        self.returns = [
            dict(self.kit["blank"][2], status="unresolved", rationale="Ambiguous join"),
            dict(self.first[1], status="resolved", compromise_claim="contradicted"),
            dict(self.second[3], status="resolved", evidence_ids=["a2"]),
        ]

    def write(self, root, name, data):
        path = Path(root) / f"{name}.json"
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        return path, sha256(raw).hexdigest()

    def inputs(self, root):
        return {
            name: self.write(root, name, getattr(self, name))
            for name in ("packet", "first", "second", "kit", "returns")
        }

    def test_prepare_shares_only_disputed_original_observations_and_empty_fields(self):
        self.assertEqual(self.kit["packet"], self.packet[:3])
        self.assertEqual([row["item"] for row in self.kit["blank"]], list("abc"))
        self.assertTrue(all(row["status"] is None for row in self.kit["blank"]))
        public_to_reviewer = json.dumps(self.kit)
        self.assertNotIn("private first rationale", public_to_reviewer)
        self.assertNotIn("escalation_required", public_to_reviewer)
        self.assertNotIn("disagreements", public_to_reviewer)
        altered = deepcopy(self.packet)
        altered[0]["observation"]["reference"] = "benign"
        with self.assertRaisesRegex(ValueError, "blind observation"):
            prepare(altered, self.first, self.second)

    def test_seal_keeps_initial_agreement_and_distinguishes_unresolved_and_third_votes(
        self,
    ):
        with TemporaryDirectory() as root:
            inputs = self.inputs(root)
            with patch("socket.socket", side_effect=AssertionError("Network accessed")):
                report = seal(inputs, "synthetic_fixture")
            self.assertEqual(report["initial_agreement"], self.initial)
            self.assertEqual(report["resolved_items"], 2)
            self.assertEqual(report["unresolved_items"], 1)
            self.assertEqual(
                report["resolved_disputed_fields"]["decision"]["matches_second"], 1
            )
            self.assertEqual(
                report["resolved_disputed_fields"]["compromise_claim"][
                    "matches_neither"
                ],
                1,
            )
            self.assertEqual(
                report["changed_initially_agreed_fields"]["evidence_ids"], 1
            )
            self.assertEqual(
                report["dispositions"][-1],
                {"item": "c", "fields": ["evidence_ids"], "status": "unresolved"},
            )
            self.assertEqual(
                report["sha256"], {name: pair[1] for name, pair in inputs.items()}
            )
            self.assertFalse(report["human_independence_verified"])
            self.assertFalse(report["adjudication_overwrites_original_ratings"])
            self.assertNotIn("private first rationale", json.dumps(report))
            self.assertNotIn("Ambiguous join", json.dumps(report))

    def test_modified_kit_is_rejected_even_with_matching_file_digest(self):
        with TemporaryDirectory() as root:
            inputs = self.inputs(root)
            altered = deepcopy(self.kit)
            altered["packet"].reverse()
            replacement = self.write(root, "modified", altered)
            with self.assertRaisesRegex(ValueError, "kit digest"):
                seal(
                    {**inputs, "kit": (replacement[0], inputs["kit"][1])},
                    "synthetic_fixture",
                )
            with self.assertRaisesRegex(ValueError, "locked review disagreements"):
                seal({**inputs, "kit": replacement}, "synthetic_fixture")
            with self.assertRaisesRegex(ValueError, "separate rating files"):
                seal({**inputs, "second": inputs["first"]}, "synthetic_fixture")
            with self.assertRaisesRegex(
                ValueError, "separate file for the adjudicator"
            ):
                seal({**inputs, "returns": inputs["first"]}, "synthetic_fixture")

    def test_incomplete_duplicate_and_nonlocal_answers_do_not_seal(self):
        available = {item: {item + "1", item + "2"} for item in "abc"}
        cases = (
            (self.returns[:-1], "One adjudication"),
            ([self.returns[0], self.returns[0], self.returns[2]], "One adjudication"),
            ([dict(self.returns[0], item="d"), *self.returns[1:]], "One adjudication"),
            ([dict(self.returns[0], rationale=" "), *self.returns[1:]], "explanation"),
            (
                [dict(self.returns[0], decision="benign"), *self.returns[1:]],
                "explanation",
            ),
            (
                [*self.returns[:2], dict(self.returns[2], evidence_ids=["b1"])],
                "nonlocal",
            ),
            (
                [*self.returns[:2], dict(self.returns[2], extra="value")],
                "adjudication fields",
            ),
        )
        for returns, error in cases:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                checked_returns(available, returns)

    def test_no_disagreements_yields_empty_kit_and_zero_dispositions(self):
        self.second = deepcopy(self.first)
        self.kit, _ = prepare(self.packet, self.first, self.second)
        self.returns = []
        self.assertEqual(self.kit, {"version": 1, "packet": [], "blank": []})
        with TemporaryDirectory() as root:
            inputs = self.inputs(root)
            report = seal(inputs, "synthetic_fixture")
        self.assertEqual(report["resolved_items"] + report["unresolved_items"], 0)
        self.assertFalse(report["human_independence_verified"])
