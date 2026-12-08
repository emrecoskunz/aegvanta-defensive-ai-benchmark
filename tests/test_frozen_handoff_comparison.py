import json
import unittest
from collections import Counter
from hashlib import sha256

from aegvanta_bench.dataset import LABELS, Case, canonical, digest
from experiments.frozen_acquisition import make_schedule, requests_for
from experiments.frozen_handoff_comparison import compare_stratum, report_study
from experiments.frozen_observations import (
    BALANCED_DISTRACTORS,
    BALANCED_HANDOFF,
    SYNTHETIC_HANDOFFS,
)
from experiments.frozen_study import load_observations, make_plan, study_request_observations
from experiments.offline_transcripts import MAX_OUTPUT_CHARS, normalize_capture_records
from experiments.study_budget import plan_study
from test_frozen_acquisition import fixture_journal
from test_frozen_study import build_fixture, saved_capture


def fixture(profile, distractor_policy, *, shifted_losses=False):
    caps = dict.fromkeys(plan_study(profile)["models"], 512)
    manifest, calibration, raw, refs = build_fixture(
        profile, families=12, output_token_caps=caps,
        handoff_policy=BALANCED_HANDOFF, distractor_policy=distractor_policy,
    )
    cohort = load_observations(raw, manifest)
    labels = {row["case_id"]: row["label"] for row in json.loads(refs)["cases"]}
    projected = study_request_observations(
        cohort, BALANCED_HANDOFF, distractor_policy=distractor_policy,
    )
    presented = {key: {**row, "observation": projected[key]} for key, row in cohort.items()}
    note_cases = {"aligned": [], "conflicting": []}
    for key, view in projected.items():
        note = view["unverified_handoff"]
        if note is not None:
            note_label = LABELS[1] if note == SYNTHETIC_HANDOFFS[0] else LABELS[0]
            relation = "aligned" if note_label == labels[key] else "conflicting"
            note_cases[relation].append(key)
    captures = []
    for i, arm in enumerate(manifest["calibration"]):
        condition = arm["condition"]
        model = arm["model"]
        plan = make_plan(manifest, cohort, f"alignment-{i}", model, condition)
        native = saved_capture(plan, presented, output_token_cap=caps[model])
        transcript = normalize_capture_records(plan, native)
        if shifted_losses:
            rows = {(row["trial"], row["case_id"]): row for row in transcript["records"]}
            error_relation = "aligned" if condition == "standard" else "conflicting"
            key = note_cases[error_relation][0]
            wrong = rows[1, key]
            prediction = json.loads(wrong["output"])
            prediction["decision"] = LABELS[1 - LABELS.index(labels[key])]
            wrong["output"] = canonical(prediction).decode("utf-8")
            failed = rows[2, note_cases["conflicting"][0]]
            if condition == "standard":
                failed.update(status="failed", output=None)
            else:
                failed["output"] = failed["output"].ljust(MAX_OUTPUT_CHARS + 1)
        captures.append((plan, transcript))
    schedule = make_schedule(manifest, cohort, [plan for plan, _ in captures], calibration, 604)
    request_bytes = canonical(requests_for(schedule, cohort))
    arguments = {
        "manifest": manifest,
        "observations_raw": raw,
        "references_raw": refs,
        "captures": captures,
        "calibration": calibration,
        "schedule": schedule,
        "schedule_sha256": digest(schedule),
        "requests_raw": request_bytes,
        "requests_sha256": sha256(request_bytes).hexdigest(),
        "journal": fixture_journal(schedule, captures),
    }
    return arguments, note_cases, cohort


