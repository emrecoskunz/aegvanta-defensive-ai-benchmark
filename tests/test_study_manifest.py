import json
import subprocess
import sys
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import canonical, digest, pilot_cases
from experiments.capture_calibration import fit_capture
from experiments.custodian_export import encode_cases, rehearsal_cases
from experiments.offline_transcripts import fixture_transcript, make_plan
from experiments.study_budget import plan_study
from experiments.study_manifest import (
    build_manifest,
    check_manifest_digest,
    check_separation,
    check_settings,
    observation_contents,
    verify_manifest,
)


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
        handoff_policy = settings.get("handoff_policy")
        distractor_policy = settings.get("distractor_policy")
        plan = make_plan(
            kind, *args, partition="calibration", output_token_cap=cap,
            handoff_policy=handoff_policy,
            distractor_policy=distractor_policy,
        )
        fixture = make_plan(
            "synthetic_fixture", *args, partition="calibration", output_token_cap=cap,
            handoff_policy=handoff_policy,
            distractor_policy=distractor_policy,
        )
        transcript = fixture_transcript(fixture, partition="calibration")
        transcript["plan_sha256"] = digest(plan)
        if kind == "provider_export":
            for slot, row in enumerate(transcript["records"]):
                row["provider_request_id"] = f"fictional-request-{index}-{slot}"
        sources.append((plan, transcript, fit_capture(plan, transcript)))
    return sources


def rehearsal_observations(path, profile, families):
    raw, _ = encode_cases(profile, rehearsal_cases(profile, families))
    path.write_bytes(raw)
    return json.loads(raw)


def manifest_for_observations(path, profile, kind="synthetic_fixture"):
    settings = settings_for(profile, kind)
    settings["custody"]["observations_sha256"] = sha256(path.read_bytes()).hexdigest()
    return build_manifest(settings, calibration_sources(settings))


