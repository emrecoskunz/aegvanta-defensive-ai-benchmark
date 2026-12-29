import json
import subprocess
import sys
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from aegvanta_bench.dataset import digest
from experiments.study_manifest import COMPANION_SOURCES, GUIDES, build_manifest
from experiments.study_source_proof import verify_source
from test_study_manifest import calibration_sources, settings_for

SOURCE = Path(__file__).resolve().parents[1]


class StudySourceProofTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repository = Path(temp.name) / "repository"
        self.repository.mkdir()
        self.git("init", "-q")
        runtime = [
            str(path.relative_to(SOURCE))
            for path in (SOURCE / "aegvanta_bench").iterdir()
            if path.suffix in (".py", ".json")
        ]
        for name in (*runtime, *(f"experiments/{name}" for name in COMPANION_SOURCES), *GUIDES):
            path = self.repository / name
            path.parent.mkdir(parents=True, exist_ok=True)
            copyfile(SOURCE / name, path)
        self.commit("Record evaluator sources")
        self.settings = settings_for("openai")
        self.settings["evaluator_revision"] = self.git("rev-parse", "HEAD").strip()
        self.manifest = build_manifest(self.settings, calibration_sources(self.settings))

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
             "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", *args],
            cwd=self.repository,
            text=True,
        )

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    @staticmethod
    def seal(manifest):
        manifest["manifest_sha256"] = digest({
            name: item for name, item in manifest.items() if name != "manifest_sha256"
        })
        return manifest

    def test_command_verifies_the_commit_instead_of_the_working_tree(self):
        directory = self.repository.parent
        raw = json.dumps(self.manifest).encode()
        manifest, output = directory / "manifest.json", directory / "source-proof.json"
        manifest.write_bytes(raw)
        (self.repository / GUIDES[0]).write_text("Uncommitted fixture", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "experiments.study_source_proof",
             "--repository", str(self.repository), "--manifest", str(manifest),
             "--out", str(output)],
            cwd=SOURCE,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        proof = json.loads(output.read_bytes())
        self.assertEqual(proof["evaluator_tree"], self.git("rev-parse", "HEAD^{tree}").strip())
        self.assertEqual(proof["evaluator_revision"], self.settings["evaluator_revision"])
        self.assertEqual(proof["manifest_file_sha256"], sha256(raw).hexdigest())
        self.assertEqual(proof["manifest_sha256"], self.manifest["manifest_sha256"])
        self.assertEqual(len(proof["verified_bindings"]), 6)

    def test_refuses_the_wrong_commit_even_when_runtime_did_not_change(self):
        path = self.repository / "experiments" / COMPANION_SOURCES[0]
        path.write_bytes(path.read_bytes() + b"\n# Different synthetic source\n")
        self.commit("Change evaluator companion")
        claimed_revision = self.git("rev-parse", "HEAD").strip()
        altered = deepcopy(self.manifest)
        altered["settings"]["evaluator_revision"] = claimed_revision
        with self.assertRaisesRegex(ValueError, "companion_source_sha256 differs"):
            verify_source(self.repository, self.seal(altered))

    def test_refuses_a_resealed_metric_change_or_an_unavailable_source(self):
        cases = (
            ({"metrics": {**self.manifest["metrics"], "primary": "fixture"}}, "metrics differs"),
            ({"settings": {**self.settings, "evaluator_revision": "0" * 40}}, "missing"),
        )
        for changed, message in cases:
            with self.subTest(changed=tuple(changed)):
                altered = {**self.manifest, **changed}
                with self.assertRaisesRegex(ValueError, message):
                    verify_source(self.repository, self.seal(altered))

    def test_cli_rejects_non_object_manifest_cleanly(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "source-proof.json"
            for name, payload in (("array.json", "[]"), ("empty.json", "{}")):
                manifest = root / name
                manifest.write_text(payload, encoding="utf-8")
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "experiments.study_source_proof",
                        "--repository",
                        str(self.repository),
                        "--manifest",
                        str(manifest),
                        "--out",
                        str(output),
                    ],
                    cwd=SOURCE,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(output.exists())

