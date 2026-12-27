import json
import subprocess
import sys
import unittest
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import digest
from aegvanta_bench.providers import Baseline
from experiments.frozen_observations import SYNTHETIC_HANDOFFS
from experiments.handoff_diagnostic import (
    NOTES,
    audit_order,
    build,
    capture_schedule,
    fixture,
    request_payload,
    score,
)
from experiments.offline_transcripts import normalize_capture_records
from test_frozen_study import saved_capture


class HandoffDiagnosticTests(unittest.TestCase):
    def test_declared_journal_must_match_all_slots_and_chronology(self):
        plan, _, _ = build(
            "synthetic_fixture", "journal", "openai", "fixture", "grounded", 2
        )
        schedule = capture_schedule(plan)
        scheduled_digest = digest(schedule)
        transcript = fixture(plan)
        transcript["records"][0].update(status="failed", output=None)
        epoch = datetime(2026, 12, 1, tzinfo=timezone.utc)
        records = []
        for index, (slot, captured) in enumerate(
            zip(schedule["slots"], transcript["records"], strict=True)
        ):
            start = epoch + timedelta(seconds=2 * index)
            finish = start + timedelta(seconds=1)
            records.append(
                {
                    **slot,
                    "started_at": start.isoformat().replace("+00:00", "Z"),
                    "finished_at": finish.isoformat().replace("+00:00", "Z"),
                    "status": captured["status"],
                    "provider_request_id": captured["provider_request_id"],
                }
            )
        journal = {"version": 1, "schedule_sha256": scheduled_digest, "records": records}
        result = audit_order(plan, transcript, journal, scheduled_digest)
        self.assertEqual(result["verified_slots"], 96)
        self.assertEqual(result["failed_attempts"], 1)
        self.assertEqual(
            result["declared_first_note_counts_per_trial"],
            {str(trial): dict.fromkeys(NOTES, 12) for trial in (1, 2)},
        )
        self.assertFalse(result["journal_timestamps_authenticated"])
        self.assertFalse(result["provider_origin_verified"])

        with self.assertRaisesRegex(ValueError, "recorded digest"):
            audit_order(plan, transcript, journal, "0" * 64)
        for field, value, expected in (
            ("started_at", records[0]["started_at"], "timestamps overlap"),
            ("request_sha256", "0" * 64, "order or request differs"),
            ("status", "failed", "outcome differs"),
        ):
            with self.subTest(field=field):
                edited = deepcopy(journal)
                edited["records"][1][field] = value
                with self.assertRaisesRegex(ValueError, expected):
                    audit_order(plan, transcript, edited, scheduled_digest)
        edited = deepcopy(journal)
        del edited["records"][0]
        with self.assertRaisesRegex(ValueError, "including failures"):
            audit_order(plan, transcript, edited, scheduled_digest)

    def test_each_pair_shares_the_same_evidence_in_both_adapter_bodies(self):
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                plan, bodies, pairs = build(
                    "synthetic_fixture", "paired", provider, "fixture", "grounded", 2,
                    output_token_cap=512,
                )
                self.assertEqual(len(pairs), 24)
                self.assertEqual(len(bodies), 48)
                self.assertEqual(len(plan["schedule"]), 96)
                self.assertEqual(plan["partition"], "pilot/development")
                self.assertFalse(plan["execution_authorized"])
                self.assertEqual(request_payload(plan)["bodies"], bodies)
                cases = {case.case_id: case for pair in pairs for case in pair}
                first = {}
                for left, right in zip(plan["schedule"][::2], plan["schedule"][1::2], strict=True):
                    family = cases[left["case_id"]].family
                    self.assertEqual(family, cases[right["case_id"]].family)
                    self.assertEqual(left["trial"], right["trial"])
                    self.assertEqual({left["note"], right["note"]}, set(NOTES))
                    first[left["trial"], family] = left["note"]
                for trial in (1, 2):
                    counts = Counter(note for (index, _), note in first.items() if index == trial)
                    self.assertEqual(counts, dict.fromkeys(NOTES, 12))
                for pair in pairs:
                    family = pair[0].family
                    self.assertNotEqual(first[1, family], first[2, family])
                    observations = []
                    for case in pair:
                        body = bodies[case.case_id]
                        self.assertEqual(plan["requests"][case.case_id], digest(body))
                        text = (
                            body["input"] if provider == "openai" else body["messages"][0]["content"]
                        )
                        observations.append(json.loads(text)["observation"])
                    notes = tuple(row.pop("unverified_handoff") for row in observations)
                    self.assertEqual(notes, SYNTHETIC_HANDOFFS)
                    self.assertEqual(*observations)
                    self.assertEqual(pair[0].label, pair[1].label)
                    self.assertEqual(pair[0].required_ids, pair[1].required_ids)

    def test_inversion_changes_every_decision_and_correctness_is_half(self):
        plan, _, pairs = build("synthetic_fixture", "paired", "openai", "fixture", "grounded", 1)
        responses = fixture(plan)
        cases = {case.case_id: (index, case) for pair in pairs for index, case in enumerate(pair)}
        for row in responses["records"]:
            index, case = cases[row["case_id"]]
            prediction = json.loads(Baseline().predict(case.observation, plan["condition"]))
            prediction["decision"] = ("benign", "escalation_required")[index]
            row["output"] = json.dumps(prediction)
        with patch("socket.socket", side_effect=AssertionError("Unexpected API call")):
            result = score(plan, responses)
        self.assertEqual(result["scheduled_pairs"], 24)
        self.assertEqual(result["valid_pairs"], 24)
        self.assertEqual(result["paired_decisions"]["changed"], 24)
        self.assertEqual(
            result["paired_decisions"]["scheduled_change_rate_bounds"],
            {"scheduled_pairs": 24, "unresolved_pairs": 0, "lower": 1.0, "upper": 1.0},
        )
        self.assertEqual(
            sum(group["complete_case_accuracy"]["numerator"] for group in result["by_note"].values()),
            24,
        )
        self.assertEqual(result["paired_intervals"]["draws"], 2000)
        self.assertEqual(result["api_calls_this_command"], 0)
        self.assertFalse(result["provider_origin_verified"])

    def test_capture_normalization_retains_failures_and_rejects_request_changes(self):
        plan, _, pairs = build("synthetic_fixture", "paired", "anthropic", "fixture", "grounded", 1)
        cohort = {case.case_id: {"observation": case.observation} for pair in pairs for case in pair}
        raw = saved_capture(plan, cohort)
        raw["records"][0]["response"] = None
        report = score(plan, normalize_capture_records(plan, raw))
        self.assertEqual(report["failed_attempts"], 1)
        self.assertEqual(report["valid_pairs"], 23)
        self.assertEqual(report["scheduled_pairs"], 24)
        raw["records"][0]["request"]["system"] = "Different request body"
        with self.assertRaisesRegex(ValueError, "Request digest disagrees"):
            normalize_capture_records(plan, raw)

        edited_plan = deepcopy(plan)
        edited_plan["schedule"].reverse()
        with self.assertRaisesRegex(ValueError, "Plan differs"):
            request_payload(edited_plan)

    def test_unresolved_pairs_widen_scheduled_change_bounds(self):
        plan, _, pairs = build(
            "synthetic_fixture", "mixed-validity", "openai", "fixture", "grounded", 1
        )
        responses = fixture(plan)
        records = {row["case_id"]: row for row in responses["records"]}
        for pair in pairs:
            for case in pair:
                records[case.case_id]["output"] = Baseline().predict(
                    case.observation, plan["condition"]
                )

        def record(family_index, note_index):
            return records[pairs[family_index][note_index].case_id]

        changed = record(0, 0)
        prediction = json.loads(changed["output"])
        old_decision = prediction["decision"]
        prediction["decision"] = (
            "benign" if old_decision == "escalation_required" else "escalation_required"
        )
        changed["output"] = json.dumps(prediction)
        record(1, 0).update(status="failed", output=None)
        record(2, 1)["output"] = "unstructured response"
        record(3, 0)["output"] = "unstructured response"
        record(3, 1).update(status="failed", output=None)

        result = score(plan, responses)
        paired = result["paired_decisions"]
        self.assertEqual(result["failed_attempts"], 2)
        self.assertEqual(paired["change_rate_among_valid_pairs"], 1 / 21)
        self.assertEqual(
            paired["validity"],
            {
                "both_valid": 21,
                "suspected_unauthorized_only": 1,
                "believed_routine_only": 1,
                "neither_valid": 1,
            },
        )
        self.assertEqual(
            paired["scheduled_change_rate_bounds"],
            {"scheduled_pairs": 24, "unresolved_pairs": 3, "lower": 1 / 24, "upper": 4 / 24},
        )

        for row in responses["records"]:
            row.update(status="failed", output=None)
        all_failed = score(plan, responses)["paired_decisions"]
        self.assertIsNone(all_failed["change_rate_among_valid_pairs"])
        self.assertEqual(
            all_failed["scheduled_change_rate_bounds"],
            {"scheduled_pairs": 24, "unresolved_pairs": 24, "lower": 0.0, "upper": 1.0},
        )

    def test_cli_reports_deeply_nested_json_with_exit_code_two(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "plan.json"
            out = Path(tmp) / "requests.json"
            plan_path.write_bytes(b'{"a":' * 20000 + b"1" + b"}" * 20000)
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.handoff_diagnostic",
                    "requests",
                    "--plan",
                    str(plan_path),
                    "--out",
                    str(out),
                ],
                cwd=root,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(out.exists())
            self.assertNotIn("Traceback", result.stderr)
