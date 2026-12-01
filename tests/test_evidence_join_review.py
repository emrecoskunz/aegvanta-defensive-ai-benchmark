import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from aegvanta_bench.annotation import compare, score
from aegvanta_bench.dataset import LABELS
from aegvanta_bench.pilot_audit import read_evidence
from experiments.evidence_join_controls import AXES
from experiments.evidence_join_review import issue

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
                packet = json.loads(archive.read("packet.json"))
                blank = json.loads(archive.read("blank.json"))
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
