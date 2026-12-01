import json
import unittest
from copy import deepcopy
from itertools import product
from unittest.mock import patch

from aegvanta_bench.dataset import digest, pilot_cases
from experiments.capture_calibration import fit_capture
from experiments.offline_transcripts import fixture_transcript, make_plan
from experiments.study_budget import plan_study
from experiments.study_manifest import build_manifest, check_separation, verify_manifest


def settings_for(profile, kind="synthetic_fixture"):
    return {
        "version": 1,
        "study_id": f"{profile}-fixture",
        "profile": profile,
        "source_kind": kind,
        "recorded_at_utc": "2026-12-01T00:00:00Z",
        "evaluator_revision": "a" * 40,
        "calibration_repeats": 2,
        "custody": {
            key: digest("fixture", profile, key)
            for key in (
                "custodian_record_sha256",
                "seed_commitment_sha256",
                "observations_sha256",
                "references_sha256",
            )
        },
        "semantic_review_plan_sha256": digest("placeholder-review-plan", profile),
    }


def calibration_sources(settings):
    profile = settings["profile"]
    design = plan_study(profile)
    kind = settings["source_kind"]
    sources = []
    for index, (model, condition) in enumerate(
        product(design["models"], design["conditions"])
    ):
        args = (
            f"capture-{index}",
            profile,
            model,
            condition,
            settings["calibration_repeats"],
        )
        cap = settings.get("output_token_caps", {}).get(model)
        plan = make_plan(kind, *args, partition="calibration", output_token_cap=cap)
        fixture = make_plan(
            "synthetic_fixture", *args, partition="calibration", output_token_cap=cap
        )
        transcript = fixture_transcript(fixture, partition="calibration")
        transcript["plan_sha256"] = digest(plan)
        if kind == "provider_export":
            for slot, row in enumerate(transcript["records"]):
                row["provider_request_id"] = f"fictional-request-{index}-{slot}"
        sources.append((plan, transcript, fit_capture(plan, transcript)))
    return sources


class StudyManifestTests(unittest.TestCase):
    def test_both_profiles_bind_all_registered_arms_using_only_public_calibration(self):
        verified = {}
        cases = pilot_cases("calibration")

        def calibration_only(partition):
            self.assertEqual(partition, "calibration")
            return cases

        for profile, family_count, arms, main_calls in (
            ("openai", 180, 2, 3240),
            ("anthropic", 120, 4, 4320),
        ):
            with self.subTest(profile=profile):
                settings = settings_for(profile)
                sources = calibration_sources(settings)
                with (
                    patch(
                        "experiments.offline_transcripts.pilot_cases",
                        side_effect=calibration_only,
                    ),
                    patch(
                        "aegvanta_bench.run.read_seed",
                        side_effect=AssertionError("seed read"),
                    ),
                    patch(
                        "socket.socket", side_effect=AssertionError("network accessed")
                    ),
                ):
                    manifest = build_manifest(settings, sources)
                    restored = json.loads(json.dumps(manifest))
                    self.assertEqual(
                        verify_manifest(restored, settings, reversed(sources)),
                        manifest["manifest_sha256"],
                    )
                self.assertEqual(
                    manifest["design"]["held_out_family_count"], family_count
                )
                self.assertEqual(manifest["design"]["main_calls"], main_calls)
                self.assertEqual(len(manifest["calibration"]), arms)
                self.assertEqual(manifest["design"]["calibration"]["calls"], arms * 36)
                self.assertEqual(
                    manifest["metrics"]["primary"], "unsupported_assertion_rate"
                )
                self.assertEqual(manifest["verification"]["held_out_cases_loaded"], 0)
                self.assertFalse(manifest["verification"]["execution_authorized"])
                verified[profile] = manifest
        self.assertNotEqual(
            verified["openai"]["manifest_sha256"],
            verified["anthropic"]["manifest_sha256"],
        )
        separation = check_separation(verified["openai"], verified["anthropic"])
        self.assertFalse(separation["dataset_disjointness_verified"])
        anthropic = deepcopy(verified["anthropic"])
        shared = verified["openai"]["settings"]["custody"]["seed_commitment_sha256"]
        anthropic["settings"]["custody"]["seed_commitment_sha256"] = shared
        anthropic.pop("manifest_sha256")
        anthropic["manifest_sha256"] = digest(anthropic)
        with self.assertRaisesRegex(ValueError, "reuse a declared seed"):
            check_separation(verified["openai"], anthropic)

    def test_custody_metrics_and_calibration_integrity(self):
        settings = settings_for("openai")
        sources = calibration_sources(settings)
        with self.assertRaisesRegex(ValueError, "coverage is incomplete"):
            build_manifest(settings, sources[:1])
        with self.assertRaisesRegex(ValueError, "each registered"):
            build_manifest(settings, [sources[0], sources[0]])
        manifest = build_manifest(settings, sources)
        manifest["verification"]["execution_authorized"] = True
        manifest.pop("manifest_sha256")
        manifest["manifest_sha256"] = digest(manifest)
        with self.assertRaisesRegex(ValueError, "Manifest differs"):
            verify_manifest(manifest, settings, sources)
        wrong_receipt = deepcopy(sources)
        wrong_receipt[0][2]["in_sample"]["threshold"] = 0
        with self.assertRaisesRegex(ValueError, "Fit receipt differs"):
            build_manifest(settings, wrong_receipt)
        settings["custody"]["references_sha256"] = settings["custody"][
            "observations_sha256"
        ]
        with self.assertRaisesRegex(ValueError, "commitments must be distinct"):
            build_manifest(settings, sources)

    def test_declared_provider_arms_cannot_reuse_receipts_or_publish_request_ids(self):
        settings = settings_for("openai", "provider_export")
        sources = calibration_sources(settings)
        manifest = build_manifest(settings, sources)
        self.assertFalse(manifest["verification"]["provider_origin_verified"])
        self.assertNotIn("fictional-request-", json.dumps(manifest))
        plan, transcript, _ = sources[1]
        transcript["records"][0]["provider_request_id"] = sources[0][1]["records"][0][
            "provider_request_id"
        ]
        sources[1] = plan, transcript, fit_capture(plan, transcript)
        with self.assertRaisesRegex(ValueError, "reuse a provider request ID"):
            build_manifest(settings, sources)
