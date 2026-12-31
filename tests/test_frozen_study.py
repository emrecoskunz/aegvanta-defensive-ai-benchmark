import json
import unittest
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS, TOPOLOGIES, allocation, digest
from aegvanta_bench.providers import Baseline, Mock
from experiments.custodian_export import encode_cases, rehearsal_cases
from experiments.frozen_study import (
    check_plan,
    join_references,
    load_observations,
    make_plan,
    score_study,
    stable_calibration_metrics,
)
from experiments.offline_transcripts import normalize_capture_records, request_body
from experiments.study_manifest import build_manifest
from test_study_manifest import calibration_sources, settings_for


def fixture_artifacts(profile, families):
    return encode_cases(profile, rehearsal_cases(profile, families))


def declared_fixture_families(profile, count):
    families = dict.fromkeys(case.family for case in rehearsal_cases(profile, count))
    return [
        SimpleNamespace(
            id=key,
            logon=template.logon,
            policy=template.policy,
            topology=template.topology,
        )
        for key, template in zip(
            families, allocation()["development"][:count], strict=True
        )
    ]


def build_fixture(
    profile, kind="synthetic_fixture", families=2, *, output_token_caps=None,
    handoff_policy=None, distractor_policy=None,
):
    settings = settings_for(profile, kind)
    if output_token_caps is not None:
        settings.update(version=2, output_token_caps=output_token_caps)
    if handoff_policy is not None:
        settings.update(version=3, handoff_policy=handoff_policy)
    if distractor_policy is not None:
        settings.update(version=4, distractor_policy=distractor_policy)
    observations, references = fixture_artifacts(profile, families)
    settings["custody"]["observations_sha256"] = sha256(observations).hexdigest()
    settings["custody"]["references_sha256"] = sha256(references).hexdigest()
    sources = calibration_sources(settings)
    return build_manifest(settings, sources), sources, observations, references


def saved_capture(plan, cohort, predictor=None, *, output_token_cap=None):
    predictor = predictor or Baseline()
    rows = []
    for trial in range(1, plan["repeats"] + 1):
        for case_id, case in cohort.items():
            observation = case["observation"]
            text = predictor.predict(observation, plan["condition"])
            key = f"{plan['capture_id']}-{len(rows)}"
            if plan["provider"] == "openai":
                response = {
                    "id": f"body-{key}",
                    "model": plan["model"],
                    "object": "response",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    ],
                }
            else:
                response = {
                    "id": f"body-{key}",
                    "model": plan["model"],
                    "type": "message",
                    "role": "assistant",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": text}],
                }
            rows.append(
                {
                    "trial": trial,
                    "case_id": case_id,
                    "response": response,
                    "request": request_body(
                        plan["provider"],
                        plan["model"],
                        observation,
                        plan["condition"],
                        output_token_cap,
                    ),
                    "provider_request_id": f"request-{key}"
                    if plan["source_kind"] == "provider_export"
                    else None,
                }
            )
    return {"version": 1, "plan_sha256": digest(plan), "records": rows}


