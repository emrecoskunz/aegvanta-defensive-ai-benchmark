import json
import shutil
import unittest
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS
from aegvanta_bench.metrics import fit_threshold
from experiments.calibration_stress import reference_inputs, report, stress_cases
from experiments.evidence_join_controls import AXES

ROOT = Path(__file__).resolve().parents[1]


class CalibrationStressTests(unittest.TestCase):
    def copy_public_calibration(self, root):
        (root / "data").mkdir()
        for filename in ("data/calibration.json", "integrity-manifest.json"):
            shutil.copyfile(ROOT / filename, root / filename)

    def test_controls_balance_references_without_increasing_family_count(self):
        original, _ = reference_inputs(ROOT)
        controls = stress_cases(original)
        self.assertEqual(
            {case.family for case in controls}, {case.family for case in original}
        )
        self.assertEqual(len({case.case_id for case in controls}), 72)
        self.assertTrue(
            {case.case_id for case in controls}.isdisjoint(
                {case.case_id for case in original}
            )
        )
        groups = Counter((c.family, c.variant, c.label) for c in controls)
        self.assertEqual(len(groups), 6 * len(AXES) * len(LABELS))
        self.assertEqual(set(groups.values()), {1})

    def test_all_seven_fits_use_original_rows_and_omit_each_source_family(self):
        original, _ = reference_inputs(ROOT)
        families = sorted({case.family for case in original})
        fit_inputs = []

        def observe(rows, risk):
            fit_inputs.append({row["case"] for row in rows})
            return fit_threshold(rows, risk)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.copy_public_calibration(root)
            with (
                patch(
                    "experiments.calibration_stress.fit_threshold", side_effect=observe
                ),
                patch("socket.socket", side_effect=AssertionError("Network accessed")),
            ):
                result = report(root, "baseline", "grounded")
        self.assertEqual(fit_inputs[0], {case.case_id for case in original})
        self.assertEqual(
            fit_inputs[1:],
            [
                {case.case_id for case in original if case.family != family}
                for family in families
            ],
        )
        self.assertEqual(
            result["original_fit_support"]["escalation_required_families"], 1
        )
        self.assertEqual(result["stress_support"]["escalation_required_families"], 6)
        self.assertEqual(result["stress_reference_counts"], dict.fromkeys(LABELS, 24))
        self.assertFalse(result["stress_controls_used_for_fitting"])
        self.assertFalse(result["independent_final_test"])
        fixed = result["fixed_original_fit"]["pooled"]
        omitted = result["exclude_source_family_from_fit"]
        self.assertEqual(fixed["correct_escalations"], 24)
        self.assertEqual(omitted["pooled"]["correct_escalations"], 24)
        self.assertEqual(
            sum(
                not fold["fit_support"]["escalation_required_families"]
                for fold in omitted["fits"].values()
            ),
            1,
        )
        self.assertEqual(set(omitted["by_join_axis"]), set(AXES))

    def test_modified_calibration_rejected_even_if_manifest_is_rehashed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.copy_public_calibration(root)
            data, manifest = (
                root / name
                for name in ("data/calibration.json", "integrity-manifest.json")
            )
            modified = json.loads(data.read_bytes())
            modified["cases"].reverse()
            raw = json.dumps(modified).encode()
            data.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                reference_inputs(root)
            altered = json.loads(manifest.read_bytes())
            altered["sha256"]["data/calibration.json"] = sha256(raw).hexdigest()
            manifest.write_text(json.dumps(altered), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "generated public pilot"):
                reference_inputs(root)

    def test_mock_is_separate_fixture_and_uses_the_same_reference_controls(self):
        baseline = report(ROOT, "baseline", "grounded")
        mock = report(ROOT, "mock", "grounded")
        self.assertEqual(mock["provenance"], "mock_fixture")
        self.assertEqual(
            mock["controls_and_references_sha256"],
            baseline["controls_and_references_sha256"],
        )
        self.assertNotEqual(mock["fixed_original_fit"], baseline["fixed_original_fit"])
        self.assertEqual(mock["api_calls"], 0)
