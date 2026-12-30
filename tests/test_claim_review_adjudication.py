import json
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from aegvanta_bench.__main__ import write_json
from experiments.claim_review import issue as issue_original
from experiments.claim_review import ratings_for
from experiments.claim_review_adjudication import issue, seal
from experiments.offline_transcripts import fixture_transcript, make_plan


class ClaimAdjudicationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.issued = self.root / "adjudication"
        plan = make_plan("synthetic_fixture", "review", "openai", "fixture-only", "grounded", 1)
        original = self.root / "original"
        issue_original(plan, fixture_transcript(plan), 1, original)
        self.packet = original / "packet.json"
        self.original = json.loads(self.packet.read_bytes())
        first, second = [], []
        self.disputed = {}
        for item in self.original["items"]:
            alias = item["item"]
            first.append(
                {"item": alias, "judgment": "supported", "rationale": "synthetic private first"}
            )
            changed = (
                item["observation"] not in self.disputed and len(self.disputed) < 4
            )
            if changed:
                self.disputed[item["observation"]] = item
            second.append(
                {**first[-1], "judgment": "contradicted" if changed else "supported",
                 "rationale": "synthetic private second"}
            )
        self.first = self.root / "first.json"
        self.second = self.root / "second.json"
        self.third = self.root / "third.json"
        for path, rows in ((self.first, first), (self.second, second)):
            write_json(path, rows)
        self.inputs = {
            name: (path, sha256(path.read_bytes()).hexdigest())
            for name, path in (("packet", self.packet), ("first", self.first), ("second", self.second))
        }
        self.third_rows = [
            {"item": item["item"], "judgment": label, "rationale": "synthetic private third"}
            for item, label in zip(
                self.disputed.values(), ("supported", "contradicted", "unestablished", "unresolved")
            )
        ]
        self.third.write_text(json.dumps(self.third_rows), encoding="utf-8")

    def locked_return(self):
        return self.third, sha256(self.third.read_bytes()).hexdigest()

    def test_cli_roundtrip_preserves_original_agreement_and_blinding(self):
        args = [
            sys.executable, "-m", "experiments.claim_review_adjudication"
        ]
        share = [
            argument
            for name, (path, pin) in self.inputs.items()
            for argument in (f"--{name}", str(path), pin)
        ] + ["--private-directory", str(self.issued)]
        issue_run = subprocess.run(
            [*args, "issue", *share], check=True, capture_output=True, text=True
        )
        reviewer = self.issued / "reviewer"
        issued = json.loads((reviewer / "packet.json").read_bytes())
        self.assertEqual(issued["items"], list(self.disputed.values()))
        self.assertEqual(set(issued["observations"]), set(self.disputed))
        self.assertEqual(
            {path.name for path in reviewer.iterdir()}, {"packet.json", "review.html", "blank.json"}
        )
        for path in reviewer.iterdir():
            for hidden in (b"synthetic private first", b"synthetic private second", b"original_sha256"):
                self.assertNotIn(hidden, path.read_bytes())
        self.assertIn(b'"unresolved"', (reviewer / "review.html").read_bytes())
        output = self.root / "receipt.json"
        subprocess.run(
            [*args, "seal", *share, "--issue-sha256", issue_run.stdout.strip(),
             "--ratings", *map(str, self.locked_return()), "--source", "synthetic_fixture",
             "--out", str(output)],
            check=True, capture_output=True,
        )
        report = json.loads(output.read_bytes())
        self.assertEqual(report["disputed_claims"], 4)
        self.assertEqual(report["initial_agreement"]["agreement_count"], len(self.original["items"]) - 4)
        self.assertEqual(set(report["outcomes"].values()), {1})
        self.assertFalse(report["human_independence_verified"])
        self.assertNotIn(b"synthetic private", output.read_bytes())
        for path, original_sha in self.inputs.values():
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), original_sha)

    def test_rejects_incomplete_duplicate_and_ordinary_unresolved_returns(self):
        pin = issue(self.inputs, self.issued)
        for rows in (self.third_rows[:-1], [self.third_rows[0], *self.third_rows[:3]]):
            self.third.write_text(json.dumps(rows), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "semantic rating"):
                seal(self.inputs, self.issued, pin, self.locked_return(), "synthetic_fixture")
        row = self.third_rows[-1]
        with self.assertRaisesRegex(ValueError, "judgment"):
            ratings_for([row], {row["item"]: "confirmed_compromise"})

    def test_rejects_changed_form_even_with_a_recalculated_receipt(self):
        pin = issue(self.inputs, self.issued)
        form = self.issued / "reviewer" / "review.html"
        form.write_bytes(form.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "locked receipt"):
            seal(self.inputs, self.issued, pin, self.locked_return(), "synthetic_fixture")
        receipt = self.issued / "custody" / "issue-receipt.json"
        material = json.loads(receipt.read_bytes())
        material["reviewer_file_sha256"]["review.html"] = sha256(form.read_bytes()).hexdigest()
        receipt.write_text(json.dumps(material), encoding="utf-8")
        repinned = sha256(receipt.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "rebuilt disputed subset"):
            seal(self.inputs, self.issued, repinned, self.locked_return(), "synthetic_fixture")

    def test_rejects_shared_return_and_invalid_blinded_observations(self):
        changed = dict(self.inputs, second=self.inputs["first"])
        with self.assertRaisesRegex(ValueError, "separate initial rating"):
            issue(changed, self.issued)
        self.assertFalse(self.issued.exists())
        first_event = next(iter(self.original["observations"].values()))["evidence"][0]
        first_event["reviewer_note"] = "synthetic unexpected context"
        self.packet.write_text(json.dumps(self.original), encoding="utf-8")
        changed = dict(self.inputs, packet=(self.packet, sha256(self.packet.read_bytes()).hexdigest()))
        with self.assertRaisesRegex(ValueError, "Invalid .* fields"):
            issue(changed, self.issued)
        self.assertFalse(self.issued.exists())
        first_event.pop("reviewer_note", None)
        wazuh_event = next(
            event
            for observation in self.original["observations"].values()
            for event in observation["evidence"]
            if event["source"] == "wazuh"
        )
        wazuh_event.pop("decoder", None)
        wazuh_event.pop("agent", None)
        for bad_data in ([], {}):
            wazuh_event["data"] = bad_data
            self.packet.write_text(json.dumps(self.original), encoding="utf-8")
            changed = dict(
                self.inputs,
                packet=(self.packet, sha256(self.packet.read_bytes()).hexdigest()),
            )
            with self.subTest(bad_data=bad_data), self.assertRaisesRegex(
                ValueError, "Invalid Wazuh evidence data fields"
            ):
                issue(changed, self.issued)
            self.assertFalse(self.issued.exists())

    def test_empty_original_has_no_agreement_denominator(self):
        for path, contents in zip(
            (self.packet, self.first, self.second, self.third),
            ({"version": 1, "observations": {}, "items": []}, [], [], []),
        ):
            path.write_text(json.dumps(contents), encoding="utf-8")
        inputs = {
            name: (path, sha256(path.read_bytes()).hexdigest())
            for name, (path, _) in self.inputs.items()
        }
        receipt = issue(inputs, self.issued)
        report = seal(inputs, self.issued, receipt, self.locked_return(), "synthetic_fixture")
        self.assertIsNone(report["initial_agreement"])
        self.assertEqual(report["disputed_claims"], 0)
        self.assertEqual(report["dispositions"], [])

    def test_different_rationales_without_rating_disagreement_need_no_third_review(self):
        first = json.loads(self.first.read_bytes())
        self.second.write_text(
            json.dumps([{**row, "rationale": "different reasoning"} for row in first]),
            encoding="utf-8",
        )
        second = self.second, sha256(self.second.read_bytes()).hexdigest()
        inputs = dict(self.inputs, second=second)
        self.third.write_text("[]", encoding="utf-8")
        receipt = issue(inputs, self.issued)
        report = seal(inputs, self.issued, receipt, self.locked_return(), "synthetic_fixture")
        self.assertEqual(report["initial_agreement"]["agreement_rate"], 1.0)
        self.assertEqual(report["disputed_claims"], 0)
        self.assertTrue(all(value == 0 for value in report["outcomes"].values()))
