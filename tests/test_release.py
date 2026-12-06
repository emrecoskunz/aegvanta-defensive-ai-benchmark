import json
import shutil
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from aegvanta_bench.annotation import issue, score
from aegvanta_bench.dataset import pilot_cases
from aegvanta_bench.pilot_audit import audit, read_evidence
from aegvanta_bench.run import report
from ci.public_pilot_contract import verify_public_pilot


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
        self.assertEqual(verify_public_pilot(root)["study_observations_in_release"], 0)

    def test_integrity_rejects_ambiguous_json_after_rehash(self):
        source = Path(__file__).resolve().parents[1]
        manifest_path = source / "integrity-manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        calibration = "data/calibration.json"
        original = (source / calibration).read_bytes()
        nonfinite = json.loads(original)
        nonfinite["cases"][0]["observation"]["unverified_handoff"] = float("nan")
        changes = (
            (
                original.replace(b'"case_id":', b'"case_id":"fixture-only", "case_id":', 1),
                "Duplicate JSON key",
            ),
            (json.dumps(nonfinite).encode(), "Nonfinite JSON constant"),
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in manifest["sha256"]:
                output = root / name
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / name, output)
            for content, expected_error in changes:
                with self.subTest(error=expected_error):
                    self.assertNotEqual(content, original)
                    (root / calibration).write_bytes(content)
                    checksums = {**manifest["sha256"], calibration: sha256(content).hexdigest()}
                    record = {**manifest, "sha256": checksums}
                    (root / manifest_path.name).write_text(json.dumps(record), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, expected_error):
                        verify_public_pilot(root)
            (root / calibration).write_bytes(original)
            ambiguous_manifest = manifest_path.read_bytes().replace(
                b'"study_observations_in_release":',
                b'"study_observations_in_release": 1, "study_observations_in_release":',
                1,
            )
            (root / manifest_path.name).write_bytes(ambiguous_manifest)
            with self.subTest(artifact="manifest"):
                with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                    verify_public_pilot(root)

    def test_integrity_rejects_answer_fields_and_duplicate_ids_after_rehash(self):
        source = Path(__file__).resolve().parents[1]
        manifest = json.loads((source / "integrity-manifest.json").read_bytes())
        development = "data/development.json"
        calibration = "data/calibration.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in manifest["sha256"]:
                output = root / name
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes((source / name).read_bytes())
            for mutation, expected_error in (
                ("case_answer", "Unexpected pilot case fields"),
                ("observation_answer", "Unexpected pilot observation fields"),
                ("duplicate_between_folds", "Duplicate pilot case ID"),
            ):
                with self.subTest(mutation=mutation):
                    pilot = json.loads((source / calibration).read_bytes())
                    first = pilot["cases"][0]
                    if mutation == "case_answer":
                        first["reference_label"] = "fixture-only"
                    elif mutation == "observation_answer":
                        first["observation"]["reference_label"] = "fixture-only"
                    else:
                        other = json.loads((source / development).read_bytes())
                        first["case_id"] = other["cases"][0]["case_id"]
                    edited = json.dumps(pilot).encode()
                    (root / calibration).write_bytes(edited)
                    checksums = {
                        **manifest["sha256"], calibration: sha256(edited).hexdigest()
                    }
                    record = {**manifest, "sha256": checksums}
                    (root / "integrity-manifest.json").write_bytes(
                        json.dumps(record).encode()
                    )
                    with self.assertRaisesRegex(ValueError, expected_error):
                        verify_public_pilot(root)
