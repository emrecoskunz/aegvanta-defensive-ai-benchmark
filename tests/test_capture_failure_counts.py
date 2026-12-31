import json
import unittest
from copy import deepcopy
from hashlib import sha256
from unittest.mock import patch

from aegvanta_bench.dataset import canonical, pilot_cases
from experiments.offline_transcripts import (
    audit_capture_failures,
    make_plan,
    normalize_capture,
)
from test_frozen_study import saved_capture


def synthetic_capture(provider):
    plan = make_plan(
        "synthetic_fixture",
        "fixture-failures",
        provider,
        "fixture-model",
        "grounded",
        1,
        partition="calibration",
        output_token_cap=384,
    )
    cohort = {
        case.case_id: {"observation": case.observation}
        for case in pilot_cases("calibration")
    }
    capture = saved_capture(plan, cohort, output_token_cap=384)
    records = capture["records"]
    records[0]["response"] = None
    if provider == "openai":
        changes = (
            ("incomplete", {"reason": "max_output_tokens"}),
            ("incomplete", {"reason": "content_filter"}),
            ("incomplete", {"reason": "new-reason"}),
            ("cancelled", None),
            ("failed", None),
        )
        for i, (status, details) in enumerate(changes, start=1):
            records[i]["response"].update(status=status, incomplete_details=details)
        records[6]["response"]["output"] = []
        records[7]["response"]["incomplete_details"] = {"reason": "max_output_tokens"}
    else:
        changes = (
            "max_tokens",
            "model_context_window_exceeded",
            "refusal",
            "pause_turn",
            "stop_sequence",
            "tool_use",
        )
        for i, reason in enumerate(changes, start=1):
            records[i]["response"]["stop_reason"] = reason
        records[7]["response"]["content"] = []
    return plan, capture


class CaptureFailureTests(unittest.TestCase):
    def test_explicit_failures_are_counted_without_reclassifying_successful_responses(
        self,
    ):
        expected = {
            "openai": {
                "output_token_limit",
                "content_filter",
                "other_incomplete",
                "cancelled",
                "failed",
                "missing_saved_response",
                "other_unusable_body",
            },
            "anthropic": {
                "output_token_limit",
                "context_window_limit",
                "refusal",
                "pause_turn",
                "stop_sequence",
                "tool_use",
                "missing_saved_response",
                "other_unusable_body",
            },
        }
        for provider, categories in expected.items():
            with self.subTest(provider=provider):
                plan, capture = synthetic_capture(provider)
                transcript = normalize_capture(plan, capture, partition="calibration")
                transcript["records"].reverse()
                raw = canonical(capture)
                before = deepcopy(capture)
                with patch(
                    "socket.socket", side_effect=AssertionError("Network accessed")
                ):
                    report = audit_capture_failures(
                        plan, raw, sha256(raw).hexdigest(), transcript
                    )
                self.assertEqual(report["source_kind"], "synthetic_fixture")
                self.assertEqual(report["scheduled_slots"], 18)
                self.assertEqual(report["failed_attempts"], len(categories))
                self.assertEqual(
                    report["failed_attempts_by_reason"], dict.fromkeys(categories, 1)
                )
                self.assertEqual(
                    report["request_caps_by_attempt"],
                    [{"output_token_cap": 384, "attempts": 18}],
                )
                self.assertFalse(report["provider_origin_verified"])
                self.assertEqual(report["api_calls_this_command"], 0)
                self.assertEqual(capture, before)
                serial = json.dumps(report)
                self.assertNotIn(capture["records"][1]["response"]["id"], serial)
                self.assertNotIn(capture["records"][1]["case_id"], serial)
                self.assertNotIn("new-reason", serial)

    def test_changed_raw_failure_metadata_and_changed_normalized_text_are_rejected(
        self,
    ):
        plan, capture = synthetic_capture("openai")
        transcript = normalize_capture(plan, capture, partition="calibration")
        raw = canonical(capture)
        pinned = sha256(raw).hexdigest()
        changed = deepcopy(capture)
        changed["records"][1]["response"]["incomplete_details"]["reason"] = (
            "content_filter"
        )
        self.assertEqual(
            normalize_capture(plan, changed, partition="calibration"), transcript
        )
        with self.assertRaisesRegex(ValueError, "recorded SHA-256"):
            audit_capture_failures(plan, canonical(changed), pinned, transcript)

        response = next(
            row for row in transcript["records"] if row["status"] == "response"
        )
        response["output"] = "Altered result"
        with self.assertRaisesRegex(ValueError, "normalized captured bodies"):
            audit_capture_failures(plan, raw, pinned, transcript)

    def test_failure_reason_handles_missing_or_non_string_stop_reason_and_non_dict(self):
        from experiments.provider_capture import failure_reason

        self.assertEqual(failure_reason("anthropic", []), "other_unusable_body")
        self.assertEqual(failure_reason("anthropic", {}), "other_unusable_body")
        self.assertEqual(
            failure_reason("anthropic", {"stop_reason": ["unexpected"]}),
            "other_unusable_body",
        )
        self.assertEqual(failure_reason("openai", []), "other_unusable_body")

