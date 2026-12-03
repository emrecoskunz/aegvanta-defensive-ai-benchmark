import json
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import CONTROL_FIELDS, canonical, digest, pilot_cases
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.pilot_audit import read_evidence
from experiments.claim_review import build_claim_packet
from experiments.distractor_polarity import polarity_pairs
from experiments.frozen_acquisition import audit, make_schedule, prepare, requests_for
from experiments.frozen_claim_review import prepare_review
from experiments.frozen_observations import (
    BALANCED_DISTRACTORS,
    BALANCED_HANDOFF,
    SYNTHETIC_HANDOFFS,
)
from experiments.frozen_study import (
    join_references,
    load_observations,
    make_plan,
    score_study,
    study_request_observations,
)
from experiments.offline_transcripts import (
    make_plan as pilot_plan,
    normalize_capture_records,
    pilot_request_observations,
    pilot_requests,
)
from experiments.study_budget import plan_study
from experiments.study_manifest import build_manifest
from test_frozen_acquisition import fixture_journal
from test_frozen_study import build_fixture, saved_capture
from test_study_manifest import calibration_sources


def projected_pilot(cases):
    return pilot_request_observations(
        cases, BALANCED_HANDOFF, distractor_policy=BALANCED_DISTRACTORS
    )


def wire_observation(profile, body):
    text = body["input"] if profile == "openai" else body["messages"][0]["content"]
    return json.loads(text)["observation"]


def changed_event_id_type(*args, **kwargs):
    projected = deepcopy(study_request_observations(*args, **kwargs))
    logon = next(
        event for observation in projected.values() for event in observation["evidence"]
        if event["source"] == "windows" and event["win"]["system"]["eventID"] == 4624
    )
    logon["win"]["system"]["eventID"] = 4624.0
    return projected


def inverted_rank(*args, **kwargs):
    projected = deepcopy(study_request_observations(*args, **kwargs))
    for observation in projected.values():
        _, references = read_evidence(observation)
        for event in observation["evidence"]:
            if event["source"] == "wazuh" and event["id"] not in references:
                data = event["data"]
                field, permit, restrict = CONTROL_FIELDS[data["control"]]
                data[field] = restrict if data[field] == permit else permit
    return projected


def invert_handoffs(observations):
    opposites = dict(zip(SYNTHETIC_HANDOFFS, reversed(SYNTHETIC_HANDOFFS), strict=True))
    return {
        key: {
            **observation,
            "unverified_handoff": opposites.get(observation["unverified_handoff"]),
        }
        for key, observation in observations.items()
    }


