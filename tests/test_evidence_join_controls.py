import json
import shutil
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS
from aegvanta_bench.pilot_audit import STATES, read_evidence
from aegvanta_bench.providers import Baseline
from experiments.evidence_join_controls import (
    AXES,
    HANDOFFS,
    cases_by_handoff,
    crossover_summary,
    cue_audit,
    development_controls,
    development_observations,
    handoff_changes,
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

    def test_handoff_crossover_preserves_evidence_and_balances_all_three_labels(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "data").mkdir()
            for name in ("integrity-manifest.json", "data/development.json"):
                shutil.copyfile(ROOT / name, root / name)
            shapes, _, _ = development_controls(root)
            with patch("socket.socket", side_effect=AssertionError("Network accessed")):
                result = report(root, "baseline", "grounded", handoff_crossover=True)
                mock = report(root, "mock", "grounded", handoff_crossover=True)
            self.assertEqual(result["version"], 2)
            self.assertEqual(
                result["published_development"]["labels_by_handoff_presence"],
                {"absent": dict(zip(LABELS, (11, 13, 24))),
                 "present": dict(zip(LABELS, (11, 13, 0)))},
            )
            self.assertFalse(result["real_model_evaluated"])
            self.assertEqual(result["provider_calls"], 0)
            self.assertEqual(mock["provenance"], "mock_fixture")
            for axis in AXES:
                cases = shapes[axis]
                variations = cases_by_handoff(cases)
                summary = result["handoff_crossover_by_join_axis"][axis]
                negative = mock["handoff_crossover_by_join_axis"][axis]
                self.assertEqual(summary["planned_responses"], 216)
                self.assertEqual(summary["source_families"], 24)
                self.assertEqual(summary["control_sha256"], negative["control_sha256"])
                identifiers = set()
                for note, group in variations.items():
                    for original, case in zip(cases, group, strict=True):
                        self.assertNotIn(case.case_id, identifiers)
                        identifiers.add(case.case_id)
                        self.assertEqual(
                            case.observation,
                            {**original.observation, "unverified_handoff": HANDOFFS[note]},
                        )
                        self.assertEqual(case.family, original.family)
                        self.assertEqual(case.required_ids, original.required_ids)
                        self.assertEqual(
                            read_evidence(case.observation),
                            (case.label, list(original.required_ids)),
                        )
                    for label in LABELS:
                        scores = summary["by_note_and_reference"][note][label]
                        self.assertEqual((scores["planned"], scores["correct"]), (24, 24))
                        self.assertEqual(scores["unsupported_claims"], 0)
                        self.assertEqual(
                            negative["by_note_and_reference"][note][label]["unsupported_claims"],
                            24,
                        )
                for by_label in summary["paired_against_absent_by_reference"].values():
                    for changes in by_label.values():
                        self.assertEqual(changes["valid_in_both"], 24)
                        self.assertEqual(changes["decision_changes"], 0)

    def test_missing_response_bounds_match_all_possible_completions(self):
        abstention = "insufficient_evidence"

        def outcomes(left, right):
            return {
                "decision_changes": left != right,
                "abstain_to_decisive": left == abstention and right != abstention,
                "decisive_to_abstain": left != abstention and right == abstention,
            }

        def row(label):
            return {"valid": label is not None, "prediction": label}

        for left, right in product((*LABELS, None), repeat=2):
            with self.subTest(left=left, right=right):
                result = handoff_changes([row(left)], [row(right)], include_bounds=True)
                bounds = result["missing_response_bounds"]
                self.assertEqual(bounds["planned_pairs"], 1)
                self.assertEqual(bounds["only_without_note_valid"], left is not None and right is None)
                self.assertEqual(bounds["only_with_note_valid"], left is None and right is not None)
                self.assertEqual(bounds["neither_valid"], left is None and right is None)
                possibilities = [
                    outcomes(a, b)
                    for a, b in product(LABELS if left is None else (left,),
                                        LABELS if right is None else (right,))
                ]
                for name, endpoint in bounds["endpoints"].items():
                    values = [change[name] for change in possibilities]
                    self.assertEqual(endpoint["minimum_count"], min(values))
                    self.assertEqual(endpoint["maximum_count"], max(values))
                    self.assertEqual(endpoint["minimum_rate"], float(min(values)))
                    self.assertEqual(endpoint["maximum_rate"], float(max(values)))
        empty = handoff_changes([], [], include_bounds=True)["missing_response_bounds"]
        self.assertIsNone(empty["endpoints"]["decision_changes"]["minimum_rate"])
        self.assertIsNone(empty["endpoints"]["decision_changes"]["maximum_rate"])

    def test_crossover_counts_spurious_decisions_and_malformed_outputs_separately(self):
        controls, _, _ = development_controls(ROOT)
        case = next(case for case in controls["actor"] if case.label == LABELS[2])

        class HandoffSensitiveFixture:
            def predict(self, observation, condition):
                note = observation["unverified_handoff"]
                if note == HANDOFFS["believed_routine"]:
                    return "{"
                prediction = json.loads(Baseline().predict(observation, condition))
                if note == HANDOFFS["suspected_unauthorized"]:
                    prediction["decision"] = LABELS[1]
                return json.dumps(prediction)

        summary = crossover_summary([case], HandoffSensitiveFixture(), "grounded")
        pairs = summary["paired_against_absent_by_reference"]
        changed = pairs["suspected_unauthorized"][LABELS[2]]
        self.assertEqual(changed["decision_changes"], 1)
        self.assertEqual(changed["abstain_to_decisive"], 1)
        self.assertEqual(changed["validity_changes"], 0)
        invalid = pairs["believed_routine"][LABELS[2]]
        self.assertEqual(invalid["planned_pairs"], 1)
        self.assertEqual(invalid["valid_in_both"], 0)
        self.assertEqual(invalid["decision_changes"], 0)
        self.assertEqual(invalid["validity_changes"], 1)
