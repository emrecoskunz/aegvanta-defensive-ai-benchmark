import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import canonical, digest
from experiments.acquisition_order import slot_key
from experiments.frozen_acquisition import (
    audit,
    make_schedule,
    prepare,
    requests_for,
    summarize_order,
)
from experiments.frozen_study import load_observations, make_plan
from experiments.offline_transcripts import normalize_capture_records
from test_frozen_study import build_fixture, saved_capture


def captures_for(manifest, cohort):
    captures = []
    for index, arm in enumerate(manifest["calibration"]):
        plan = make_plan(
            manifest,
            cohort,
            f"fixture-acquisition-{index}",
            arm["model"],
            arm["condition"],
        )
        raw = saved_capture(plan, cohort)
        if arm["condition"] == "standard":
            raw["records"][0]["response"] = None
        captures.append((plan, normalize_capture_records(plan, raw)))
    return captures


def fixture_journal(schedule, captures):
    attempts = {
        (plan["model"], plan["condition"], row["trial"], row["case_id"]): row
        for plan, transcript in captures
        for row in transcript["records"]
    }
    epoch = datetime(2026, 12, 1, tzinfo=timezone.utc)
    rows = []
    for slot in schedule["slots"]:
        start = epoch + timedelta(seconds=2 * slot["sequence"])
        end = start + timedelta(seconds=1)
        record = attempts[slot_key(slot)]
        rows.append(
            {
                **slot,
                "started_at": start.isoformat().replace("+00:00", "Z"),
                "finished_at": end.isoformat().replace("+00:00", "Z"),
                "status": record["status"],
                "provider_request_id": record["provider_request_id"],
            }
        )
    return {"version": 1, "schedule_sha256": digest(schedule), "records": rows}


class FrozenAcquisitionTests(unittest.TestCase):
    def test_both_profiles_materialize_exact_bodies_and_keep_condition_and_model_balance(
        self,
    ):
        for profile, arms in (("openai", 2), ("anthropic", 4)):
            with self.subTest(profile=profile), TemporaryDirectory() as tmp:
                manifest, calibration, raw, _ = build_fixture(profile)
                cohort = load_observations(raw, manifest)
                captures = captures_for(manifest, cohort)
                plans = [plan for plan, _ in captures]
                workspace = Path(tmp) / "prepared"
                with patch(
                    "socket.socket", side_effect=AssertionError("network accessed")
                ):
                    receipt = prepare(
                        manifest, cohort, reversed(plans), calibration, 604, workspace
                    )
                self.assertFalse(receipt["execution_authorized"])
                schedule = json.loads((workspace / "schedule.json").read_bytes())
                raw_payload = (workspace / "requests.json").read_bytes()
                payload = json.loads(raw_payload)
                self.assertEqual(
                    receipt["requests_sha256"], sha256(raw_payload).hexdigest()
                )
                self.assertEqual(
                    schedule, make_schedule(manifest, cohort, plans, calibration, 604)
                )
                self.assertEqual(len(schedule["slots"]), 18 * arms)
                self.assertEqual(len(payload["bodies"]), 6 * arms)
                for slot in schedule["slots"]:
                    body = payload["bodies"][slot["request_sha256"]]
                    self.assertEqual(digest(body), slot["request_sha256"])
                    self.assertEqual(body["model"], slot["model"])
                    self.assertNotIn("api_key", body)
                totals = summarize_order(schedule, arms // 2)
                for counts in totals["condition_first_counts_by_trial"].values():
                    self.assertEqual(
                        counts, {"standard": 3 * arms // 2, "grounded": 3 * arms // 2}
                    )
                for counts in totals["model_first_counts_by_trial"].values():
                    self.assertEqual(set(counts.values()), {6 if arms == 2 else 3})
                result = audit(
                    manifest,
                    cohort,
                    captures,
                    calibration,
                    schedule,
                    receipt["schedule_sha256"],
                    raw_payload,
                    receipt["requests_sha256"],
                    fixture_journal(schedule, captures),
                )
                self.assertEqual(result["verified_slots"], 18 * arms)
                self.assertEqual(result["failed_attempts"], arms // 2)
                self.assertEqual(result["api_calls_this_command"], 0)
                self.assertNotIn(next(iter(cohort)), json.dumps(result))

    def test_tampered_schedule_body_and_journal_cannot_be_resealed_to_pass(self):
        manifest, calibration, raw, _ = build_fixture("openai")
        cohort = load_observations(raw, manifest)
        captures = captures_for(manifest, cohort)
        plans = [plan for plan, _ in captures]
        schedule = make_schedule(manifest, cohort, plans, calibration, 0)
        schedule_sha = digest(schedule)
        payload = requests_for(schedule, cohort)
        journal = fixture_journal(schedule, captures)
        changed = deepcopy(schedule)
        changed["slots"][0], changed["slots"][1] = (
            changed["slots"][1],
            changed["slots"][0],
        )
        altered_request = deepcopy(payload)
        sample = next(iter(altered_request["bodies"].values()))
        sample["instructions"] = "different fixture instruction"
        journal_overlap = deepcopy(journal)
        journal_overlap["records"][1]["started_at"] = journal_overlap["records"][0][
            "started_at"
        ]
        journal_failure = deepcopy(journal)
        failed = next(
            row for row in journal_failure["records"] if row["status"] == "failed"
        )
        failed["status"] = "response"
        for scheduled, bodies, log, reason in (
            (changed, payload, journal, "frozen plans and order"),
            (schedule, altered_request, journal, "scheduled adapter bodies"),
            (schedule, payload, journal_overlap, "overlap or reverse"),
            (schedule, payload, journal_failure, "outcome differs"),
        ):
            with (
                self.subTest(reason=reason),
                self.assertRaisesRegex(ValueError, reason),
            ):
                contents = canonical(bodies)
                audit(
                    manifest,
                    cohort,
                    captures,
                    calibration,
                    scheduled,
                    digest(scheduled) if scheduled is changed else schedule_sha,
                    contents,
                    sha256(contents).hexdigest(),
                    log,
                )

    def test_missing_arm_and_existing_output_do_not_prepare_new_files(self):
        manifest, calibration, raw, _ = build_fixture("anthropic")
        cohort = load_observations(raw, manifest)
        plans = [plan for plan, _ in captures_for(manifest, cohort)]
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "prepared"
            with self.assertRaisesRegex(ValueError, "every registered acquisition arm"):
                prepare(manifest, cohort, plans[:-1], calibration, 1, target)
            self.assertFalse(target.exists())
            prepare(manifest, cohort, plans, calibration, 1, target)
            before = (target / "receipt.json").read_bytes()
            with self.assertRaises(FileExistsError):
                prepare(manifest, cohort, plans, calibration, 2, target)
            self.assertEqual((target / "receipt.json").read_bytes(), before)
