import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import canonical, digest
from experiments.frozen_acquisition import prepare
from experiments.frozen_study import load_observations, make_plan
from experiments.offline_transcripts import read_json
from experiments.request_budget import audit
from experiments.study_budget import plan_study
from test_frozen_study import build_fixture
from test_study_budget import fictitious_assumptions


def prepare_fixture(profile, directory, *, output_token_caps=None):
    design = plan_study(profile)
    manifest, calibration, observations, _ = build_fixture(
        profile,
        families=design["held_out_family_count"],
        output_token_caps=output_token_caps,
    )
    cohort = load_observations(observations, manifest)
    plans = [
        make_plan(
            manifest, cohort, f"request-budget-{i}", arm["model"], arm["condition"]
        )
        for i, arm in enumerate(manifest["calibration"])
    ]
    folder = Path(directory) / "prepared"
    receipt = prepare(manifest, cohort, plans, calibration, 604, folder)
    assumptions = fictitious_assumptions(design["models"])
    assumptions["budget_usd"] = "100"
    for model in assumptions["models"].values():
        model["output_token_cap"] = 1024
    return folder, receipt, assumptions


class RequestBudgetTests(unittest.TestCase):
    def test_current_adapters_and_complete_main_counts(self):
        for profile, expected in (("openai", 3240), ("anthropic", 4320)):
            with self.subTest(profile=profile), TemporaryDirectory() as temporary:
                folder, receipt, assumptions = prepare_fixture(profile, temporary)
                with patch(
                    "socket.socket", side_effect=AssertionError("network access")
                ):
                    report = audit(
                        read_json(folder / "schedule.json"),
                        receipt["schedule_sha256"],
                        (folder / "requests.json").read_bytes(),
                        receipt["requests_sha256"],
                        assumptions,
                        1,
                    )
                counts = report["main_output_limit_counts_by_model"].values()
                self.assertTrue(report["estimate_within_supplied_budget"])
                self.assertFalse(report["execution_authorized"])
                self.assertFalse(report["input_token_counts_verified"])
                category = "missing" if profile == "openai" else "within_assumption"
                self.assertEqual(sum(row[category] for row in counts), expected)
                self.assertEqual(
                    report["main_output_limits_verified"], profile == "anthropic"
                )

    def test_tampering_and_resealed_invalid_limits(self):
        with TemporaryDirectory() as temporary:
            folder, receipt, assumptions = prepare_fixture("anthropic", temporary)
            schedule = read_json(folder / "schedule.json")
            envelope = read_json(folder / "requests.json")
            raw = (folder / "requests.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "recorded SHA-256"):
                audit(
                    schedule,
                    receipt["schedule_sha256"],
                    raw + b" ",
                    receipt["requests_sha256"],
                    assumptions,
                    1,
                )

            for value, category in ((1025, "above_assumption"), (True, "invalid")):
                with self.subTest(value=value):
                    altered_schedule = deepcopy(schedule)
                    altered_envelope = deepcopy(envelope)
                    bodies = altered_envelope["bodies"]
                    old = altered_schedule["slots"][0]["request_sha256"]
                    body = bodies.pop(old)
                    body["max_tokens"] = value
                    replacement = digest(body)
                    bodies[replacement] = body
                    edited = 0
                    for slot in altered_schedule["slots"]:
                        if slot["request_sha256"] == old:
                            slot["request_sha256"] = replacement
                            edited += 1
                    schedule_digest = digest(altered_schedule)
                    altered_envelope["schedule_sha256"] = schedule_digest
                    encoded = canonical(altered_envelope)
                    report = audit(
                        altered_schedule,
                        schedule_digest,
                        encoded,
                        sha256(encoded).hexdigest(),
                        assumptions,
                        1,
                    )
                    self.assertFalse(report["main_output_limits_verified"])
                    self.assertEqual(
                        report["main_output_limit_counts_by_model"][body["model"]][
                            category
                        ],
                        edited,
                    )

            schedule["slots"][-1] = schedule["slots"][0]
            schedule_digest = digest(schedule)
            envelope["schedule_sha256"] = schedule_digest
            encoded = canonical(envelope)
            with self.assertRaisesRegex(ValueError, "registered main slots"):
                audit(
                    schedule,
                    schedule_digest,
                    encoded,
                    sha256(encoded).hexdigest(),
                    assumptions,
                    1,
                )

    def test_rejects_malformed_schedule_structures(self):
        with TemporaryDirectory() as temporary:
            folder, receipt, assumptions = prepare_fixture("anthropic", temporary)
            schedule = read_json(folder / "schedule.json")
            envelope = read_json(folder / "requests.json")
            for label, invalid in (
                ("non_dict", []),
                ("missing_fields", {}),
                ("non_list_slots", {**schedule, "slots": 123}),
                ("non_dict_slot", {**schedule, "slots": ["not-an-object"]}),
            ):
                schedule_digest = digest(invalid)
                encoded = canonical({**envelope, "schedule_sha256": schedule_digest})
                with self.subTest(case=label):
                    with self.assertRaises(ValueError):
                        audit(
                            invalid,
                            schedule_digest,
                            encoded,
                            sha256(encoded).hexdigest(),
                            assumptions,
                            1,
                        )
