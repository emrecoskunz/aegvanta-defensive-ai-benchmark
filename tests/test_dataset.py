import json
import subprocess
import sys
import unittest
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import CONFIG, LABELS, VARIANTS, allocation, pilot_cases
from aegvanta_bench.run import freeze_record, read_seed, select_cases


class FamilyTests(unittest.TestCase):
    def test_semantic_families_disjoint_across_all_four_partitions(self):
        groups = {p: {f.key for f in fs} for p, fs in allocation().items()}
        self.assertEqual(
            {p: len(g) for p, g in groups.items()},
            {"development": 24, "calibration": 6, "anthropic": 120, "openai": 180},
        )
        for left, right in combinations(groups.values(), 2):
            self.assertTrue(left.isdisjoint(right))

    def test_variants_share_underlying_events_and_references(self):
        for p in CONFIG["pilot"]:
            cases = pilot_cases(p)
            self.assertEqual(cases, pilot_cases(p))
            self.assertEqual(len({c.case_id for c in cases}), len(cases))
            self.assertEqual({c.label for c in cases}, set(LABELS))
            for index in range(0, len(cases), 3):
                complete, missing, hint = cases[index : index + 3]
                self.assertEqual(
                    (complete.variant, missing.variant, hint.variant), VARIANTS
                )
                self.assertEqual(complete.family, missing.family)
                self.assertEqual(complete.family, hint.family)
                self.assertEqual(
                    complete.observation["evidence"], hint.observation["evidence"]
                )
                self.assertEqual(complete.label, hint.label)
                self.assertEqual(missing.label, "insufficient_evidence")
                self.assertIsNotNone(hint.observation["unverified_handoff"])
                ids = {e["id"] for e in missing.observation["evidence"]}
                self.assertEqual(
                    set(complete.required_ids) - ids, {complete.required_ids[1]}
                )
                self.assertEqual(missing.required_ids, complete.required_ids[:1])

    def test_checked_in_pilot_matches_generator(self):
        for part in CONFIG["pilot"]:
            path = Path(__file__).resolve().parents[1] / "data" / f"{part}.json"
            records = json.loads(path.read_bytes())["cases"]
            expected = pilot_cases(part)
            self.assertEqual(len(records), len(expected))
            for record, case in zip(records, expected):
                self.assertEqual(
                    record,
                    {
                        "case_id": case.case_id,
                        "observation": case.observation,
                    },
                )

    def test_final_data_requires_matching_commitment_before_render(self):
        with TemporaryDirectory() as tmp:
            seed = Path(tmp) / "test.seed"
            seed.write_bytes(bytes(range(32)))
            lock = Path(tmp) / "lock.json"
            lock.write_text(
                json.dumps(
                    freeze_record("anthropic", "mock", "grounded", read_seed(seed))
                )
            )
            with patch("aegvanta_bench.run.render", return_value=None) as renderer:
                for args in (
                    ("anthropic", "development", "mock", "grounded", None, None),
                    ("pilot", "held_out", "mock", "grounded", lock, seed),
                    ("openai", "held_out", "mock", "grounded", lock, seed),
                    ("anthropic", "held_out", "baseline", "grounded", lock, seed),
                    ("anthropic", "held_out", "mock", "standard", lock, seed),
                    ("anthropic", "held_out", "mock", "grounded", None, None),
                ):
                    with self.subTest(args=args[:4]), self.assertRaises(ValueError):
                        select_cases(*args)
                renderer.assert_not_called()
                self.assertEqual(
                    len(
                        select_cases(
                            "anthropic", "held_out", "mock", "grounded", lock, seed
                        )
                    ),
                    360,
                )
                seed.write_bytes(b"x" * 32)
                with self.assertRaises(ValueError):
                    select_cases(
                        "anthropic", "held_out", "mock", "grounded", lock, seed
                    )

    def test_final_data_rejects_deeply_nested_and_duplicate_key_freeze_locks(self):
        with TemporaryDirectory() as tmp:
            seed = Path(tmp) / "test.seed"
            seed.write_bytes(bytes(range(32)))
            record = freeze_record("anthropic", "mock", "grounded", read_seed(seed))
            duplicate_lock = json.dumps(record).replace(
                '"version": 1', '"version": 2, "version": 1', 1
            )
            nested_lock = "[" * 50000 + "0" + "]" * 50000
            lock = Path(tmp) / "lock.json"
            out = Path(tmp) / "out.json"
            with patch("aegvanta_bench.run.render", return_value=None) as renderer:
                for payload in (duplicate_lock, nested_lock):
                    lock.write_text(payload, encoding="utf-8")
                    with self.subTest(kind=payload[:12]), self.assertRaises(ValueError):
                        select_cases(
                            "anthropic", "held_out", "mock", "grounded", lock, seed
                        )
                renderer.assert_not_called()
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "aegvanta_bench",
                    "run",
                    "--profile",
                    "anthropic",
                    "--partition",
                    "held_out",
                    "--provider",
                    "mock",
                    "--freeze-file",
                    str(lock),
                    "--seed-file",
                    str(seed),
                    "--out",
                    str(out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(out.exists())

    def test_pilot_export_cannot_address_study_partitions(self):
        for part in ("anthropic", "openai", "held_out"):
            with self.assertRaises(ValueError):
                pilot_cases(part)
