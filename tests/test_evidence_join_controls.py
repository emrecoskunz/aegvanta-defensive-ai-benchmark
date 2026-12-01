import json
import shutil
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS
from aegvanta_bench.pilot_audit import STATES
from experiments.evidence_join_controls import (
    AXES,
    cue_audit,
    development_observations,
    matched_cases,
    report,
)

ROOT = Path(__file__).resolve().parents[1]


class EvidenceJoinControlsTest(unittest.TestCase):
    def test_each_triple_holds_counts_order_and_marginal_state_constant(self):
        observations, _ = development_observations(ROOT)
        templates, audit = cue_audit(observations)
        self.assertEqual(audit["labels_by_wazuh_record_count"]["3"], {LABELS[1]: 8})
        self.assertEqual(len(templates), 24)
        for template in templates:
            for axis in AXES:
                cases = matched_cases(template, axis)
                self.assertEqual(tuple(case.label for case in cases), LABELS)
                self.assertEqual(len({case.family for case in cases}), 1)
                field = STATES[template[0]][0]
                signatures, axis_values, fixed_context = [], [], []
                for case in cases:
                    evidence = case.observation["evidence"]
                    wazuh = [row for row in evidence if row["source"] == "wazuh"]
                    signatures.append(
                        [
                            (r["id"], r["source"], r.get("data", {}).get(field))
                            for r in evidence
                        ]
                    )
                    values = [
                        (r["data"]["valid_from"], r["data"]["valid_until"])
                        if axis == "validity_interval"
                        else r["data"][axis]
                        for r in wazuh
                    ]
                    axis_values.append(Counter(values))
                    context = deepcopy(case.observation)
                    varied_fields = (
                        ("valid_from", "valid_until")
                        if axis == "validity_interval"
                        else (axis,)
                    )
                    for record in context["evidence"]:
                        if record["source"] == "wazuh":
                            for key in varied_fields:
                                del record["data"][key]
                            if axis == "host":
                                del record["agent"]["name"]
                    fixed_context.append(context)
                    self.assertEqual(len(wazuh), 3)
                    self.assertIsNone(case.observation["unverified_handoff"])
                self.assertTrue(signatures[0] == signatures[1] == signatures[2])
                self.assertTrue(axis_values[0] == axis_values[1] == axis_values[2])
                self.assertTrue(
                    fixed_context[0] == fixed_context[1] == fixed_context[2]
                )
                self.assertEqual(len(cases[2].required_ids), 1)

    def test_report_needs_only_published_development_and_retains_provenance(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "data").mkdir()
            for name in ("integrity-manifest.json", "data/development.json"):
                shutil.copyfile(ROOT / name, root / name)
            with patch("socket.socket", side_effect=AssertionError("Network accessed")):
                baseline = report(root, "baseline", "grounded")
                mock = report(root, "mock", "grounded")
            self.assertEqual(baseline["provenance"], "deterministic_rule")
            self.assertEqual(mock["provenance"], "mock_fixture")
            self.assertEqual(mock["provider_calls"], 0)
            self.assertFalse(mock["real_model_evaluated"])
            for axis in AXES:
                scored = baseline["matched_controls_by_join_axis"][axis]
                fixture = mock["matched_controls_by_join_axis"][axis]
                self.assertEqual(scored["label_counts"], dict.fromkeys(LABELS, 24))
                self.assertEqual(scored["supported_decisions"], 72)
                self.assertEqual(
                    scored["correct_if_invariant_within_each_matched_triple"], 24
                )
                self.assertEqual(fixture["correct_decisions"], 24)
                self.assertEqual(fixture["unsupported_claims"], 72)
                self.assertEqual(fixture["control_sha256"], scored["control_sha256"])
            changed = json.loads((root / "data/development.json").read_bytes())
            changed["partition"] = "held_out"
            (root / "data/development.json").write_text(
                json.dumps(changed), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                report(root, "baseline", "grounded")
