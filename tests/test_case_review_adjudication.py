import json
import unittest
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.annotation import mask
from aegvanta_bench.dataset import pilot_cases
from experiments.case_review_adjudication import (
    checked_returns,
    prepare,
    reconcile,
    seal,
)


class CaseReviewAdjudicationTests(unittest.TestCase):
    def setUp(self):
        template = next(
            case.observation
            for case in pilot_cases("development")
            if case.variant == "complete" and len(case.observation["evidence"]) == 2
        )
        self.packet = []
        self.refs = {}
        for index, item in enumerate("abcd"):
            refs = {
                row["id"]: f"E-{(2 * index + slot):016x}"
                for slot, row in enumerate(template["evidence"], 1)
            }
            observation = mask(
                template, refs, timedelta(),
                lambda value: sha256(value.encode()).hexdigest()[:16],
            )
            observation.pop("unverified_handoff")
            self.packet.append({"item": item, "observation": observation})
            self.refs[item] = list(refs.values())
        self.first = [
            {
                "item": item,
                "decision": "benign",
                "evidence_ids": [self.refs[item][0]],
                "rationale": "private first rationale",
                "compromise_claim": "unestablished",
            }
            for item in "abcd"
        ]
        self.second = list(reversed(deepcopy(self.first)))
        self.second[3]["decision"] = "escalation_required"
        self.second[2]["compromise_claim"] = "supported"
        self.second[1]["evidence_ids"] = [self.refs["c"][1]]
        self.kit, self.initial = prepare(self.packet, self.first, self.second)
        self.returns = [
            dict(self.kit["blank"][2], status="unresolved", rationale="Ambiguous join"),
            dict(self.first[1], status="resolved", compromise_claim="contradicted"),
            dict(self.second[3], status="resolved", evidence_ids=[self.refs["a"][1]]),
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

    def custody_inputs(self, root):
        inputs = self.inputs(root)
        key = {
            item: {
                "available_ids": self.refs[item],
                "required_ids": [self.refs[item][0]],
                "variant": group,
                "decision": decision,
            }
            for item, group, decision in (
                ("a", "actor", "escalation_required"),
                ("b", "host", "benign"),
                ("c", "actor", "insufficient_evidence"),
                ("d", "host", "benign"),
            )
        }
        return {
            **inputs,
            "receipt": self.write(root, "receipt", seal(inputs, "synthetic_fixture")),
            "key": self.write(root, "key", key),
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

    def test_prepare_rejects_nonrubric_fields_inside_blinded_evidence(self):
        locations = (
            ("windows", (), "Windows observation evidence"),
            ("windows", ("win", "eventdata"), "Windows event data"),
            ("wazuh", ("data",), "Wazuh evidence data"),
            ("wazuh", ("agent",), "synthetic Wazuh decoder or agent"),
        )
        for source, path, error in locations:
            with self.subTest(source=source, path=path):
                altered = deepcopy(self.packet)
                target = next(
                    row for row in altered[0]["observation"]["evidence"]
                    if row["source"] == source
                )
                for field in path:
                    target = target[field]
                target["reference_only"] = "fixture private analyst judgment"
                with self.assertRaisesRegex(ValueError, error):
                    prepare(altered, self.first, self.second)

    def test_prepare_rejects_principals_that_were_not_blinded(self):
        altered = deepcopy(self.packet)
        windows = next(
            row for row in altered[0]["observation"]["evidence"]
            if row["source"] == "windows"
        )
        windows["win"]["eventdata"]["targetUserName"] = "sim-user-deadbeef"
        with self.assertRaisesRegex(ValueError, "blinded synthetic principals"):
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
        available = {item: set(self.refs[item]) for item in "abc"}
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
                [*self.returns[:2], dict(self.returns[2], evidence_ids=[self.refs["b"][0]])],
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

    def test_custody_reports_distinct_original_and_resolved_denominators(self):
        with TemporaryDirectory() as root:
            inputs = self.custody_inputs(root)
            report = reconcile(inputs, "synthetic_fixture")
        self.assertFalse(report["human_independence_verified"])
        self.assertFalse(report["reference_updated"])
        self.assertEqual(
            report["sha256"], {name: item[1] for name, item in inputs.items()}
        )
        escalating = report["by_reference"]["escalation_required"]
        self.assertEqual(escalating["original"]["first"]["matches"]["decision"], 0)
        self.assertEqual(escalating["original"]["second"]["matches"]["decision"], 1)
        third = escalating["follow_up"]["resolved"]
        self.assertEqual(third["ratings"], 1)
        self.assertEqual(third["matches"]["decision"], 1)
        self.assertEqual(third["matches"]["exact_citation_set"], 0)
        insufficient = report["by_reference"]["insufficient_evidence"]
        self.assertEqual(insufficient["follow_up"]["disputed_items"], 1)
        self.assertEqual(insufficient["follow_up"]["unresolved_items"], 1)
        self.assertEqual(insufficient["follow_up"]["resolved"]["ratings"], 0)
        joins = report["by_packet_group_and_reference"]
        self.assertEqual(joins["host"]["escalation_required"]["items"], 0)
        self.assertEqual(joins["host"]["benign"]["original"]["first"]["ratings"], 2)
        self.assertEqual(
            joins["logon_type"]["benign"]["follow_up"]["resolved"]["ratings"], 0
        )
        text = json.dumps(report)
        self.assertNotIn(self.refs["a"][0], text)
        self.assertNotIn("private first rationale", text)

    def test_custody_rebuilds_seal_before_using_key_and_preserves_key_binding(self):
        with TemporaryDirectory() as root:
            inputs = self.custody_inputs(root)
            receipt = json.loads(inputs["receipt"][0].read_bytes())
            receipt["unresolved_items"] = 0
            tampered = self.write(root, "changed-receipt", receipt)
            with self.assertRaisesRegex(ValueError, "receipt digest"):
                reconcile(
                    {**inputs, "receipt": (tampered[0], inputs["receipt"][1])},
                    "synthetic_fixture",
                )
            with self.assertRaisesRegex(ValueError, "differs from its locked inputs"):
                reconcile({**inputs, "receipt": tampered}, "synthetic_fixture")
            key = json.loads(inputs["key"][0].read_bytes())
            key["a"]["variant"] = "complete"
            changed_key = self.write(root, "changed-key", key)
            with self.assertRaisesRegex(ValueError, "key digest"):
                reconcile(
                    {**inputs, "key": (changed_key[0], inputs["key"][1])},
                    "synthetic_fixture",
                )
            with self.assertRaisesRegex(ValueError, "recognized set of packet groups"):
                reconcile({**inputs, "key": changed_key}, "synthetic_fixture")

    def test_custody_accepts_standard_pilot_variants_with_no_follow_up(self):
        self.second = deepcopy(self.first)
        self.kit, _ = prepare(self.packet, self.first, self.second)
        self.returns = []
        with TemporaryDirectory() as root:
            inputs = self.custody_inputs(root)
            key = json.loads(inputs["key"][0].read_bytes())
            for row, variant in zip(
                key.values(), ("complete", "missing", "missing", "misleading")
            ):
                row["variant"] = variant
            inputs["key"] = self.write(root, "pilot-key", key)
            report = reconcile(inputs, "synthetic_fixture")
        self.assertEqual(
            set(report["by_packet_group_and_reference"]),
            {
                "complete",
                "missing",
                "misleading",
            },
        )
        for row in report["by_reference"].values():
            self.assertEqual(row["follow_up"]["disputed_items"], 0)
            self.assertEqual(row["follow_up"]["resolved"]["ratings"], 0)

    def test_reconcile_rejects_unhashable_variant_in_custodian_key_with_value_error(self):
        with TemporaryDirectory() as root:
            inputs = self.custody_inputs(root)
            key = json.loads(inputs["key"][0].read_bytes())
            key["a"]["variant"] = ["actor"]
            inputs["key"] = self.write(root, "unhashable-variant-key", key)
            with self.assertRaisesRegex(ValueError, "recognized set of packet groups"):
                reconcile(inputs, "synthetic_fixture")

