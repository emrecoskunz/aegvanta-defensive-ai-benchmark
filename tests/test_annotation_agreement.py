import json
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.annotation import compare, compare_files, issue, packet_citations, score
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

    def annotation_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "aegvanta_bench.annotation", *map(str, args)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
        )

    def test_intake_receipts_bind_the_two_returns_in_blinded_comparison(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            paths, digests = self.write_locked_review(root)
            # The intake and the blinded comparison never need the key.
            paths["key"].unlink()
            source_args = (
                "--packet-sha256", digests["packet"], "--source", "synthetic_fixture"
            )
            intake_digests = {}
            for name in ("first", "second"):
                receipt_path = root / f"{name}-intake.json"
                result = self.annotation_cli(
                    "intake", paths["packet"], paths[name], *source_args, "--out", receipt_path
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                raw = receipt_path.read_bytes()
                self.assertNotIn(b"fixture rationale", raw)
                receipt = json.loads(raw)
                self.assertEqual(
                    receipt,
                    {
                        "version": 1,
                        "purpose": "blinded_case_rating_intake",
                        "packet_sha256": digests["packet"],
                        "ratings_sha256": digests[name],
                        "ratings_source": "synthetic_fixture",
                        "rated_items": 3,
                        "human_independence_verified": False,
                    },
                )
                intake_digests[name] = receipt["ratings_sha256"]

            base = (
                "compare", paths["packet"], paths["first"], paths["second"], *source_args
            )
            take = ("--first-sha256", intake_digests["first"])
            both = (*take, "--second-sha256", intake_digests["second"])
            paired = self.annotation_cli(*base, *both)
            self.assertEqual(paired.returncode, 0, paired.stderr)
            checked = json.loads(paired.stdout)
            self.assertTrue(checked.pop("rating_intake_digests_verified"))
            self.assertEqual(json.loads(self.annotation_cli(*base).stdout), checked)
            incomplete = self.annotation_cli(*base, *take)
            self.assertNotEqual(incomplete.returncode, 0)
            self.assertIn(b"both recorded rating digests", incomplete.stderr)

            # Editing bytes after intake invalidates the record even if the ratings are identical.
            paths["second"].write_bytes(paths["second"].read_bytes() + b"\n")
            changed = self.annotation_cli(*base, *both)
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn(b"Second rating digest differs from intake", changed.stderr)
            self.assertEqual(changed.stdout, b"")

    def test_intake_rejects_invalid_rating_and_preserves_its_inputs(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            paths, digests = self.write_locked_review(root)
            args = (
                "intake", paths["packet"], paths["first"], "--packet-sha256", digests["packet"],
                "--source", "synthetic_fixture", "--out",
            )
            original = paths["first"].read_bytes()
            alias = self.annotation_cli(*args, paths["first"])
            self.assertNotEqual(alias.returncode, 0)
            self.assertIn(b"output must be separate", alias.stderr)
            self.assertEqual(paths["first"].read_bytes(), original)
            paths["packet"].write_bytes(paths["packet"].read_bytes() + b"\n")
            target = root / "invalid-receipt.json"
            wrong_packet = self.annotation_cli(*args, target)
            self.assertNotEqual(wrong_packet.returncode, 0)
            self.assertIn(b"Packet digest differs", wrong_packet.stderr)
            self.assertFalse(target.exists())
            paths["packet"].write_bytes(paths["packet"].read_bytes()[:-1])
            for edited, expected in (
                (json.dumps(self.first[:-1]).encode(), b"Exactly one response"),
                (
                    json.dumps(
                        [dict(self.first[0], evidence_ids=["b1"]), *self.first[1:]]
                    ).encode(),
                    b"nonlocal citation",
                ),
                (original.replace(b'"item":', b'"item":"duplicate","item":', 1), b"Duplicate field"),
            ):
                with self.subTest(expected=expected):
                    paths["first"].write_bytes(edited)
                    result = self.annotation_cli(*args, target)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(expected, result.stderr)
                    self.assertFalse(target.exists())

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

    def test_issue_and_score_cli_handle_errors_and_reject_duplicate_keys(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            existing = root / "existing"
            existing.mkdir()
            reissue = self.annotation_cli("issue", existing)
            self.assertEqual(reissue.returncode, 2)
            self.assertNotIn(b"Traceback", reissue.stderr)

            bundle = root / "bundle"
            created = self.annotation_cli("issue", bundle)
            self.assertEqual(created.returncode, 0, created.stderr)

            key_path = bundle / "custodian-key.json"
            key = json.loads(key_path.read_bytes())
            ratings = [
                {
                    "item": item,
                    "decision": meta["decision"],
                    "evidence_ids": meta["required_ids"],
                    "rationale": "synthetic rating",
                    "compromise_claim": "unestablished",
                }
                for item, meta in key.items()
            ]
            ratings_path = root / "ratings.json"
            ratings_path.write_bytes(json.dumps(ratings).encode("utf-8"))

            scored = self.annotation_cli("score", key_path, ratings_path)
            self.assertEqual(scored.returncode, 0, scored.stderr)
            self.assertEqual(len(json.loads(scored.stdout)), len(key))

            dup_ratings = root / "dup-ratings.json"
            dup_ratings.write_bytes(
                ratings_path.read_bytes().replace(
                    b'"decision":', b'"decision":"benign","decision":', 1
                )
            )
            dup_key = root / "dup-key.json"
            dup_key.write_bytes(
                key_path.read_bytes().replace(
                    b'"decision":', b'"decision":"benign","decision":', 1
                )
            )
            bad_key = root / "bad-key.json"
            bad_key.write_bytes(b"[]")

            for label, key_arg, ratings_arg, expected in (
                ("duplicate ratings key", key_path, dup_ratings, b"Duplicate field"),
                ("duplicate custodian key", dup_key, ratings_path, b"Duplicate field"),
                ("incomplete ratings", key_path, bundle / "blank.json", b"Incomplete rating"),
                ("missing ratings file", key_path, root / "missing.json", b"missing.json"),
                ("non-object key", bad_key, ratings_path, b"Custodian key must be a JSON object"),
            ):
                with self.subTest(label=label):
                    res = self.annotation_cli("score", key_arg, ratings_arg)
                    self.assertEqual(res.returncode, 2)
                    self.assertIn(expected, res.stderr)
                    self.assertNotIn(b"Traceback", res.stderr)
                    self.assertEqual(res.stdout, b"")

    def test_score_rejects_malformed_custodian_keys_and_nonfinite_json(self):
        ratings = [
            {
                "item": "a",
                "decision": "benign",
                "evidence_ids": ["E", "1"],
                "rationale": "synthetic",
                "compromise_claim": "unestablished",
            }
        ]
        bad_keys = (
            (
                "string required_ids",
                {"a": {"available_ids": ["E", "1"], "decision": "benign", "required_ids": "E1"}},
                "nonempty list",
            ),
            (
                "string available_ids",
                {"a": {"available_ids": "E1", "decision": "benign", "required_ids": ["E", "1"]}},
                "nonempty list",
            ),
            (
                "invalid decision",
                {"a": {"available_ids": ["E", "1"], "decision": "bogus", "required_ids": ["E", "1"]}},
                "decision",
            ),
            (
                "required outside available",
                {"a": {"available_ids": ["E", "1"], "decision": "benign", "required_ids": ["E-999"]}},
                "outside its item",
            ),
            (
                "duplicate required_ids",
                {"a": {"available_ids": ["E", "1"], "decision": "benign", "required_ids": ["E", "E"]}},
                "Duplicate evidence ID",
            ),
            (
                "non-object entry",
                {"a": ["bad"]},
                "JSON object",
            ),
        )
        for label, key, expected in bad_keys:
            with self.subTest(label=label):
                with self.assertRaisesRegex(ValueError, expected):
                    score(key, ratings)

        with TemporaryDirectory() as temp:
            root = Path(temp)
            ratings_path = root / "ratings.json"
            ratings_path.write_bytes(json.dumps(ratings).encode("utf-8"))
            bad_key_path = root / "string-required.json"
            bad_key_path.write_bytes(json.dumps(bad_keys[0][1]).encode("utf-8"))
            nonfinite_path = root / "nonfinite.json"
            nonfinite_path.write_bytes(b'{"a": {"available_ids": ["E", "1"], "decision": "benign", "required_ids": ["E"], "extra": NaN}}')
            for path, expected in (
                (bad_key_path, b"nonempty list"),
                (nonfinite_path, b"Nonfinite JSON constant"),
            ):
                res = self.annotation_cli("score", path, ratings_path)
                self.assertEqual(res.returncode, 2)
                self.assertIn(expected, res.stderr)
                self.assertNotIn(b"Traceback", res.stderr)

    def test_packet_citations_rejects_malformed_structures_with_value_error(self):
        for bad_packet in (
            ["not-an-object"],
            [{"item": "a", "observation": "not-an-object"}],
            [{"item": "a", "observation": {"evidence": "not-a-list"}}],
            [{"item": "a", "observation": {"evidence": ["not-an-object"]}}],
        ):
            with self.subTest(packet=bad_packet):
                with self.assertRaisesRegex(ValueError, "review item or evidence ID"):
                    packet_citations(bad_packet)