class BalancedDistractorsTests(unittest.TestCase):
    def test_public_projection_is_order_and_legacy_state_independent(self):
        cases = pilot_cases("development")
        original_bytes = canonical([case.observation for case in cases])
        projected = projected_pilot(cases)
        self.assertEqual(projected, projected_pilot(list(reversed(cases))))
        self.assertEqual(original_bytes, canonical([case.observation for case in cases]))
        self.assertEqual(set(projected), {case.case_id for case in cases})
        _, cue = polarity_pairs(projected.values())
        self.assertEqual(cue["unanimous_distractor_families"], 18)
        self.assertEqual(cue["original_permitting_distractor_families"], 9)
        self.assertEqual(cue["original_restricting_distractor_families"], 9)
        self.assertLess(cue["original_inverse_matches_complete"], 18)

        flipped = deepcopy(cases)
        for original, alternate in zip(cases, flipped, strict=True):
            changed = projected[original.case_id]
            correct, applicable = read_evidence(original.observation)
            self.assertEqual(read_evidence(changed), (correct, applicable))
            for before, after, alternate_event in zip(
                original.observation["evidence"],
                changed["evidence"],
                alternate.observation["evidence"],
                strict=True,
            ):
                if before["source"] != "wazuh" or before["id"] in applicable:
                    self.assertEqual(before, after)
                    continue
                field, allow, deny = CONTROL_FIELDS[before["data"]["control"]]
                self.assertEqual(
                    before, {**after, "data": {**after["data"], field: before["data"][field]}}
                )
                alternate_event["data"][field] = (
                    deny if before["data"][field] == allow else allow
                )
        self.assertEqual(projected, projected_pilot(flipped))

    def test_v4_binds_prepared_evidence_to_calibration_capture_score_and_review(self):
        for profile in ("openai", "anthropic"):
            with self.subTest(profile=profile):
                self.exercise_profile(profile)

    def exercise_profile(self, profile):
        caps = dict.fromkeys(plan_study(profile)["models"], 512)
        manifest, calibration, raw, references = build_fixture(
            profile, families=8, output_token_caps=caps,
            handoff_policy=BALANCED_HANDOFF, distractor_policy=BALANCED_DISTRACTORS,
        )
        plan_raw = canonical({"version": 1, "trial": 1, "families": 8, "sampling_seed": 604})
        settings = {
            **manifest["settings"], "semantic_review_plan_sha256": sha256(plan_raw).hexdigest()
        }
        manifest = build_manifest(settings, calibration)
        legacy_calibration = calibration_sources({
            key: (3 if key == "version" else value)
            for key, value in settings.items() if key != "distractor_policy"
        })
        with self.assertRaisesRegex(ValueError, "Calibration distractor policy differs"):
            build_manifest(settings, legacy_calibration)

        expected_calibration = projected_pilot(pilot_cases("calibration"))
        for plan, _, fit in calibration:
            self.assertEqual(plan["version"], 4)
            self.assertEqual(fit["distractor_policy"], BALANCED_DISTRACTORS)
            requests = pilot_requests(plan, partition="calibration")["bodies"]
            self.assertEqual(
                {key: wire_observation(profile, body) for key, body in requests.items()},
                expected_calibration,
            )

        cohort = load_observations(raw, manifest)
        custody_snapshot = canonical(cohort)
        references = join_references(cohort, references, manifest)
        observations = study_request_observations(
            cohort, BALANCED_HANDOFF, distractor_policy=BALANCED_DISTRACTORS
        )
        self.assertTrue(any(
            observation["evidence"] != cohort[key]["observation"]["evidence"]
            for key, observation in observations.items()
        ))
        presented = {
            key: {**row, "observation": observations[key]} for key, row in cohort.items()
        }
        arms = []
        for i, arm in enumerate(manifest["calibration"]):
            model, condition = arm["model"], arm["condition"]
            plan = make_plan(manifest, cohort, f"v4-{i}", model, condition)
            native = saved_capture(plan, presented, output_token_cap=caps[model])
            arms.append((plan, normalize_capture_records(plan, native)))
        schedule = make_schedule(manifest, cohort, [plan for plan, _ in arms], calibration, 604)
        self.assertEqual(schedule["distractor_policy"], BALANCED_DISTRACTORS)
        bodies = requests_for(schedule, cohort)["bodies"]
        self.assertTrue(all(
            wire_observation(profile, bodies[row["request_sha256"]]) == observations[row["case_id"]]
            for row in schedule["slots"]
        ))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "prepared"
            receipt = prepare(manifest, cohort, [plan for plan, _ in arms], calibration, 604, path)
            result = audit(
                manifest, cohort, arms, calibration, schedule, receipt["schedule_sha256"],
                (path / "requests.json").read_bytes(), receipt["requests_sha256"],
                fixture_journal(schedule, arms),
            )
        projection = receipt["distractor_projection"]
        self.assertEqual(projection, result["distractor_projection"])
        self.assertEqual(projection["verified_cases"], len(cohort))
        projected_families = sum(
            sum(counts.values()) for counts in projection["family_states_by_stratum"].values()
        )
        self.assertEqual(projected_families + projection["families_without_distractors"], 8)
        with self.assertRaisesRegex(ValueError, "Materialized body differs"):
            requests_for({key: value for key, value in schedule.items()
                          if key != "distractor_policy"}, cohort)

        with patch("experiments.frozen_study.adjudicate", wraps=adjudicate) as scored:
            score_study(manifest, cohort, references, arms, calibration)
        self.assertTrue(scored.call_count)
        for call in scored.call_args_list:
            case, _ = call.args
            self.assertEqual(case.observation, observations[case.case_id])
        with patch("experiments.frozen_claim_review.build_claim_packet", wraps=build_claim_packet) as blinded:
            prepare_review(manifest, cohort, plan_raw, arms, calibration, blinding_key=b"f" * 32)
        self.assertTrue(blinded.call_count)
        for call in blinded.call_args_list:
            for case_id, _, observation in call.args[0]:
                self.assertEqual(observation, observations[case_id])
        self.assertEqual(canonical(cohort), custody_snapshot)

    def test_preparation_rejects_wrong_projection_even_when_plans_agree(self):
        caps = dict.fromkeys(plan_study("openai")["models"], 512)
        manifest, calibration, raw, _ = build_fixture(
            "openai", families=8, output_token_caps=caps,
            handoff_policy=BALANCED_HANDOFF, distractor_policy=BALANCED_DISTRACTORS,
        )
        cohort = load_observations(raw, manifest)
        for fake_projector, problem in (
            (changed_event_id_type, "protected evidence record"),
            (inverted_rank, "differs from the frozen family rank"),
        ):
            with (
                self.subTest(projector=fake_projector.__name__),
                TemporaryDirectory() as tmp,
                patch("experiments.frozen_study.study_request_observations", fake_projector),
                patch("experiments.frozen_acquisition.study_request_observations", fake_projector),
            ):
                plans = [
                    make_plan(manifest, cohort, f"wrong-{i}", arm["model"], arm["condition"])
                    for i, arm in enumerate(manifest["calibration"])
                ]
                path = Path(tmp) / "prepared"
                with self.assertRaisesRegex(ValueError, problem):
                    prepare(manifest, cohort, plans, calibration, 604, path)
                self.assertFalse(path.exists())

    def test_v3_and_v4_reject_a_shared_projector_swapping_valid_handoffs(self):
        def swap_study_notes(*args, **kwargs):
            return invert_handoffs(study_request_observations(*args, **kwargs))

        for profile in ("openai", "anthropic"):
            caps = dict.fromkeys(plan_study(profile)["models"], 512)
            for distractor_policy in (None, BALANCED_DISTRACTORS):
                with self.subTest(profile=profile, distractor_policy=distractor_policy):
                    manifest, calibration, raw, _ = build_fixture(
                        profile, families=8, output_token_caps=caps,
                        handoff_policy=BALANCED_HANDOFF, distractor_policy=distractor_policy,
                    )
                    cohort = load_observations(raw, manifest)
                    projections = swap_study_notes(
                        cohort, BALANCED_HANDOFF, distractor_policy=distractor_policy,
                    )
                    presented = {
                        key: {**row, "observation": projections[key]} for key, row in cohort.items()
                    }
                    with (
                        TemporaryDirectory() as tmp,
                        patch("experiments.frozen_study.study_request_observations", swap_study_notes),
                        patch(
                            "experiments.frozen_acquisition.study_request_observations",
                            swap_study_notes,
                        ),
                    ):
                        plans = [
                            make_plan(manifest, cohort, f"wrong-{i}", arm["model"], arm["condition"])
                            for i, arm in enumerate(manifest["calibration"])
                        ]
                        destination = Path(tmp) / "prepared"
                        with self.assertRaisesRegex(ValueError, "frozen handoff assignment"):
                            prepare(manifest, cohort, plans, calibration, 604, destination)
                        self.assertFalse(destination.exists())

                        schedule = make_schedule(manifest, cohort, plans, calibration, 604)
                        raw_requests = canonical(requests_for(schedule, cohort))
                        captures = [
                            (
                                plan,
                                normalize_capture_records(
                                    plan, saved_capture(
                                        plan, presented, output_token_cap=caps[plan["model"]]
                                    ),
                                ),
                            )
                            for plan in plans
                        ]
                        with self.assertRaisesRegex(ValueError, "frozen handoff assignment"):
                            audit(
                                manifest, cohort, captures, calibration, schedule, digest(schedule),
                                raw_requests, sha256(raw_requests).hexdigest(),
                                fixture_journal(schedule, captures),
                            )

    def test_public_calibration_plan_rejects_swapped_handoffs(self):
        def swap_pilot_notes(*args, **kwargs):
            return invert_handoffs(pilot_request_observations(*args, **kwargs))

        with patch("experiments.offline_transcripts.pilot_request_observations", swap_pilot_notes):
            for profile in ("openai", "anthropic"):
                for distractor_policy in (None, BALANCED_DISTRACTORS):
                    with (
                        self.subTest(profile=profile, distractor_policy=distractor_policy),
                        self.assertRaisesRegex(ValueError, "frozen handoff assignment"),
                    ):
                        pilot_plan(
                            "synthetic_fixture", "swapped", profile, "model", "grounded", 1,
                            partition="calibration", output_token_cap=512,
                            handoff_policy=BALANCED_HANDOFF, distractor_policy=distractor_policy,
                        )

    def test_old_plan_shape_requires_explicit_opt_in(self):
        args = ("synthetic_fixture", "older", "openai", "model", "grounded", 1)
        plan = pilot_plan(*args, output_token_cap=512, handoff_policy=BALANCED_HANDOFF)
        self.assertEqual(plan["version"], 3)
        self.assertNotIn("distractor_policy", plan)
        with self.assertRaisesRegex(ValueError, "requires a handoff policy"):
            pilot_plan(*args, output_token_cap=512, distractor_policy=BALANCED_DISTRACTORS)
        self.assertEqual(set(pilot_requests(plan)["bodies"]), set(plan["requests"]))
        changed = {**plan, "version": 4, "distractor_policy": BALANCED_DISTRACTORS}
        self.assertNotEqual(digest(plan), digest(changed))
        with self.assertRaisesRegex(ValueError, "Plan does not match"):
            pilot_requests(changed)