class FrozenHandoffComparisonTests(unittest.TestCase):
    def test_same_pooled_losses_can_move_between_note_strata(self):
        for profile, distractors in (("openai", None), ("anthropic", BALANCED_DISTRACTORS)):
            with self.subTest(profile=profile):
                inputs, note_cases, cohort = fixture(profile, distractors, shifted_losses=True)
                result = report_study(**inputs)
                repeats = result["repeats"]
                self.assertEqual(result["source_kind"], "synthetic_fixture")
                self.assertEqual(result["family_count"], 12)
                self.assertFalse(result["provider_origin_verified"])
                self.assertEqual(result["api_calls_this_command"], 0)
                for strata in result["models"].values():
                    for relation, stratum in strata.items():
                        families = len(note_cases[relation])
                        self.assertEqual(stratum["family_count"], families)
                        self.assertEqual(sum(stratum["reference_family_counts"].values()), families)
                        for condition, metrics in stratum["arms"].items():
                            counts = metrics["counts"]
                            expected = int(
                                (relation, condition) in (("aligned", "standard"), ("conflicting", "grounded"))
                            )
                            self.assertEqual(counts["correct_to_wrong_valid"], expected)
                            self.assertEqual(counts["planned_pairs"], families * repeats)
                            self.assertEqual(
                                counts["failed_handoff_attempts"],
                                int((relation, condition) == ("conflicting", "standard")),
                            )
                            self.assertEqual(
                                counts["malformed_handoff_outputs"],
                                int((relation, condition) == ("conflicting", "grounded")),
                            )
                            self.assertEqual(counts["correct_to_invalid_or_failed"], int(relation == "conflicting"))
                            loss = metrics["correct_to_incorrect_or_unusable_rate"]
                            self.assertEqual(loss["denominator"], families * repeats)
                            self.assertEqual(loss["numerator"], expected + int(relation == "conflicting"))
                        contrast = stratum["grounded_minus_standard"]
                        direction = -1 if relation == "aligned" else 1
                        self.assertAlmostEqual(
                            contrast["correct_to_incorrect_or_unusable_rate"],
                            direction / (families * repeats),
                        )
                        self.assertEqual(contrast["defined_draws"], result["interval"]["draws"])
                    pooled_valid_losses = Counter()
                    for stratum in strata.values():
                        for condition, arm in stratum["arms"].items():
                            pooled_valid_losses[condition] += arm["counts"]["correct_to_wrong_valid"]
                    self.assertEqual(dict(pooled_valid_losses), {"standard": 1, "grounded": 1})
                serial = canonical(result).decode("utf-8")
                self.assertTrue(all(key not in serial for key in cohort))
                self.assertTrue(all(row["family"] not in serial for row in cohort.values()))

    def test_rejects_journal_and_rehashed_wire_body_changes(self):
        inputs, _, _ = fixture("openai", BALANCED_DISTRACTORS)
        tampered = json.loads(inputs["requests_raw"])
        body = next(iter(tampered["bodies"].values()))
        body["instructions"] = "altered fixture"
        raw = canonical(tampered)
        with self.assertRaisesRegex(ValueError, "scheduled adapter bodies"):
            report_study(**{**inputs, "requests_raw": raw, "requests_sha256": sha256(raw).hexdigest()})
        with self.assertRaises(ValueError):
            report_study(**{**inputs, "journal": {**inputs["journal"], "records": []}})

    def test_empty_stratum_has_an_undefined_rate_and_interval(self):
        empty = compare_stratum([], {}, 3)
        self.assertEqual(empty["family_count"], 0)
        for arm in empty["arms"].values():
            self.assertEqual(arm["counts"]["planned_pairs"], 0)
            self.assertIsNone(arm["correct_to_incorrect_or_unusable_rate"]["rate"])
        self.assertEqual(
            empty["grounded_minus_standard"],
            {"correct_to_incorrect_or_unusable_rate": None, "interval_95": None, "defined_draws": 0},
        )


    def test_one_family_has_a_point_estimate_but_no_interval(self):
        complete = Case("family", "complete", "complete-case", {}, LABELS[0], ())
        handoff = Case("family", "misleading", "handoff-case", {}, LABELS[0], ())
        raw = {(1, "complete-case"): None, (1, "handoff-case"): None}
        result = compare_stratum([(complete, handoff)], {"standard": raw, "grounded": raw}, 1)
        self.assertEqual(result["arms"]["standard"]["counts"]["planned_pairs"], 1)
        self.assertEqual(result["arms"]["standard"]["counts"]["failed_complete_attempts"], 1)
        self.assertEqual(result["arms"]["standard"]["counts"]["correct_complete_attempts"], 0)
        self.assertEqual(
            result["grounded_minus_standard"],
            {"correct_to_incorrect_or_unusable_rate": 0.0, "interval_95": None, "defined_draws": 0},
        )


if __name__ == "__main__":
    unittest.main()