class ObservationSeparationTests(unittest.TestCase):
    def test_offset_format_does_not_hide_copied_pilot_or_cross_study_content(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            openai_path, anthropic_path = root / "openai.json", root / "anthropic.json"
            rehearsal_observations(openai_path, "openai", 180)
            anthropic = rehearsal_observations(anthropic_path, "anthropic", 120)
            original = sha256(anthropic_path.read_bytes()).hexdigest()
            offset = timezone(timedelta(hours=3))
            for case in anthropic["cases"]:
                for event in case["observation"]["evidence"]:
                    event["timestamp"] = datetime.fromisoformat(
                        event["timestamp"]
                    ).astimezone(offset).isoformat()
                    if event["source"] == "wazuh":
                        data = event["data"]
                        for field in ("valid_from", "valid_until"):
                            data[field] = datetime.fromisoformat(
                                data[field]
                            ).astimezone(offset).isoformat()
            anthropic_path.write_bytes(canonical(anthropic))
            self.assertNotEqual(sha256(anthropic_path.read_bytes()).hexdigest(), original)
            manifests = (
                manifest_for_observations(openai_path, "openai"),
                manifest_for_observations(anthropic_path, "anthropic"),
            )
            report = check_separation(
                *manifests, observation_paths=(openai_path, anthropic_path)
            )
            self.assertFalse(report["dataset_disjointness_verified"])
            self.assertEqual(
                report["observation_separation"]["observation_content_time_basis"],
                "utc_instant",
            )
            self.assertEqual(
                report["observation_separation"]["observation_content_overlap_counts"],
                {
                    "openai_public_pilot": 48,
                    "anthropic_public_pilot": 48,
                    "between_studies": 48,
                },
            )

    def test_a_different_validity_instant_remains_different_content(self):
        observation = next(
            case.observation for case in pilot_cases("development")
            if case.variant == "complete"
        )
        changed = deepcopy(observation)
        control = next(
            event["data"] for event in changed["evidence"] if event["source"] == "wazuh"
        )
        through = datetime.fromisoformat(control["valid_until"]) + timedelta(minutes=1)
        control["valid_until"] = through.isoformat()
        self.assertNotEqual(
            observation_contents([{"observation": observation}]),
            observation_contents([{"observation": changed}]),
        )

    def test_reports_rehearsal_content_reuse_despite_disjoint_identifiers(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / "openai.json", root / "anthropic.json"]
            rehearsal_observations(paths[0], "openai", 180)
            rehearsal_observations(paths[1], "anthropic", 120)
            openai = manifest_for_observations(paths[0], "openai")
            anthropic = manifest_for_observations(paths[1], "anthropic")
            with (
                patch("socket.socket", side_effect=AssertionError("Network accessed")),
                patch(
                    "aegvanta_bench.run.read_seed",
                    side_effect=AssertionError("Private seed accessed"),
                ),
                patch(
                    "experiments.frozen_study.join_references",
                    side_effect=AssertionError("Reference matching attempted"),
                ),
            ):
                result = check_separation(openai, anthropic, observation_paths=paths)
            proof = result["observation_separation"]
            self.assertFalse(result["dataset_disjointness_verified"])
            self.assertEqual(proof["source_kind"], "synthetic_fixture")
            self.assertTrue(proof["observation_identifiers_disjoint"])
            self.assertTrue(proof["disjoint_from_public_pilot_identifiers"])
            self.assertFalse(proof["observation_content_disjoint"])
            self.assertEqual(
                proof["observation_content_overlap_counts"],
                {
                    "openai_public_pilot": 48,
                    "anthropic_public_pilot": 48,
                    "between_studies": 48,
                },
            )
            self.assertFalse(proof["registered_family_membership_verified"])
            for profile, count in (("openai", 180), ("anthropic", 120)):
                item = proof["profiles"][profile]
                self.assertEqual(item["family_count"], count)
                self.assertEqual(item["case_count"], count * 3)
                self.assertGreater(item["distinct_evidence_ids"], 0)
            serialized = json.dumps(result)
            self.assertNotRegex(serialized, r"[CEF]-[0-9a-f]{12}")

    def test_studies_refuse_copied_content_even_if_evidence_ids_and_order_differ(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / "openai.json", root / "anthropic.json"]
            plans = (("openai", 180), ("anthropic", 120))
            rows = [
                rehearsal_observations(path, profile, count)["cases"]
                for path, (profile, count) in zip(paths, plans, strict=True)
            ]
            manifests = [
                manifest_for_observations(path, profile, "provider_export")
                for path, (profile, _) in zip(paths, plans, strict=True)
            ]
            renamed = json.loads(
                json.dumps(rows)
                .replace("sim-user-", "fixture-user-")
                .replace("sim-host-", "fixture-host-")
            )
            for row in renamed[1]:
                row["observation"]["evidence"].reverse()
            # Isolate the cross-file check from registered family allocation.
            # These are public development templates with fresh synthetic IDs.
            for source, expected in (
                (rows, "Study observations repeat public pilot content"),
                (renamed, "Provider studies repeat observation content"),
            ):
                with self.subTest(expected=expected):
                    cohorts = [
                        {row["case_id"]: row for row in cohort} for cohort in source
                    ]
                    with (
                        patch(
                            "experiments.frozen_study.load_observations",
                            side_effect=cohorts,
                        ),
                        self.assertRaisesRegex(ValueError, expected),
                    ):
                        check_separation(*manifests, observation_paths=paths)

            distinct = json.loads(
                json.dumps(renamed[1]).replace("fixture-host-", "other-fixture-host-")
            )
            with patch(
                "experiments.frozen_study.load_observations",
                side_effect=[
                    {row["case_id"]: row for row in renamed[0]},
                    {row["case_id"]: row for row in distinct},
                ],
            ):
                proof = check_separation(*manifests, observation_paths=paths)[
                    "observation_separation"
                ]
            self.assertTrue(proof["observation_content_disjoint"])
            self.assertEqual(
                set(proof["observation_content_overlap_counts"].values()), {0}
            )

    def test_distinct_commitments_cannot_hide_a_reused_identifier(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / "openai.json", root / "anthropic.json"]
            first = rehearsal_observations(paths[0], "openai", 2)["cases"][0]
            original = rehearsal_observations(paths[1], "anthropic", 2)
            openai = manifest_for_observations(paths[0], "openai")
            for kind in ("case", "family", "evidence", "pilot"):
                with self.subTest(kind=kind):
                    data = deepcopy(original)
                    row = data["cases"][0]
                    message = f"Provider studies reuse an observation {kind} ID"
                    if kind == "case":
                        row["case_id"] = first["case_id"]
                    elif kind == "family":
                        family = row["family"]
                        for case in data["cases"]:
                            if case["family"] == family:
                                case["family"] = first["family"]
                    else:
                        replacement = first["observation"]["evidence"][0]["id"]
                        if kind == "pilot":
                            replacement = pilot_cases("calibration")[0].observation[
                                "evidence"
                            ][0]["id"]
                            message = (
                                "Study observations reuse a public pilot evidence ID"
                            )
                        replaced = row["observation"]["evidence"][0]["id"]
                        for case in data["cases"]:
                            for event in case["observation"]["evidence"]:
                                if event["id"] == replaced:
                                    event["id"] = replacement
                    paths[1].write_bytes(canonical(data))
                    anthropic = manifest_for_observations(paths[1], "anthropic")
                    self.assertNotIn(
                        "observation_separation", check_separation(openai, anthropic)
                    )
                    with self.assertRaisesRegex(ValueError, message):
                        check_separation(openai, anthropic, observation_paths=paths)

    def test_rejects_wrong_design_and_mixed_sources_before_observation_reads(self):
        openai_settings, anthropic_settings = (
            settings_for(profile) for profile in ("openai", "anthropic")
        )
        openai = build_manifest(openai_settings, calibration_sources(openai_settings))
        anthropic = build_manifest(
            anthropic_settings, calibration_sources(anthropic_settings)
        )
        for changed_field, reason in (
            ("design", "registered provider study designs"),
            ("source", "matching capture sources"),
        ):
            manifest = deepcopy(anthropic)
            if changed_field == "design":
                manifest["design"]["variants"] = ["complete"]
            else:
                manifest["settings"]["source_kind"] = "provider_export"
            manifest.pop("manifest_sha256")
            manifest["manifest_sha256"] = digest(manifest)
            with (
                patch(
                    "experiments.study_manifest.read_json_bytes",
                    side_effect=AssertionError("Observations opened before validation"),
                ),
                self.assertRaisesRegex(ValueError, reason),
            ):
                check_separation(
                    openai, manifest, observation_paths=("first", "second")
                )

    def test_does_not_relabel_one_dataset_as_the_other_study(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / "openai.json", root / "anthropic.json"]
            rehearsal_observations(paths[0], "openai", 2)
            rehearsal_observations(paths[1], "anthropic", 2)
            openai = manifest_for_observations(paths[0], "openai")
            anthropic = manifest_for_observations(paths[1], "anthropic")
            with self.assertRaisesRegex(ValueError, "bytes differ"):
                check_separation(
                    openai, anthropic, observation_paths=list(reversed(paths))
                )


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
        for field in ("seed_commitment_sha256", "custodian_record_sha256"):
            with self.subTest(reused_field=field):
                anthropic = deepcopy(verified["anthropic"])
                shared = verified["openai"]["settings"]["custody"][field]
                anthropic["settings"]["custody"][field] = shared
                anthropic.pop("manifest_sha256")
                anthropic["manifest_sha256"] = digest(anthropic)
                with self.assertRaisesRegex(ValueError, "reuse a declared"):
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

    def test_check_manifest_digest_and_cli_reject_non_object_manifests(self):
        for bad in ([], "manifest", 123, None, {}):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "JSON object"):
                    check_manifest_digest(bad)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bad_manifest = root / "bad.json"
            bad_manifest.write_text("[]", encoding="utf-8")
            output = root / "separation.json"
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.study_manifest",
                    "check-separation",
                    "--openai",
                    str(bad_manifest),
                    "--anthropic",
                    str(bad_manifest),
                    "--out",
                    str(output),
                ],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(output.exists())

    def test_rejects_malformed_settings_and_manifest_structures_with_value_error(self):
        base = settings_for("openai")
        for key, bad_value in (
            ("profile", ["openai"]),
            ("source_kind", ["synthetic_fixture"]),
            ("study_id", 123),
            ("evaluator_revision", 123),
            ("recorded_at_utc", 123),
            ("semantic_review_plan_sha256", None),
        ):
            with self.subTest(key=key, bad_value=bad_value):
                invalid = deepcopy(base)
                invalid[key] = bad_value
                with self.assertRaises(ValueError):
                    check_settings(invalid)

        bad_custody = deepcopy(base)
        bad_custody["custody"]["observations_sha256"] = 123
        with self.assertRaises(ValueError):
            check_settings(bad_custody)

        empty_manifest = {"manifest_sha256": digest({})}
        with self.assertRaises(ValueError):
            check_separation(empty_manifest, empty_manifest)

        valid_manifest = build_manifest(base, calibration_sources(base))
        no_design = deepcopy(valid_manifest)
        no_design["design"] = []
        no_design.pop("manifest_sha256")
        no_design["manifest_sha256"] = digest(no_design)
        with self.assertRaises(ValueError):
            check_separation(no_design, no_design)

