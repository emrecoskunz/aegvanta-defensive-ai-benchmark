import json
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.__main__ import write_json
from experiments.claim_review import comparison, intake, issue, prepare
from experiments.offline_transcripts import fixture_transcript, make_plan


class ClaimReviewTests(unittest.TestCase):
    def setUp(self):
        self.plan = make_plan(
            "synthetic_fixture", "blind", "openai", "fixture-only", "grounded", 2
        )
        self.transcript = fixture_transcript(self.plan)

    def test_review_retains_all_slots_and_masks_unknown_citations(self):
        records = self.transcript["records"]
        records[0].update(status="failed", output=None)
        records[1]["output"] = "broken json"
        records[2]["output"] = records[2]["output"].replace(
            json.loads(records[2]["output"])["claims"][0]["evidence_ids"][0],
            "E-ffffffffffffffff",
        )
        packet, custody = prepare(self.plan, self.transcript, 1)
        self.assertEqual(
            custody["counts"],
            {
                "planned": 72,
                "failed": 1,
                "invalid_prediction": 1,
                "valid_prediction": 70,
            },
        )
        self.assertEqual(len(packet["items"]), 140)
        self.assertEqual(len(packet["observations"]), 70)
        self.assertEqual(len(prepare(self.plan, self.transcript, 2)[0]["items"]), 144)
        packet_text = json.dumps(packet)
        for hidden in (
            "provider",
            "confidence",
            "decision",
            "machine_supported",
            "unverified_handoff",
            "E-ffffffffffffffff",
            records[2]["case_id"],
        ):
            self.assertNotIn(hidden, packet_text)
        missing = []
        for row in packet["items"]:
            local = {
                record["id"]
                for record in packet["observations"][row["observation"]]["evidence"]
            }
            if not set(row["citations"]) <= local:
                missing.append(row["item"])
        self.assertEqual(len(missing), 2)
        self.assertTrue(
            all(
                not custody["references"][item]["citations_resolved"]
                for item in missing
            )
        )

    def _issue(self, root):
        issue(self.plan, self.transcript, 1, root)
        packet, custodian, first, second = (
            root / name
            for name in ("packet.json", "custodian.json", "A.json", "B.json")
        )
        args = (
            packet,
            custodian,
            first,
            second,
            sha256(packet.read_bytes()).hexdigest(),
            sha256(custodian.read_bytes()).hexdigest(),
            "synthetic_fixture",
        )
        return args

    def test_agreement_distinguishes_valid_citation_from_support(self):
        with TemporaryDirectory() as tmp:
            packet, _, first, second, *_ = args = self._issue(Path(tmp) / "packet")
            items = json.loads(packet.read_bytes())["items"]
            ratings = [
                {
                    "item": item["item"],
                    "judgment": "unestablished"
                    if item["predicate"] == "confirmed_compromise"
                    else "supported",
                    "rationale": "private test rationale",
                }
                for item in items
            ]
            first.write_text(json.dumps(ratings), encoding="utf-8")
            changed = next(row for row in ratings if row["judgment"] == "unestablished")
            changed["judgment"] = "supported"
            second.write_text(json.dumps(list(reversed(ratings))), encoding="utf-8")
            report = comparison(*args)
            self.assertEqual(
                (report["claim_count"], report["all_citations_resolve_count"]),
                (144, 144),
            )
            self.assertEqual(report["claim_families"], 24)
            self.assertEqual(report["reviewer_agreement"]["agreement_count"], 143)
            first_counts = report["machine_comparisons"]["first"]["cross_tabulation"]
            self.assertEqual(first_counts["unsupported"]["unsupported"], 72)
            self.assertEqual(
                report["machine_comparisons"]["second"]["agreement_count"], 143
            )
            self.assertEqual(
                report["disagreements"],
                [{"item": changed["item"], "predicate": "confirmed_compromise"}],
            )
            self.assertNotIn("private test rationale", json.dumps(report))
            self.assertFalse(report["human_independence_verified"])
            self.assertEqual(report["transcript_source"], "synthetic_fixture")
            second.write_text(json.dumps(ratings[:-1]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "one semantic rating"):
                comparison(*args)
            first.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Custodian digest"):
                comparison(*args[:5], "0" * 64, args[6])
            with self.assertRaisesRegex(ValueError, "Packet digest"):
                comparison(*args[:4], "0" * 64, *args[5:])

    def test_semantic_packet_issue_retries_after_custodian_write_failure(self):
        def write(path, data):
            if path.name == "custodian.json":
                raise OSError("test custodian write failure")
            write_json(path, data)

        with TemporaryDirectory() as temp:
            parent = Path(temp)
            root = parent / "review"
            with patch("experiments.claim_review.write_json", write):
                with self.assertRaisesRegex(OSError, "custodian write failure"):
                    self._issue(root)
            self.assertEqual(list(parent.iterdir()), [])
            packet, key, *_ = self._issue(root)
            custody = json.loads(key.read_bytes())
            self.assertEqual(
                custody["packet_file_sha256"], sha256(packet.read_bytes()).hexdigest()
            )

    def test_entirely_failed_trial_remains_reportable(self):
        for row in self.transcript["records"]:
            row.update(status="failed", output=None)
        with TemporaryDirectory() as tmp:
            _, _, first, second, *_ = args = self._issue(Path(tmp) / "packet")
            first.write_text("[]", encoding="utf-8")
            second.write_text("[]", encoding="utf-8")
            result = comparison(*args)
            self.assertEqual(result["response_counts"]["failed"], 72)
            self.assertEqual(result["claim_count"], 0)
            self.assertIsNone(result["reviewer_agreement"])
            self.assertIsNone(result["machine_comparisons"])

    def test_intake_binds_each_review_before_opening_a_comparison(self):
        with TemporaryDirectory() as tmp:
            packet, _, first, second, packet_sha, _, source = args = self._issue(
                Path(tmp) / "packet"
            )
            items = json.loads(packet.read_bytes())["items"]
            ratings = [
                {
                    "item": item["item"],
                    "judgment": "supported",
                    "rationale": "Private draft",
                }
                for item in items
            ]
            first.write_text(json.dumps(ratings), encoding="utf-8")
            first_receipt = intake(packet, first, packet_sha, source)
            self.assertFalse(second.exists())
            self.assertEqual(first_receipt["rated_claims"], len(items))
            self.assertFalse(first_receipt["human_independence_verified"])
            self.assertNotIn("Private draft", json.dumps(first_receipt))
            second.write_text(json.dumps(ratings[:-1]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "one semantic rating"):
                intake(packet, second, packet_sha, source)
            second.write_text(json.dumps(ratings), encoding="utf-8")
            second_receipt = intake(packet, second, packet_sha, source)
            pins = {
                "first_sha256": first_receipt["ratings_sha256"],
                "second_sha256": second_receipt["ratings_sha256"],
            }
            verified = comparison(*args, **pins)
            self.assertTrue(verified["rating_file_commitments_checked"])
            self.assertFalse(verified["human_independence_verified"])
            self.assertNotIn("rating_file_commitments_checked", comparison(*args))
            with self.assertRaisesRegex(ValueError, "both recorded rating digests"):
                comparison(*args, first_sha256=pins["first_sha256"])
            ratings[0]["rationale"] = "Changed after intake"
            second.write_text(json.dumps(ratings), encoding="utf-8")
            with self.assertRaisesRegex(
                ValueError, "Second rating digest differs from intake"
            ):
                comparison(*args, **pins)

    def test_source_cli_from_plan_to_blinded_report(self):
        def cli(module, *args):
            result = subprocess.run(
                [sys.executable, "-m", "experiments." + module, *map(str, args)],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan, transcript, score = (
                root / name for name in ("plan.json", "transcript.json", "score.json")
            )
            cli(
                "offline_transcripts",
                "plan",
                "--source-kind",
                "synthetic_fixture",
                "--capture-id",
                "ci",
                "--provider",
                "anthropic",
                "--model",
                "fixture-only",
                "--condition",
                "grounded",
                "--out",
                plan,
            )
            cli("offline_transcripts", "fixture", "--plan", plan, "--out", transcript)
            cli(
                "offline_transcripts",
                "score",
                "--plan",
                plan,
                "--transcript",
                transcript,
                "--out",
                score,
            )
            private = root / "private"
            cli(
                "claim_review",
                "issue",
                "--plan",
                plan,
                "--transcript",
                transcript,
                "--trial",
                1,
                "--private-directory",
                private,
            )
            packet, custody = (
                private / name for name in ("packet.json", "custodian.json")
            )
            ratings = [
                {
                    "item": item["item"],
                    "judgment": "supported"
                    if item["predicate"] == "successful_logon"
                    else "unestablished",
                    "rationale": "Scripted CLI fixture",
                }
                for item in json.loads(packet.read_bytes())["items"]
            ]
            first, second, report = (
                private / name for name in ("first.json", "second.json", "report.json")
            )
            for path in (first, second):
                path.write_text(json.dumps(ratings), encoding="utf-8")
            cli(
                "claim_review",
                "compare",
                "--packet",
                packet,
                "--custodian",
                custody,
                "--packet-sha256",
                sha256(packet.read_bytes()).hexdigest(),
                "--custodian-sha256",
                sha256(custody.read_bytes()).hexdigest(),
                "--first",
                first,
                "--second",
                second,
                "--source",
                "synthetic_fixture",
                "--out",
                report,
            )
            result = json.loads(report.read_bytes())
            self.assertEqual(result["claim_count"], 144)
            self.assertEqual(result["reviewer_agreement"]["agreement_count"], 144)
            self.assertEqual(result["ratings_source"], "synthetic_fixture")
            self.assertFalse(result["human_independence_verified"])
            self.assertEqual(json.loads(score.read_bytes())["metrics"]["cases"], 72)

    def test_compare_rejects_non_object_custodian_references_cleanly(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet, custodian, first, second, out = (
                root / name
                for name in ("packet.json", "custodian.json", "first.json", "second.json", "out.json")
            )
            packet.write_text(
                json.dumps({"version": 1, "observations": {}, "items": []}),
                encoding="utf-8",
            )
            packet_sha = sha256(packet.read_bytes()).hexdigest()
            custodian.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "partition": "pilot/development",
                        "packet_file_sha256": packet_sha,
                        "references": [],
                    }
                ),
                encoding="utf-8",
            )
            custodian_sha = sha256(custodian.read_bytes()).hexdigest()
            first.write_text("[]", encoding="utf-8")
            second.write_text("[]", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "Packet and custodian items"):
                comparison(
                    packet,
                    custodian,
                    first,
                    second,
                    packet_sha,
                    custodian_sha,
                    "synthetic_fixture",
                )

            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.claim_review",
                    "compare",
                    "--packet",
                    str(packet),
                    "--custodian",
                    str(custodian),
                    "--first",
                    str(first),
                    "--second",
                    str(second),
                    "--packet-sha256",
                    packet_sha,
                    "--custodian-sha256",
                    custodian_sha,
                    "--source",
                    "synthetic_fixture",
                    "--out",
                    str(out),
                ],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("Packet and custodian items do not match", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(out.exists())

    def test_intake_and_compare_reject_malformed_packet_items_and_custodian_entries(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ratings = root / "ratings.json"
            ratings.write_text("[]", encoding="utf-8")

            for payload, message in (
                ([], "v1 claim review packet"),
                ({"version": 1}, "items list"),
                ({"version": 1, "items": [{"item": "", "predicate": "successful_logon"}]}, "ID and predicate"),
                ({"version": 1, "items": [{"item": ["c1"], "predicate": "successful_logon"}]}, "ID and predicate"),
            ):
                bad_packet = root / "bad_packet.json"
                raw = json.dumps(payload).encode("utf-8")
                bad_packet.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, message):
                    intake(bad_packet, ratings, sha256(raw).hexdigest(), "synthetic_fixture")

            packet = root / "packet.json"
            packet_raw = json.dumps(
                {"version": 1, "observations": {}, "items": [{"item": "c1", "predicate": "successful_logon"}]}
            ).encode("utf-8")
            packet.write_bytes(packet_raw)
            packet_sha = sha256(packet_raw).hexdigest()
            ratings.write_text(
                json.dumps([{"item": "c1", "judgment": "supported", "rationale": "ok"}]),
                encoding="utf-8",
            )
            second = root / "second.json"
            second.write_bytes(ratings.read_bytes())

            for bad_custody, message in (
                (
                    {
                        "version": 1,
                        "partition": "pilot/development",
                        "packet_file_sha256": packet_sha,
                        "counts": {},
                        "trial": 1,
                        "plan_sha256": "0" * 64,
                        "transcript_sha256": "0" * 64,
                        "transcript_source": "synthetic_fixture",
                        "references": {"c1": ["not-a-dict"]},
                    },
                    "Invalid custodian reference entry",
                ),
                (
                    {
                        "version": 1,
                        "partition": "pilot/development",
                        "packet_file_sha256": packet_sha,
                        "references": {
                            "c1": {
                                "family": "F-1",
                                "citations_resolved": True,
                                "machine_supported": True,
                            }
                        },
                    },
                    "Custodian record missing",
                ),
            ):
                custodian = root / "custodian.json"
                custodian_raw = json.dumps(bad_custody).encode("utf-8")
                custodian.write_bytes(custodian_raw)
                custodian_sha = sha256(custodian_raw).hexdigest()
                with self.assertRaisesRegex(ValueError, message):
                    comparison(
                        packet,
                        custodian,
                        ratings,
                        second,
                        packet_sha,
                        custodian_sha,
                        "synthetic_fixture",
                    )

