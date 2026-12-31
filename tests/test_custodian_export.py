import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import VARIANTS, canonical, digest, pilot_cases
from experiments.custodian_export import (
    byte_digest,
    export,
    export_cases,
    generation_lock,
    load_lock,
    verify_export,
)

STAMP = "2026-12-01T00:00:00Z"


class CustodianExportTests(unittest.TestCase):
    def test_full_rehearsal_exports_are_separate_deterministic_and_verifiable(self):
        for profile, families in (("openai", 180), ("anthropic", 120)):
            with self.subTest(profile=profile), TemporaryDirectory() as temp:
                root = Path(temp)
                raw = canonical(generation_lock(profile, "rehearsal", "fixture", STAMP))
                lock_hash = byte_digest(raw)
                lock = load_lock(raw, lock_hash)
                with (
                    patch(
                        "experiments.custodian_export.render",
                        side_effect=AssertionError("study renderer invoked"),
                    ),
                    patch(
                        "experiments.custodian_export.read_seed",
                        side_effect=AssertionError("seed read"),
                    ),
                    patch(
                        "socket.socket", side_effect=AssertionError("network accessed")
                    ),
                ):
                    first = export(lock, lock_hash, None, root / "one")
                    second = export(lock, lock_hash, None, root / "two")
                    self.assertEqual(
                        verify_export(lock, lock_hash, root / "one", first), first
                    )
                    with self.assertRaisesRegex(ValueError, "accepts no seed file"):
                        export(lock, lock_hash, root / "unused-seed", root / "rejected")
                self.assertFalse((root / "rejected").exists())
                self.assertEqual(first, second)
                first_root = root / "one"
                expected = {
                    "capture/observations.json",
                    "custody/references.json",
                    "custody/custodian-record.json",
                    "custody/commitments.json",
                }
                paths = {
                    path.relative_to(first_root).as_posix()
                    for path in first_root.rglob("*.json")
                }
                self.assertEqual(paths, expected)
                rows = json.loads(
                    (first_root / "capture/observations.json").read_bytes()
                )["cases"]
                refs = json.loads(
                    (first_root / "custody/references.json").read_bytes()
                )["cases"]
                self.assertEqual(len(rows), families * 3)
                self.assertEqual(len({row["family"] for row in rows}), families)
                self.assertTrue(
                    all(
                        set(row) == {"family", "case_id", "variant", "observation"}
                        for row in rows
                    )
                )
                self.assertTrue(
                    all(
                        set(row) == {"case_id", "label", "required_ids"} for row in refs
                    )
                )
                self.assertEqual(
                    {row["case_id"] for row in rows}, {row["case_id"] for row in refs}
                )

    def test_altered_bytes_and_existing_destinations_are_rejected(self):
        raw = canonical(generation_lock("openai", "rehearsal", "fixture", STAMP))
        lock_hash = byte_digest(raw)
        lock = load_lock(raw, lock_hash)
        with self.assertRaisesRegex(ValueError, "separately recorded SHA-256"):
            load_lock(raw + b" ", lock_hash)
        changed = canonical({**lock, "evaluator_protocol_sha256": "a" * 64})
        with self.assertRaisesRegex(ValueError, "current evaluator or design"):
            load_lock(changed, byte_digest(changed))
        with TemporaryDirectory() as temp:
            root = Path(temp) / "export"
            commitments = export(lock, lock_hash, None, root)
            observations = root / "capture" / "observations.json"
            before = observations.read_bytes()
            with self.assertRaises(FileExistsError):
                export(lock, lock_hash, None, root)
            self.assertEqual(observations.read_bytes(), before)
            observations.write_bytes(before + b" ")
            with self.assertRaisesRegex(ValueError, "verified commitments"):
                verify_export(lock, lock_hash, root, commitments)

    def test_rejects_non_object_or_incomplete_lock_json(self):
        for payload, pattern in (
            (b"[]\n", "JSON object"),
            (b"{}\n", "missing required fields"),
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, pattern):
                load_lock(payload, byte_digest(payload))

    def test_study_renderer_is_gated_by_exact_seed_commitment(self):
        known = bytes(range(32)).hex()
        lock = generation_lock("anthropic", "study", "test-only", STAMP, digest(known))
        with (
            patch(
                "experiments.custodian_export.read_seed",
                return_value=bytes(range(1, 33)).hex(),
            ),
            patch(
                "experiments.custodian_export.allocation",
                side_effect=AssertionError("allocation opened"),
            ),
            patch(
                "experiments.custodian_export.render",
                side_effect=AssertionError("study renderer invoked"),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "private seed file"):
                export_cases(lock, None)
            with self.assertRaisesRegex(ValueError, "does not match"):
                export_cases(lock, "fixture-only")
        stub_case = pilot_cases("development")[0]
        sentinel = object()
        with (
            patch("experiments.custodian_export.read_seed", return_value=known),
            patch(
                "experiments.custodian_export.allocation",
                return_value={"anthropic": [sentinel]},
            ),
            patch(
                "experiments.custodian_export.render", return_value=stub_case
            ) as render,
        ):
            result = export_cases(lock, "fixture-only")
        self.assertEqual(result, [stub_case] * len(VARIANTS))
        self.assertEqual(
            [entry.args for entry in render.call_args_list],
            [(sentinel, variant, known) for variant in VARIANTS],
        )
