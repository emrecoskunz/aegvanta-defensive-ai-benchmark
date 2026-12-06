import json
import re
import unittest
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import pilot_cases
from aegvanta_bench.evidence import PREDICATES, parse_prediction, supports
from experiments.claim_review import comparison
from experiments.claim_review_controls import issue_packet, make_controls, sha_file


class ClaimReviewControlTests(unittest.TestCase):
    def test_control_archive_is_withheld_after_manifest_write_failure(self):
        def write(path, data):
            if path.name == "manifest.json":
                raise OSError("test manifest write failure")
            write_json(path, data)

        with TemporaryDirectory() as temp:
            parent = Path(temp)
            root = parent / "review"
            with patch("experiments.claim_review_controls.write_json", write):
                with self.assertRaisesRegex(OSError, "manifest write failure"):
                    issue_packet(root)
            self.assertEqual(list(parent.iterdir()), [])
            archive = issue_packet(root)
            receipt = json.loads((root / "custody/manifest.json").read_bytes())
            self.assertEqual(receipt["reviewer_zip_sha256"], sha_file(archive))

    def test_authored_controls_are_balanced_and_use_only_local_records(self):
        plan, transcript, controls = make_controls()
        cases = {case.case_id: case for case in pilot_cases("development")}
        self.assertEqual(plan["source_kind"], "synthetic_fixture")
        self.assertEqual(len(transcript["records"]), 72)
        self.assertEqual(
            {assertion["predicate"] for assertion, _ in controls.values()},
            set(PREDICATES),
        )
        self.assertEqual(
            Counter(judgment for _, judgment in controls.values()),
            {"supported": 36, "contradicted": 14, "unestablished": 22},
        )
        self.assertEqual(len({case.family for case in cases.values()}), 24)
        for row in transcript["records"]:
            case = cases[row["case_id"]]
            assertion, judgment = controls[row["case_id"]]
            self.assertEqual(parse_prediction(row["output"])["claims"], [assertion])
            self.assertLessEqual(
                set(assertion["evidence_ids"]),
                {event["id"] for event in case.observation["evidence"]},
            )
            self.assertEqual(
                supports(assertion, case.observation), judgment == "supported"
            )

    def test_zip_contains_only_review_material_and_comparison_can_run(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "review"
            archive_path = issue_packet(root)
            custody = root / "custody"
            manifest = json.loads((custody / "manifest.json").read_bytes())
            self.assertEqual(manifest["reviewer_zip_sha256"], sha_file(archive_path))
            self.assertEqual(manifest["claim_count"], 72)
            with ZipFile(archive_path) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {
                        "packet.json",
                        "blank.json",
                        "review.html",
                        "annotation.md",
                        "claim-review.md",
                        "ATTRIBUTION.md",
                        "LICENSE.txt",
                        "LICENSE-MIT.txt",
                    },
                )
                self.assertIn(b"shifted timestamps", archive.read("ATTRIBUTION.md"))
                for name in ("packet.json", "blank.json"):
                    self.assertEqual(archive.read(name), (custody / name).read_bytes())
                packet = json.loads(archive.read("packet.json"))
                ratings = json.loads(archive.read("blank.json"))
                form = archive.read("review.html")
                payload = json.loads(
                    re.search(
                        rb'<script id="review-data" type="application/json">(.*?)</script>',
                        form,
                        re.DOTALL,
                    ).group(1)
                )
                self.assertEqual(
                    manifest["shared_file_sha256"]["review.html"], sha256(form).hexdigest()
                )
                self.assertEqual(
                    payload["packet_sha256"], manifest["shared_file_sha256"]["packet.json"]
                )
                self.assertEqual(payload["items"], packet["items"])
                self.assertEqual(set(payload["observations"]), set(packet["observations"]))
                for field in ("authored_judgment", "machine_supported", "source_family"):
                    self.assertNotIn(field, json.dumps(payload))
            self.assertTrue(
                all(
                    row["judgment"] is None and row["rationale"] == ""
                    for row in ratings
                )
            )
            authored = json.loads((custody / "authored-controls.json").read_bytes())
            self.assertEqual({item["item"] for item in packet["items"]}, set(authored))

            for row in ratings:
                row["judgment"] = authored[row["item"]]["authored_judgment"]
                row["rationale"] = "Scripted control rehearsal"
            first, second = root / "fixture-a.json", root / "fixture-b.json"
            for dest in (first, second):
                dest.write_text(json.dumps(ratings), encoding="utf-8")
            result = comparison(
                custody / "packet.json",
                custody / "custodian.json",
                first,
                second,
                manifest["shared_file_sha256"]["packet.json"],
                manifest["custodian_sha256"],
                "synthetic_fixture",
            )
            self.assertEqual(result["reviewer_agreement"]["agreement_count"], 72)
            self.assertFalse(result["human_independence_verified"])
