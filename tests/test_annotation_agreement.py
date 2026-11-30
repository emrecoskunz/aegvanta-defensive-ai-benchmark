import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from aegvanta_bench.annotation import compare, compare_files, issue


class AnnotationAgreementTests(unittest.TestCase):
    def setUp(self):
        self.packet = [
            {"item": item, "observation": {"evidence": [{"id": ref} for ref in ids]}}
            for item, ids in (("a", ("a1", "a2")), ("b", ("b1",)), ("c", ("c1",)))
        ]
        self.first = [
            dict(
                item=item,
                decision=decision,
                evidence_ids=ids,
                compromise_claim="unestablished",
                rationale="fixture rationale",
            )
            for item, decision, ids in (
                ("a", "benign", ["a1", "a2"]),
                ("b", "escalation_required", ["b1"]),
                ("c", "benign", ["c1"]),
            )
        ]
        self.second = [
            dict(
                self.first[2],
                decision="escalation_required",
                compromise_claim="supported",
            ),
            dict(self.first[0], evidence_ids=["a2", "a1"]),
            self.first[1].copy(),
        ]

    def test_paired_comparison_aligns_items_and_preserves_marginals(self):
        report = compare(self.packet, self.first, self.second)
        self.assertEqual(report["item_count"], 3)
        self.assertEqual(report["decision"]["cohen_kappa"], 0.4)
        self.assertEqual(report["decision"]["agreement_count"], 2)
        self.assertEqual(
            report["decision"]["cross_tabulation"]["benign"]["escalation_required"], 1
        )
        self.assertEqual(report["compromise_claim"]["cohen_kappa"], 0.0)
        self.assertEqual(report["exact_citation_set"]["agreement_count"], 3)
        self.assertEqual(
            report["disagreements"],
            [{"item": "c", "fields": ["decision", "compromise_claim"]}],
        )
        self.assertNotIn("fixture rationale", json.dumps(report))

    def test_citation_difference_and_undefined_kappa(self):
        self.second = [row.copy() for row in self.first]
        self.second[0]["evidence_ids"] = ["a1"]
        report = compare(self.packet, self.first, self.second)
        self.assertIsNone(report["compromise_claim"]["cohen_kappa"])
        self.assertEqual(report["compromise_claim"]["agreement_rate"], 1.0)
        self.assertEqual(report["exact_citation_set"]["agreement_count"], 2)
        self.assertEqual(
            report["disagreements"], [{"item": "a", "fields": ["evidence_ids"]}]
        )

    def test_minimum_shape_and_assignment_checks(self):
        for rows in (
            self.first[:-1],
            [self.first[0], self.first[0], self.first[2]],
            [dict(self.first[0], evidence_ids=["b1"]), *self.first[1:]],
            [dict(self.first[0], rationale=" "), *self.first[1:]],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                compare(self.packet, self.first, rows)
        with self.assertRaises(ValueError):
            compare([], [], [])

    def test_file_audit_rejects_modified_packet_and_ambiguous_ratings(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            packet, first, second = (root / name for name in ("packet", "a", "b"))
            for path, data in zip(
                (packet, first, second), (self.packet, self.first, self.second)
            ):
                path.write_bytes(json.dumps(data).encode("utf-8"))
            digest = sha256(packet.read_bytes()).hexdigest()
            report = compare_files(packet, first, second, digest, "synthetic_fixture")
            self.assertEqual(report["review_source"], "synthetic_fixture")
            self.assertFalse(report["human_independence_verified"])
            self.assertEqual(
                report["sha256"]["first_rating"], sha256(first.read_bytes()).hexdigest()
            )
            with self.assertRaisesRegex(ValueError, "recorded digest"):
                compare_files(packet, first, second, "0" * 64, "synthetic_fixture")
            with self.assertRaisesRegex(ValueError, "separate rating files"):
                compare_files(packet, first, first, digest, "synthetic_fixture")
            second.write_bytes(
                second.read_bytes().replace(b'"item":', b'"item":"extra","item":', 1)
            )
            with self.assertRaisesRegex(ValueError, "Duplicate field"):
                compare_files(packet, first, second, digest, "synthetic_fixture")

    def test_issued_packet_can_be_compared_without_answer_key(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "review"
            issue(root)
            packet = json.loads((root / "packet.json").read_bytes())
            rows = [
                dict(
                    item=row["item"],
                    decision="insufficient_evidence",
                    evidence_ids=[row["observation"]["evidence"][0]["id"]],
                    compromise_claim="unestablished",
                    rationale="fixture only",
                )
                for row in packet
            ]
            self.assertEqual(
                compare(packet, rows, list(reversed(rows)))["item_count"], 24
            )
