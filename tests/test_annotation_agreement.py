import json
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.annotation import compare, compare_files, issue
from experiments.case_review_receipt import review_receipt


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

    def test_packet_issue_retries_after_key_write_failure(self):
        original = Path.write_text

        def write(path, *args, **kwargs):
            if path.name == "custodian-key.json":
                raise OSError("test key write failure")
            return original(path, *args, **kwargs)

        with TemporaryDirectory() as temp:
            parent = Path(temp)
            root = parent / "review"
            with patch.object(Path, "write_text", write):
                with self.assertRaisesRegex(OSError, "key write failure"):
                    issue(root)
            self.assertEqual(list(parent.iterdir()), [])
            issue(root)
            self.assertEqual(
                {file.name for file in root.iterdir()},
                {"packet.json", "blank.json", "custodian-key.json"},
            )

    def test_issuance_retries_only_transient_windows_rename_errors(self):
        rename = Path.rename
        for scenario, winerror, transient, expected_attempts in (
            ("sharing violation", 32, True, 2),
            ("access denied during rename", 5, True, 2),
            ("permanent access denied", 5, False, 5),
            ("other permission error", None, False, 1),
        ):
            with self.subTest(scenario=scenario), TemporaryDirectory() as temp:
                parent = Path(temp)
                root = parent / "review"
                attempts = 0

                def rename_or_fail(path, target):
                    nonlocal attempts
                    attempts += 1
                    if transient and attempts > 1:
                        return rename(path, target)
                    error = PermissionError("test directory rename failure")
                    error.winerror = winerror
                    raise error

                with patch.object(Path, "rename", rename_or_fail):
                    if transient:
                        issue(root)
                    else:
                        with self.assertRaisesRegex(PermissionError, "rename failure"):
                            issue(root)
                self.assertEqual(attempts, expected_attempts)
                self.assertEqual(list(parent.iterdir()), [root] if transient else [])
                if transient:
                    self.assertTrue((root / "custodian-key.json").is_file())

    def write_locked_review(self, root):
        key = {}
        for packet, rating in zip(self.packet, self.first):
            key[packet["item"]] = {
                "decision": rating["decision"],
                "required_ids": rating["evidence_ids"],
                "available_ids": [ref["id"] for ref in packet["observation"]["evidence"]],
            }
        documents = dict(packet=self.packet, key=key, first=self.first, second=self.second)
        paths = {name: root / f"{name}.json" for name in documents}
        digests = {}
        for name, document in documents.items():
            raw = json.dumps(document).encode()
            paths[name].write_bytes(raw)
            digests[name] = sha256(raw).hexdigest()
        return paths, digests

    def test_locked_case_review_receipt_cli_preserves_both_outcomes(self):
        with TemporaryDirectory() as temp:
            paths, digests = self.write_locked_review(Path(temp))
            result = subprocess.run(
                [
                    sys.executable, "-m", "experiments.case_review_receipt",
                    *map(str, paths.values()),
                    *(part for name, value in digests.items() for part in (f"--{name}-sha256", value)),
                    "--source", "synthetic_fixture",
                ],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                check=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["sha256"], digests)
            self.assertEqual(report["review_source"], "synthetic_fixture")
            self.assertFalse(report["human_independence_verified"])
            self.assertEqual(report["agreement"], compare(self.packet, self.first, self.second))
            scores = report["reference_comparisons"]
            self.assertTrue(all(row["decision_agreement"] for row in scores["first"]))
            self.assertFalse(scores["second"][0]["decision_agreement"])
            self.assertFalse(scores["second"][0]["semantic_agreement"])
            self.assertNotIn(b"fixture rationale", result.stdout)

    def test_locked_case_review_rejects_ambiguous_or_unpaired_sources(self):
        with TemporaryDirectory() as temp:
            paths, digests = self.write_locked_review(Path(temp))
            for source in ("key", "first"):
                original = paths[source].read_bytes()
                modified = original.replace(
                    b'"decision":', b'"decision":"escalation_required","decision":', 1
                )
                paths[source].write_bytes(modified)
                with self.subTest(source=source, original_digest=True):
                    with self.assertRaisesRegex(ValueError, "differs from the recorded digest"):
                        review_receipt(paths, digests, "synthetic_fixture")
                with self.subTest(source=source, original_digest=False):
                    updated = {**digests, source: sha256(modified).hexdigest()}
                    with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                        review_receipt(paths, updated, "synthetic_fixture")
                paths[source].write_bytes(original)
            key = json.loads(paths["key"].read_bytes())
            key["a"]["required_ids"] = ["b1"]
            modified = json.dumps(key).encode()
            paths["key"].write_bytes(modified)
            updated = {**digests, "key": sha256(modified).hexdigest()}
            with self.assertRaisesRegex(ValueError, "outside its item"):
                review_receipt(paths, updated, "synthetic_fixture")
            with self.assertRaisesRegex(ValueError, "separate rating files"):
                review_receipt({**paths, "second": paths["first"]}, updated, "synthetic_fixture")
