import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from aegvanta_bench.annotation import issue, score
from aegvanta_bench.dataset import pilot_cases
from aegvanta_bench.integrity import verify
from aegvanta_bench.pilot_audit import audit, read_evidence
from aegvanta_bench.run import report


class ReleaseTests(unittest.TestCase):
    def test_dataset_cli_reproduces_published_pilot_exports(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            for fold in ("development", "calibration"):
                output = Path(tmp) / f"{fold}.json"
                subprocess.run(
                    [
                        sys.executable, "-m", "aegvanta_bench", "dataset",
                        "--partition", fold, "--out", str(output),
                    ],
                    cwd=root,
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                published = json.loads((root / "data" / output.name).read_bytes())
                exported = json.loads(output.read_bytes())
                with self.subTest(fold=fold):
                    for document in (published, exported):
                        self.assertEqual(set(document), {"profile", "partition", "cases"})
                        self.assertEqual(document["profile"], "pilot")
                        self.assertEqual(document["partition"], fold)
                    self.assertEqual(len(exported["cases"]), len(published["cases"]))
                    for actual, expected in zip(exported["cases"], published["cases"]):
                        with self.subTest(case_id=expected["case_id"]):
                            self.assertEqual(actual, expected)

    def test_independent_oracle_and_shortcut(self):
        counts = audit()
        for fold, n in (("development", 72), ("calibration", 18)):
            self.assertEqual(counts[fold]["reference_and_ids_agree"], n)
            self.assertEqual(counts[fold]["handoff_only_correct_on_misleading"], n // 3)
        self.assertEqual(
            counts["development"]["counterbalanced_development_challenge"],
            {"cases": 48, "handoff_only_correct": 24, "baseline_correct": 48},
        )

    def test_packet_blinding_and_missing_ratings(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "blind"
            issue(root)
            packet = json.loads((root / "packet.json").read_bytes())
            key = json.loads((root / "custodian-key.json").read_bytes())
            blank = json.loads((root / "blank.json").read_bytes())
            self.assertEqual(len(packet), 24)
            original = {
                e["id"]
                for c in pilot_cases("development")
                for e in c.observation["evidence"]
            }
            for p in packet:
                self.assertEqual(set(p), {"item", "observation"})
                self.assertNotIn("unverified_handoff", p["observation"])
                self.assertTrue(
                    original.isdisjoint(e["id"] for e in p["observation"]["evidence"])
                )
                decision, refs = read_evidence(p["observation"])
                self.assertEqual(key[p["item"]]["decision"], decision)
                self.assertEqual(key[p["item"]]["required_ids"], sorted(refs))
            with self.assertRaises(ValueError):
                score(key, blank)
            with self.assertRaises(ValueError):
                score(key, blank[1:])
            for row in blank:
                g = key[row["item"]]
                row.update(
                    decision=g["decision"],
                    evidence_ids=g["required_ids"],
                    rationale="test fixture",
                    compromise_claim="unestablished",
                )
            self.assertTrue(all(r["semantic_agreement"] for r in score(key, blank)))
            blank[0]["compromise_claim"] = "supported"
            self.assertFalse(score(key, blank)[0]["semantic_agreement"])

    def test_trials_and_cluster_intervals(self):
        run = report("pilot", "development", "mock", "grounded", repeats=3)
        ci = run["cluster_intervals"]
        self.assertEqual((ci["families"], ci["trial_count"]), (24, 3))
        self.assertEqual(ci["unsupported_assertion_rate"], [0.5, 0.5])
        self.assertEqual(run["rows"], run["additional_trials"][1]["rows"])
        self.assertLess(ci["accuracy"][0], run["metrics"]["accuracy"])
        self.assertGreater(ci["accuracy"][1], run["metrics"]["accuracy"])

    def test_integrity_manifest(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(verify(root)["study_observations_in_release"], 0)