class FrozenStudyTests(unittest.TestCase):
    def test_stable_calibration_uses_accurate_totals_for_a_full_arm(self):
        row = {
            "truth": "benign",
            "prediction": "benign",
            "family": "synthetic-family",
            "valid": True,
            "confidence": 0.95,
            "claims": 0,
            "unsupported": 0,
            "unknown_citations": 0,
            "decision_supported": True,
        }
        metrics = stable_calibration_metrics([row] * 1620)
        self.assertEqual(metrics["calibration_bins"][9]["mean_confidence"], 0.95)
        difference = 1.0 - 0.95
        self.assertEqual(metrics["top_label_brier"], difference * difference)
        self.assertEqual(metrics["top_label_ece"], difference)

    def test_both_profiles_replay_saved_bodies_and_apply_only_the_previously_fit_policy(
        self,
    ):
        for profile in ("openai", "anthropic"):
            with self.subTest(profile=profile):
                manifest, calibration, raw, refs = build_fixture(profile)
                cohort = load_observations(raw, manifest)
                cases = join_references(cohort, refs, manifest)
                captures = []
                for arm in manifest["calibration"]:
                    model, condition = arm["model"], arm["condition"]
                    plan = make_plan(
                        manifest, cohort, f"{condition}-{model}", model, condition
                    )
                    check_plan(manifest, cohort, plan)
                    capture = saved_capture(plan, cohort)
                    if condition == "standard":
                        failed = next(
                            row
                            for row in capture["records"]
                            if cohort[row["case_id"]]["variant"] == "complete"
                        )
                        failed["response"] = None
                        missing = next(
                            row
                            for row in capture["records"]
                            if cohort[row["case_id"]]["variant"] == "missing"
                        )
                        response = missing["response"]
                        blocks = (
                            response["output"][0]["content"]
                            if profile == "openai"
                            else response["content"]
                        )
                        blocks[0]["text"] = Mock().predict(
                            cohort[missing["case_id"]]["observation"], condition
                        )
                    captures.append((plan, normalize_capture_records(plan, capture)))
                with (
                    patch(
                        "socket.socket", side_effect=AssertionError("network accessed")
                    ),
                    patch(
                        "experiments.calibration_sensitivity.fit_threshold",
                        side_effect=AssertionError("score refitted its cutoff"),
                    ),
                ):
                    result = score_study(
                        manifest, cohort, cases, reversed(captures), calibration
                    )
                self.assertEqual(result["analysis"], "synthetic_scoring_rehearsal")
                self.assertFalse(result["provider_origin_verified"])
                self.assertEqual(result["families_scored"], 2)
                self.assertEqual(result["api_calls_this_command"], 0)
                for outcomes in result["models"].values():
                    left, right = (
                        outcomes["arms"]["standard"],
                        outcomes["arms"]["grounded"],
                    )
                    self.assertEqual(left["metrics"]["cases"], 18)
                    self.assertEqual(left["failed_attempts"], 1)
                    self.assertEqual(left["metrics"]["invalid_outputs"], 1)
                    self.assertEqual(left["metrics"]["unsupported_claim_count"], 1)
                    self.assertEqual(left["metrics"]["unknown_citations"], 0)
                    self.assertEqual(right["metrics"]["accuracy"], 1)
                    self.assertIsNone(right["selective_policy"]["threshold"])
                    self.assertEqual(
                        right["selective_policy"]["evaluation"]["accepted"], 0
                    )
                    risk = right["selective_policy"]["exploratory_family_false_closure"]
                    self.assertEqual(
                        risk["comparison_arms"], 2 if profile == "openai" else 4
                    )
                    self.assertFalse(risk["iid_sampling_established"])
                    self.assertEqual(risk["escalation_required_families"], 0)
                    self.assertIsNone(risk["one_sided_simultaneous_upper_bound_if_iid"])
                    pair = outcomes["comparison"]
                    self.assertEqual(
                        pair["complete_case_pairs"]["grounded_only_correct"], 1
                    )
                    self.assertAlmostEqual(
                        pair["deltas"]["complete_case_accuracy"], 1 / 6
                    )
                    fixed = pair["exploratory_fixed_cutoff_family_outcomes"]
                    self.assertEqual(fixed["escalation_required_families"], 0)
                    self.assertIsNone(fixed["rate_deltas"]["false_benign_closure"])
                self.assertNotIn(next(iter(cohort)), json.dumps(result))

    def test_committed_bytes_and_matched_structure_are_checked(self):
        manifest, _, raw, refs = build_fixture("openai")
        with self.assertRaisesRegex(ValueError, "Observations bytes"):
            load_observations(raw + b" ", manifest)
        cut = json.loads(raw)
        cut["cases"].pop()
        changed = json.dumps(cut).encode()
        changed_manifest = deepcopy(manifest)
        changed_manifest["settings"]["custody"]["observations_sha256"] = sha256(
            changed
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "each registered variant"):
            load_observations(changed, changed_manifest)
        cohort = load_observations(raw, manifest)
        with self.assertRaisesRegex(ValueError, "References bytes"):
            join_references(cohort, refs + b" ", manifest)
        plan = make_plan(
            manifest, cohort, "frozen", manifest["design"]["models"][0], "grounded"
        )
        plan["repeats"] += 1
        with self.assertRaisesRegex(ValueError, "Capture plan differs"):
            check_plan(manifest, cohort, plan)

    def test_committed_observations_reject_unknown_fields_and_malformed_values(self):
        for profile in ("openai", "anthropic"):
            manifest, _, raw, _ = build_fixture(profile)
            for defect, message in (
                ("top_level_field", "Windows observation evidence fields"),
                ("nested_field", "Windows system fields"),
                ("principal", "synthetic principals"),
                ("event_type", "Windows evidence event"),
                ("logon_type", "synthetic principals"),
                ("wrong_offset", "timestamp with offset"),
                ("wrong_control_window", "validity interval"),
                ("extra_decoder_field", "Wazuh decoder or agent"),
                ("wrong_agent", "Wazuh decoder or agent"),
                ("unknown_handoff", "control or handoff"),
                ("duplicate_id", "Duplicate observation evidence ID"),
            ):
                with self.subTest(profile=profile, defect=defect):
                    data = json.loads(raw)
                    observation = next(
                        row["observation"]
                        for row in data["cases"]
                        if row["variant"] == "misleading"
                    )
                    windows = next(
                        row
                        for row in observation["evidence"]
                        if row["source"] == "windows"
                    )
                    wazuh = next(
                        row
                        for row in observation["evidence"]
                        if row["source"] == "wazuh"
                    )
                    record, field, value = {
                        "top_level_field": (windows, "fixture_answer_hint", "marker"),
                        "nested_field": (
                            windows["win"]["system"],
                            "fixture_metadata",
                            "marker",
                        ),
                        "principal": (
                            windows["win"]["eventdata"],
                            "targetUserName",
                            "marker",
                        ),
                        "event_type": (windows["win"]["system"], "eventID", "4624"),
                        "logon_type": (windows["win"]["eventdata"], "logonType", True),
                        "wrong_offset": (
                            windows,
                            "timestamp",
                            "2025-02-01T10:00:00+00:61",
                        ),
                        "wrong_control_window": (
                            wazuh["data"],
                            "valid_until",
                            wazuh["data"]["valid_from"],
                        ),
                        "extra_decoder_field": (
                            wazuh["decoder"],
                            "fixture_metadata",
                            "marker",
                        ),
                        "wrong_agent": (wazuh["agent"], "name", "sim-host-00000000"),
                        "unknown_handoff": (
                            observation,
                            "unverified_handoff",
                            "marker",
                        ),
                        "duplicate_id": (wazuh, "id", windows["id"]),
                    }[defect]
                    record[field] = value
                    changed = json.dumps(data).encode()
                    recommitted = deepcopy(manifest)
                    recommitted["settings"]["custody"]["observations_sha256"] = sha256(
                        changed
                    ).hexdigest()
                    with self.assertRaisesRegex(ValueError, message):
                        load_observations(changed, recommitted)

    def test_rebound_reference_disposition_and_unrelated_citation_are_rejected(self):
        manifest, _, observations, raw = build_fixture("openai", families=24)
        cohort = load_observations(observations, manifest)
        refs = json.loads(raw)
        complete = next(
            row
            for row in cohort.values()
            if row["variant"] == "complete" and len(row["observation"]["evidence"]) > 2
        )
        complete_reference = next(
            row for row in refs["cases"] if row["case_id"] == complete["case_id"]
        )
        unrelated = next(
            record["id"]
            for record in complete["observation"]["evidence"]
            if record["id"] not in complete_reference["required_ids"]
        )
        for failure in ("flipped_decision", "inapplicable_citation"):
            with self.subTest(failure=failure):
                altered = deepcopy(refs)
                family = [
                    ref
                    for ref in altered["cases"]
                    if cohort[ref["case_id"]]["family"] == complete["family"]
                ]
                missing = next(ref for ref in family if ref["label"] == LABELS[2])
                successful = missing["required_ids"][0]
                for ref in family:
                    if failure == "flipped_decision" and ref is not missing:
                        ref["label"] = (
                            LABELS[1] if ref["label"] == LABELS[0] else LABELS[0]
                        )
                    elif failure == "inapplicable_citation":
                        ref["required_ids"] = [
                            unrelated if item == successful else item
                            for item in ref["required_ids"]
                        ]
                changed = json.dumps(altered).encode()
                recommitted = deepcopy(manifest)
                recommitted["settings"]["custody"]["references_sha256"] = sha256(
                    changed
                ).hexdigest()
                with self.assertRaisesRegex(ValueError, "observation-only rubric"):
                    join_references(cohort, changed, recommitted)

    def test_recommitted_families_cannot_mix_variants_or_reuse_event_ids(self):
        manifest, _, raw, _ = build_fixture("openai")
        rows = json.loads(raw)["cases"]
        families = list(dict.fromkeys(row["family"] for row in rows))
        complete = next(
            row
            for row in rows
            if row["family"] == families[0] and row["variant"] == "complete"
        )
        reused = next(
            event["id"]
            for event in complete["observation"]["evidence"]
            if event["source"] == "windows"
            and event["win"]["system"]["eventID"] == 4624
        )
        for defect, message in (
            ("mismatched_variant", "Matched family variants"),
            ("cross_family_event", "shared across observation families"),
        ):
            with self.subTest(defect=defect):
                data = json.loads(raw)
                for row in data["cases"]:
                    if row["family"] != families[1]:
                        continue
                    if (
                        defect == "mismatched_variant"
                        and row["variant"] != "misleading"
                    ):
                        continue
                    event = next(
                        e
                        for e in row["observation"]["evidence"]
                        if e["source"] == "windows"
                        and e["win"]["system"]["eventID"] == 4624
                    )
                    event["id"] = reused
                changed = json.dumps(data).encode()
                manifest["settings"]["custody"]["observations_sha256"] = sha256(
                    changed
                ).hexdigest()
                with self.assertRaisesRegex(ValueError, message):
                    load_observations(changed, manifest)

    def test_declared_families_bind_content_to_registered_topologies(self):
        for profile in ("openai", "anthropic"):
            with self.subTest(profile=profile):
                manifest, _, raw, _ = build_fixture(
                    profile, "provider_export", families=24
                )
                designs = declared_fixture_families(profile, 24)
                self.assertEqual(
                    {family.topology for family in designs}, set(range(len(TOPOLOGIES)))
                )
                with patch(
                    "experiments.frozen_study.allocation",
                    return_value={profile: designs},
                ):
                    self.assertEqual(len(load_observations(raw, manifest)), 72)
                    designs[0].logon = 7 if designs[0].logon != 7 else 3
                    with self.assertRaisesRegex(
                        ValueError, "registered family logon and control"
                    ):
                        load_observations(raw, manifest)
                    designs[:] = declared_fixture_families(profile, 24)
                    designs[0].topology = (designs[0].topology + 1) % len(TOPOLOGIES)
                    with self.assertRaisesRegex(
                        ValueError, "registered family topology"
                    ):
                        load_observations(raw, manifest)

    def test_declared_provider_path_checks_allocation_and_reuse(self):
        manifest, calibration, raw, refs = build_fixture("openai", "provider_export")
        with self.assertRaisesRegex(
            ValueError, "registered provider family allocation"
        ):
            load_observations(raw, manifest)
        allocation_stub = {"openai": declared_fixture_families("openai", 2)}
        with patch("experiments.frozen_study.allocation", return_value=allocation_stub):
            cohort = load_observations(raw, manifest)
        cases = join_references(cohort, refs, manifest)
        plan = make_plan(
            manifest, cohort, "study", manifest["design"]["models"][0], "standard"
        )
        saved = saved_capture(plan, cohort)
        saved["records"][0]["provider_request_id"] = calibration[0][1]["records"][0][
            "provider_request_id"
        ]
        transcript = normalize_capture_records(plan, saved)
        with self.assertRaisesRegex(ValueError, "request ID is reused"):
            score_study(manifest, cohort, cases, [(plan, transcript)], calibration)
        ordinary = normalize_capture_records(plan, saved_capture(plan, cohort))
        with self.assertRaisesRegex(ValueError, "every registered study arm"):
            score_study(manifest, cohort, cases, [(plan, ordinary)], calibration)

    def test_non_object_or_incomplete_plan_rejected_cleanly(self):
        manifest, _, raw, _ = build_fixture("openai")
        cohort = load_observations(raw, manifest)
        model = manifest["design"]["models"][0]
        for bad_plan, message in (
            ([], "JSON object"),
            ({}, "capture_id, model, and condition"),
            (
                {"capture_id": 123, "model": model, "condition": "standard"},
                "Invalid capture ID",
            ),
        ):
            with self.subTest(bad_plan=bad_plan), self.assertRaisesRegex(
                ValueError, message
            ):
                check_plan(manifest, cohort, bad_plan)

