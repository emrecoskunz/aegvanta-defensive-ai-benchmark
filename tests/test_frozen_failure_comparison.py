import json
import unittest
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import canonical
from experiments.frozen_failure_comparison import report_study
from experiments.frozen_study import load_observations, make_plan
from experiments.offline_transcripts import normalize_capture_records
from test_frozen_study import build_fixture, saved_capture
from test_study_output_caps import fixture_caps


def mark_truncation(row, provider):
    if provider == "openai":
        row["response"].update(
            status="incomplete", incomplete_details={"reason": "max_output_tokens"}
        )
    else:
        row["response"]["stop_reason"] = "max_tokens"


def fixture_comparison(directory, profile, families=2):
    caps = fixture_caps(profile)
    manifest, calibration, raw, _ = build_fixture(
        profile, families=families, output_token_caps=caps
    )
    cohort = load_observations(raw, manifest)
    captures = []
    for index, (model, condition) in enumerate(
        product(manifest["design"]["models"], manifest["design"]["conditions"])
    ):
        plan = make_plan(manifest, cohort, f"fixture-pair-{index}", model, condition)
        capture = saved_capture(plan, cohort, output_token_cap=caps[model])
        rows = capture["records"]
        mark_truncation(rows[0], profile)
        if condition == "standard":
            rows[1]["response"] = None
        else:
            mark_truncation(rows[3], profile)
            rows.reverse()
        path = Path(directory) / f"arm-{index}.json"
        encoded = canonical(capture)
        path.write_bytes(encoded)
        transcript = normalize_capture_records(plan, capture)
        transcript["records"].reverse()
        captures.append((plan, transcript, path, sha256(encoded).hexdigest()))
    return manifest, cohort, captures, calibration


class FrozenFailureComparisonTests(unittest.TestCase):
    def test_matched_transitions_include_all_repeated_slots_in_both_profiles(self):
        for profile in ("openai", "anthropic"):
            with self.subTest(profile=profile), TemporaryDirectory() as directory:
                manifest, cohort, captures, calibration = fixture_comparison(
                    directory, profile
                )
                with patch(
                    "socket.socket", side_effect=AssertionError("Network accessed")
                ):
                    report = report_study(
                        manifest, cohort, reversed(captures), calibration
                    )
                self.assertEqual(report["family_count"], 2)
                self.assertEqual(report["source_kind"], "synthetic_fixture")
                self.assertEqual(report["api_calls_this_command"], 0)
                self.assertFalse(report["provider_origin_verified"])
                self.assertEqual(
                    report["distinct_saved_response_body_count"],
                    35 * len(report["models"]),
                )
                for model in report["models"].values():
                    comparison = model["comparison"]
                    pairs = comparison["pairs_by_endpoint"]
                    self.assertEqual(
                        pairs["failed_attempt_rate"],
                        {
                            "both": 1,
                            "standard_only": 1,
                            "grounded_only": 1,
                            "neither": 15,
                        },
                    )
                    self.assertEqual(
                        pairs["output_token_limit_rate"],
                        {
                            "both": 1,
                            "standard_only": 0,
                            "grounded_only": 1,
                            "neither": 16,
                        },
                    )
                    self.assertEqual(comparison["deltas"]["failed_attempt_rate"], 0)
                    self.assertAlmostEqual(
                        comparison["deltas"]["output_token_limit_rate"], 1 / 18
                    )
                    self.assertAlmostEqual(
                        comparison["deltas"]["missing_saved_response_rate"], -1 / 18
                    )
                    interval = comparison["paired_intervals"]["output_token_limit_rate"]
                    self.assertEqual(
                        interval["defined_draws"],
                        manifest["metrics"]["interval"]["draws"],
                    )
                    self.assertAlmostEqual(interval["interval_95"][0], 0)
                    self.assertAlmostEqual(interval["interval_95"][1], 1 / 9)
                    for condition in ("standard", "grounded"):
                        for endpoint in comparison["endpoints"][condition].values():
                            self.assertEqual(endpoint["denominator"], 18)
                encoded = json.dumps(report)
                self.assertNotIn(next(iter(cohort)), encoded)
                self.assertNotIn(next(iter(cohort.values()))["family"], encoded)

    def test_incomplete_duplicate_and_changed_inputs_fail_closed(self):
        with TemporaryDirectory() as directory:
            manifest, cohort, captures, calibration = fixture_comparison(
                directory, "openai"
            )
            with self.assertRaisesRegex(ValueError, "every registered study arm"):
                report_study(manifest, cohort, captures[:1], calibration)
            with self.assertRaisesRegex(ValueError, "Duplicate study arm"):
                report_study(manifest, cohort, [captures[0]] * 2, calibration)
            path = captures[0][2]
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "recorded SHA-256"):
                report_study(manifest, cohort, captures, calibration)

    def test_same_saved_response_body_id_cannot_count_in_multiple_arms(self):
        for profile in ("openai", "anthropic"):
            with self.subTest(profile=profile), TemporaryDirectory() as directory:
                manifest, cohort, captures, calibration = fixture_comparison(
                    directory, profile
                )
                first_capture = json.loads(captures[0][2].read_bytes())
                body_id = next(
                    row["response"]["id"]
                    for row in first_capture["records"]
                    if row["response"] is not None
                )
                plan, transcript, path, _ = captures[-1]
                other_capture = json.loads(path.read_bytes())
                other_body = next(
                    row["response"]
                    for row in other_capture["records"]
                    if row["response"] is not None
                )
                other_body["id"] = body_id
                raw = canonical(other_capture)
                path.write_bytes(raw)
                captures[-1] = (plan, transcript, path, sha256(raw).hexdigest())
                with self.assertRaisesRegex(ValueError, "response body ID is reused"):
                    report_study(manifest, cohort, captures, calibration)
