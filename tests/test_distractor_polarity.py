import shutil
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS
from aegvanta_bench.pilot_audit import STATES, read_evidence
from experiments.distractor_polarity import polarity_pairs, report
from experiments.evidence_join_controls import development_observations

ROOT = Path(__file__).resolve().parents[1]


class DistractorPolarityTests(unittest.TestCase):
    def test_development_cue_and_matched_controls_preserve_reference_evidence(self):
        observations, _ = development_observations(ROOT)
        snapshot = deepcopy(observations)
        matched, cue = polarity_pairs(observations)
        self.assertEqual(observations, snapshot)
        self.assertEqual(cue["families"], 24)
        self.assertEqual(cue["no_in_scope_distractor"], 6)
        self.assertEqual(cue["unanimous_distractor_families"], 18)
        self.assertEqual(cue["original_inverse_matches_complete"], 18)
        self.assertEqual(cue["flipped_inverse_matches_complete"], 0)
        self.assertEqual({len(pairs) for pairs in matched.values()}, {18})
        selected = {original.family for original, _ in matched["missing"]}
        self.assertEqual(selected, {original.family for original, _ in matched["complete"]})

        for variant, pairs in matched.items():
            for original, flipped in pairs:
                with self.subTest(variant=variant, family=original.family):
                    self.assertNotEqual(original.case_id, flipped.case_id)
                    self.assertEqual(original.label, flipped.label)
                    self.assertEqual(original.required_ids, flipped.required_ids)
                    self.assertEqual(
                        read_evidence(flipped.observation),
                        (original.label, list(original.required_ids)),
                    )
                    field, permit, restrict = STATES[original.observation["control_in_scope"]]
                    changed = []
                    for left, right in zip(
                        original.observation["evidence"],
                        flipped.observation["evidence"],
                        strict=True,
                    ):
                        if left == right:
                            continue
                        self.assertNotIn(left["id"], original.required_ids)
                        self.assertEqual(left["source"], "wazuh")
                        self.assertEqual(
                            left["data"]["control"], original.observation["control_in_scope"]
                        )
                        self.assertEqual({left["data"][field], right["data"][field]}, {permit, restrict})
                        self.assertEqual(
                            {**left, "data": {**left["data"], field: right["data"][field]}},
                            right,
                        )
                        changed.append(left["id"])
                    self.assertTrue(changed)
                    self.assertIsNone(original.observation["unverified_handoff"])
                    self.assertIsNone(flipped.observation["unverified_handoff"])

    def test_report_uses_only_public_development_and_separates_fixture_results(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data").mkdir()
            for name in ("integrity-manifest.json", "data/development.json"):
                shutil.copyfile(ROOT / name, root / name)
            with (
                patch("socket.socket", side_effect=AssertionError("network accessed")),
                patch("aegvanta_bench.run.pilot_cases", side_effect=AssertionError("pilot generator used")),
            ):
                baseline = report(root, "baseline", "grounded")
                mock = report(root, "mock", "grounded")
            self.assertEqual(baseline["distractor_inversion"], mock["distractor_inversion"])
            self.assertEqual(baseline["control_sha256"], mock["control_sha256"])
            self.assertEqual(baseline["provenance"], "deterministic_rule")
            self.assertEqual(mock["provenance"], "mock_fixture")
            self.assertEqual(mock["provider_calls"], 0)
            for variant in ("complete", "missing"):
                result = baseline["paired_results_by_variant"][variant]
                for treatment in ("original", "flipped"):
                    self.assertEqual(result[treatment]["correct"], 18)
                    self.assertEqual(result[treatment]["unsupported_claims"], 0)
                    self.assertEqual(
                        mock["paired_results_by_variant"][variant][treatment]["unsupported_claims"],
                        18,
                    )
                self.assertEqual(result["paired_changes"]["decision_changes"], 0)
            self.assertEqual(
                baseline["paired_results_by_variant"]["missing"]["flipped"]["decisive_predictions"],
                0,
            )

    def test_changed_missing_variant_does_not_enter_the_control_pool(self):
        observations, _ = development_observations(ROOT)
        missing = next(
            observation for observation in observations
            if read_evidence(observation)[0] == LABELS[2]
            and any(event["source"] == "wazuh" for event in observation["evidence"])
        )
        distractor = next(event for event in missing["evidence"] if event["source"] == "wazuh")
        distractor["timestamp"] = "1980-01-01T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "removal of the applicable control"):
            polarity_pairs(observations)
