import base64
import json
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from zipfile import ZipFile

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import compare, score
from aegvanta_bench.dataset import LABELS
from aegvanta_bench.pilot_audit import read_evidence
from experiments.evidence_join_controls import AXES
from experiments.evidence_join_review import issue, prepare
from experiments.pilot_review_form import render

ROOT = Path(__file__).resolve().parents[1]


class EvidenceJoinReviewTests(unittest.TestCase):
    def test_sealed_reviewer_layout_and_compatible_annotation_tools(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "new-packet"
            kit = issue(ROOT, root)
            custody = root / "custody"
            receipt = json.loads((custody / "issuance.json").read_bytes())
            key_bytes = (custody / "key.json").read_bytes()
            key = json.loads(key_bytes)
            self.assertEqual(
                receipt["custody_key_sha256"], sha256(key_bytes).hexdigest()
            )
            self.assertEqual(
                receipt["reviewer_kit_sha256"], sha256(kit.read_bytes()).hexdigest()
            )
            self.assertEqual(len({row["source_family"] for row in key.values()}), 24)
            self.assertEqual(
                receipt["cells"], {axis: dict.fromkeys(LABELS, 2) for axis in AXES}
            )
            with ZipFile(kit) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {
                        "packet.json",
                        "blank.json",
                        "review.html",
                        "REVIEWER-GUIDE.md",
                        "ATTRIBUTION.md",
                        "LICENSE-CC-BY-4.0.txt",
                        "LICENSE-MIT.txt",
                    },
                )
                for name in archive.namelist():
                    self.assertEqual(
                        receipt["reviewer_files_sha256"][name],
                        sha256(archive.read(name)).hexdigest(),
                    )
                packet_bytes = archive.read("packet.json")
                packet = json.loads(packet_bytes)
                blank = json.loads(archive.read("blank.json"))
                form = archive.read("review.html").decode()
                self.assertEqual(
                    form, (root / "reviewer" / "review.html").read_text(encoding="utf-8")
                )
                payload = json.loads(
                    re.search(
                        r'<script id="review-data" type="application/json">(.*?)</script>',
                        form,
                        re.DOTALL,
                    ).group(1)
                )
                self.assertEqual(
                    payload["packet_sha256"], sha256(packet_bytes).hexdigest()
                )
                self.assertEqual(
                    [case["item"] for case in payload["cases"]],
                    [row["item"] for row in packet],
                )
                self.assertTrue(
                    all(
                        set(case) == {"item", "control", "evidence"}
                        for case in payload["cases"]
                    )
                )
                script = form.split('<script id="review-client">', 1)[1].split(
                    "</script>", 1
                )[0]
                script_hash = base64.b64encode(sha256(script.encode()).digest()).decode()
                self.assertIn(f"script-src 'sha256-{script_hash}'", form)
                self.assertIn("default-src 'none'", form)
                for hidden in (
                    "source_family",
                    "required_ids",
                    "unverified_handoff",
                    "synthetic-policy",
                ):
                    self.assertNotIn(hidden, json.dumps(payload))
            self.assertEqual(len(packet), 24)
            self.assertTrue(all(row["decision"] is None for row in blank))

            scripted = []
            for row in packet:
                self.assertEqual(set(row), {"item", "observation"})
                self.assertNotIn("unverified_handoff", row["observation"])
                decision, refs = read_evidence(row["observation"])
                self.assertEqual(decision, key[row["item"]]["decision"])
                self.assertEqual(sorted(refs), key[row["item"]]["required_ids"])
                scripted.append(
                    dict(
                        item=row["item"],
                        decision=decision,
                        evidence_ids=refs,
                        rationale="Scripted fixture",
                        compromise_claim="unestablished",
                    )
                )
            self.assertTrue(
                all(row["decision_agreement"] for row in score(key, scripted))
            )
            self.assertEqual(
                compare(packet, scripted, scripted)["decision"]["agreement_count"], 24
            )
            with self.assertRaises(FileExistsError):
                issue(ROOT, root)

    def test_form_rejects_fields_outside_the_blinded_observation(self):
        packet, _, _, _ = prepare(ROOT)
        packet[0]["observation"]["evidence"][0]["private_note"] = "not a blinded field"
        with self.assertRaisesRegex(ValueError, "Invalid .* evidence fields"):
            render(packet, "1" * 64)

    def test_failed_receipt_write_leaves_no_issued_directory_and_can_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            target = parent / "review"

            def fail_receipt(path, content):
                if path.name == "issuance.json":
                    raise OSError("fixture receipt write failed")
                write_json(path, content)

            with patch("experiments.evidence_join_review.write_json", fail_receipt):
                with self.assertRaisesRegex(OSError, "fixture receipt write failed"):
                    issue(ROOT, target)

            self.assertFalse(target.exists())
            self.assertEqual(list(parent.iterdir()), [])
            kit = issue(ROOT, target)
            receipt = json.loads((target / "custody" / "issuance.json").read_bytes())
            self.assertEqual(kit, target / "reviewer-kit.zip")
            self.assertEqual(
                receipt["reviewer_kit_sha256"], sha256(kit.read_bytes()).hexdigest()
            )

    def test_destination_created_during_preparation_keeps_existing_content(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            target = parent / "review"
            sentinel = target / "existing.txt"

            def write_and_create_target(path, content):
                write_json(path, content)
                if path.name == "issuance.json":
                    target.mkdir()
                    sentinel.write_text("issued elsewhere", encoding="utf-8")

            with patch("experiments.evidence_join_review.write_json", write_and_create_target):
                with self.assertRaises(FileExistsError):
                    issue(ROOT, target)

            self.assertEqual(sentinel.read_text(encoding="utf-8"), "issued elsewhere")
            self.assertEqual(list(target.iterdir()), [sentinel])
            self.assertEqual(list(parent.iterdir()), [target])

    def test_concurrent_issuance_keeps_one_complete_bundle(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            target = parent / "review"
            ready = Barrier(2, timeout=10)

            def sync_receipts(path, content):
                write_json(path, content)
                if path.name == "issuance.json":
                    ready.wait()

            def attempt():
                try:
                    return issue(ROOT, target)
                except FileExistsError:
                    return None

            with patch("experiments.evidence_join_review.write_json", sync_receipts):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    futures = [executor.submit(attempt) for _ in range(2)]
                    results = [future.result() for future in futures]

            kit = target / "reviewer-kit.zip"
            self.assertCountEqual(results, [kit, None])
            self.assertEqual(list(parent.iterdir()), [target])
            receipt = json.loads((target / "custody" / "issuance.json").read_bytes())
            self.assertEqual(
                receipt["reviewer_kit_sha256"], sha256(kit.read_bytes()).hexdigest()
            )

    def test_claim_form_rejects_malformed_wazuh_data_with_value_error(self):
        alias = "0" * 24
        for bad_data in ([], None, {}):
            packet = {
                "version": 1,
                "observations": {
                    alias: {
                        "control_in_scope": "access_roster",
                        "evidence": [
                            {
                                "id": f"E-{alias}",
                                "source": "wazuh",
                                "timestamp": "2024-01-01T00:00:00+00:00",
                                "data": bad_data,
                            }
                        ],
                    }
                },
                "items": [],
            }
            with self.subTest(bad_data=bad_data), self.assertRaises(ValueError):
                render(packet, "0" * 64)

