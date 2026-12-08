import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import digest
from experiments.capture_calibration import fit_capture, transfer_capture
from experiments.frozen_study import check_plan, load_observations, make_plan
from experiments.offline_transcripts import (
    OUTPUT_FIELDS,
    check_plan_pair,
    fixture_transcript,
    make_plan as make_pilot_plan,
    normalize_capture,
    normalize_capture_records,
    pilot_requests,
    read_json,
)
from experiments.request_budget import audit
from experiments.study_budget import plan_study
from experiments.study_manifest import build_manifest, verify_manifest
from test_frozen_study import build_fixture, saved_capture
from test_request_budget import prepare_fixture
from test_study_manifest import calibration_sources, settings_for


def fixture_caps(profile):
    return dict(zip(plan_study(profile)["models"], (256, 768)))


class StudyOutputCapTests(unittest.TestCase):
    def test_both_profiles_bind_caps_from_pilot_through_prepared_requests_and_budget(
        self,
    ):
        for profile, count in (("openai", 3240), ("anthropic", 4320)):
            with (
                self.subTest(profile=profile),
                TemporaryDirectory() as folder,
                patch("socket.socket", side_effect=AssertionError("Network accessed")),
                patch(
                    "aegvanta_bench.run.read_seed",
                    side_effect=AssertionError("Seed read"),
                ),
            ):
                caps = fixture_caps(profile)
                directory, receipt, assumptions = prepare_fixture(
                    profile, folder, output_token_caps=caps
                )
                schedule = read_json(directory / "schedule.json")
                bodies = read_json(directory / "requests.json")["bodies"]
                field = OUTPUT_FIELDS[profile]
                self.assertEqual(schedule["output_token_caps"], caps)
                self.assertEqual(len(schedule["slots"]), count)
                for slot in schedule["slots"]:
                    self.assertEqual(
                        bodies[slot["request_sha256"]][field], caps[slot["model"]]
                    )
                for model, cap in caps.items():
                    assumptions["models"][model]["output_token_cap"] = cap
                report = audit(
                    schedule,
                    receipt["schedule_sha256"],
                    (directory / "requests.json").read_bytes(),
                    receipt["requests_sha256"],
                    assumptions,
                    2,
                )
                self.assertTrue(report["main_output_limits_verified"])
                self.assertFalse(report["execution_authorized"])

    def test_caps_are_required_to_match_each_pilot_arm_and_saved_body(self):
        settings = settings_for("openai")
        settings.update(version=2, output_token_caps=fixture_caps("openai"))
        sources = calibration_sources(settings)
        plan, _, fit = sources[0]
        self.assertEqual(plan["version"], 2)
        self.assertEqual(fit["output_token_cap"], 256)
        emitted = pilot_requests(plan, partition="calibration")
        self.assertEqual(emitted["plan_sha256"], digest(plan))
        self.assertEqual(
            {case_id: digest(body) for case_id, body in emitted["bodies"].items()},
            plan["requests"],
        )

        records = [
            {
                "trial": trial,
                "case_id": case_id,
                "request": body,
                "provider_request_id": None,
                "response": None,
            }
            for trial in (1, 2)
            for case_id, body in emitted["bodies"].items()
        ]
        capture = {"version": 1, "plan_sha256": digest(plan), "records": records}
        normalized = normalize_capture(plan, capture, partition="calibration")
        self.assertEqual(fit_capture(plan, normalized)["failed_attempts"], 36)
        records[0]["request"] = dict(records[0]["request"])
        del records[0]["request"]["max_output_tokens"]
        with self.assertRaisesRegex(ValueError, "Request digest disagrees"):
            normalize_capture(plan, capture, partition="calibration")

        manifest = build_manifest(settings, sources)
        self.assertEqual(
            verify_manifest(manifest, settings, sources), manifest["manifest_sha256"]
        )
        changed = deepcopy(settings)
        changed["output_token_caps"][plan["model"]] = 257
        with self.assertRaisesRegex(ValueError, "Calibration output token cap"):
            build_manifest(changed, sources)
        changed["output_token_caps"][plan["model"]] = 15
        with self.assertRaisesRegex(ValueError, "integer of at least 16"):
            build_manifest(changed, sources)

    def test_cap_changes_in_same_model_are_rejected_in_comparison_and_final_capture(
        self,
    ):
        profile = "anthropic"
        caps = fixture_caps(profile)
        manifest, calibration, observations, _ = build_fixture(
            profile, output_token_caps=caps
        )
        cohort = load_observations(observations, manifest)
        pilot_plan, transcript, fit = calibration[0]
        model = pilot_plan["model"]
        cap = caps[model]
        development = make_pilot_plan(
            "synthetic_fixture",
            "development",
            profile,
            model,
            pilot_plan["condition"],
            1,
            output_token_cap=cap + 1,
        )
        standard = make_pilot_plan(
            "synthetic_fixture",
            "standard-development",
            profile,
            model,
            "standard",
            1,
            output_token_cap=cap,
        )
        grounded = make_pilot_plan(
            "synthetic_fixture",
            "grounded-development",
            profile,
            model,
            "grounded",
            1,
            output_token_cap=cap + 1,
        )
        with self.assertRaisesRegex(ValueError, "output_token_cap"):
            check_plan_pair(standard, grounded)
        with self.assertRaisesRegex(ValueError, "output_token_cap"):
            transfer_capture(
                fit,
                pilot_plan,
                transcript,
                development,
                fixture_transcript(development),
            )

        final = make_plan(manifest, cohort, "final", model, pilot_plan["condition"])
        check_plan(manifest, cohort, final)
        capture = saved_capture(final, cohort, output_token_cap=cap)
        normalized = normalize_capture_records(final, capture)
        self.assertEqual(len(normalized["records"]), 18)
        capture["records"][0]["request"]["max_tokens"] = cap + 1
        with self.assertRaisesRegex(ValueError, "Request digest disagrees"):
            normalize_capture_records(final, capture)
