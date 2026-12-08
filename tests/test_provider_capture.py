import copy
import unittest
from unittest.mock import patch

from aegvanta_bench.dataset import digest, pilot_cases
from aegvanta_bench.providers import Baseline
from experiments.capture_calibration import fit_capture
from experiments.offline_transcripts import (
    ADAPTERS,
    MAX_OUTPUT_CHARS,
    make_plan,
    normalize_capture,
    score_transcript,
)


def synthetic_capture(
    provider, source_kind="synthetic_fixture", *, partition="development"
):
    model = "fixture-model-1"
    condition = "grounded"
    plan = make_plan(
        source_kind, "fixture-run", provider, model, condition, 1, partition=partition
    )
    adapter = ADAPTERS[provider]()
    records = []
    for index, case in enumerate(pilot_cases(partition)):
        text = Baseline().predict(case.observation, condition)
        if provider == "openai":
            body = {
                "id": f"resp_fixture_{index}",
                "object": "response",
                "model": model,
                "status": "completed",
                "output": [
                    {"type": "reasoning", "summary": []},
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "phase": "commentary",
                        "content": [{"type": "output_text", "text": "ignored"}],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "phase": "final_answer",
                        "content": [
                            {"type": "output_text", "text": text[:8]},
                            {"type": "output_text", "text": text[8:]},
                        ],
                    },
                ],
            }
        else:
            body = {
                "id": f"msg_fixture_{index}",
                "type": "message",
                "role": "assistant",
                "model": model,
                "stop_reason": "end_turn",
                "content": [
                    {"type": "redacted_thinking", "data": "ignored"},
                    {"type": "text", "text": text},
                ],
            }
        records.append(
            {
                "case_id": case.case_id,
                "trial": 1,
                "request": adapter.request(model, case.observation, condition),
                "provider_request_id": f"req_fixture_{index}"
                if source_kind == "provider_export"
                else None,
                "response": body,
            }
        )
    return plan, {"version": 1, "plan_sha256": digest(plan), "records": records}


class ProviderCaptureTests(unittest.TestCase):
    def test_both_api_body_shapes_produce_calibration_receipts_offline(self):
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                plan, capture = synthetic_capture(provider, partition="calibration")
                capture["records"][0]["response"] = None
                with patch(
                    "socket.socket", side_effect=AssertionError("socket created")
                ):
                    transcript = normalize_capture(
                        plan, capture, partition="calibration"
                    )
                    result = fit_capture(plan, transcript)
                self.assertEqual(result["in_sample"]["threshold"], 0.95)
                self.assertEqual(result["in_sample"]["fit_support"]["cases"], 18)
                self.assertEqual(result["failed_attempts"], 1)
                self.assertEqual(result["invalid_outputs"], 1)
                self.assertEqual(result["api_calls_this_command"], 0)
                self.assertFalse(result["provider_origin_verified"])

    def test_oversized_completed_output_is_invalid_only_for_its_slot(self):
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                plan, capture = synthetic_capture(provider)
                for index, size in enumerate((MAX_OUTPUT_CHARS, MAX_OUTPUT_CHARS + 1)):
                    body = capture["records"][index]["response"]
                    if provider == "openai":
                        blocks = body["output"][-1]["content"]
                    else:
                        blocks = body["content"][-1:]
                    length = sum(len(block["text"]) for block in blocks)
                    blocks[-1]["text"] += " " * (size - length)

                captured_digest = digest(capture)
                transcript = normalize_capture(plan, capture)
                self.assertEqual(digest(capture), captured_digest)
                self.assertEqual(transcript["records"][1]["status"], "response")
                self.assertEqual(len(transcript["records"][1]["output"]), MAX_OUTPUT_CHARS + 1)
                report = score_transcript(plan, transcript)
                self.assertEqual(report["metrics"]["cases"], 72)
                self.assertEqual(report["metrics"]["invalid_outputs"], 1)
                self.assertEqual(report["failed_attempts"], 0)

    def test_openai_scoring_uses_only_final_text(self):
        plan, capture = synthetic_capture("openai")
        with (
            patch("socket.socket", side_effect=AssertionError("socket created")),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS attempted")),
        ):
            result = score_transcript(plan, normalize_capture(plan, capture))
        self.assertEqual(result["metrics"]["accuracy"], 1.0)
        self.assertEqual(result["metrics"]["cases"], 72)
        self.assertEqual(result["api_calls_this_command"], 0)
        self.assertEqual(result["source_kind"], "synthetic_fixture")
        self.assertFalse(result["provider_origin_verified"])

    def test_claude_refusals_stay_in_denominator(self):
        plan, capture = synthetic_capture("anthropic")
        capture["records"][0]["response"]["stop_reason"] = "refusal"
        capture["records"][1]["response"]["stop_reason"] = "max_tokens"
        capture["records"][2]["response"] = None
        result = score_transcript(plan, normalize_capture(plan, capture))
        self.assertEqual(result["metrics"]["cases"], 72)
        self.assertEqual(result["metrics"]["invalid_outputs"], 3)
        self.assertEqual(result["failed_attempts"], 3)

    def test_openai_refusal_and_incomplete_cannot_supply_decisions(self):
        plan, capture = synthetic_capture("openai")
        capture["records"][0]["response"]["status"] = "incomplete"
        capture["records"][1]["response"]["output"][-1]["content"].append(
            {"type": "refusal", "refusal": "declined"}
        )
        transcript = normalize_capture(plan, capture)
        self.assertTrue(
            all(record["status"] == "failed" for record in transcript["records"][:2])
        )
        self.assertTrue(
            all(record["output"] is None for record in transcript["records"][:2])
        )

    def test_mismatched_model_request_id_and_replayed_body_rejected(self):
        plan, original = synthetic_capture("anthropic", "provider_export")
        changes = [
            (
                lambda records: records[0]["response"].update(model="other-model"),
                "model",
            ),
            (
                lambda records: records[0]["request"].update(extra=True),
                "Request digest",
            ),
            (
                lambda records: records[0].update(provider_request_id=None),
                "HTTP request ID",
            ),
            (
                lambda records: records[1]["response"].update(
                    id=records[0]["response"]["id"]
                ),
                "body ID",
            ),
            (
                lambda records: records[0]["response"].update(stop_reason=None),
                "terminal",
            ),
        ]
        for change, match in changes:
            capture = copy.deepcopy(original)
            change(capture["records"])
            with self.subTest(match=match), self.assertRaisesRegex(ValueError, match):
                normalize_capture(plan, capture)
        transcript = normalize_capture(plan, original)
        result = score_transcript(plan, transcript)
        self.assertEqual(result["declared_provider_request_ids"], 72)
        self.assertFalse(result["provider_origin_verified"])

    def test_unfinished_capture_and_missing_slots_fail(self):
        plan, original = synthetic_capture("openai")
        for status in ("queued", "in_progress"):
            capture = copy.deepcopy(original)
            capture["records"][0]["response"]["status"] = status
            with self.assertRaisesRegex(ValueError, "terminal"):
                normalize_capture(plan, capture)
        original["records"].pop()
        with self.assertRaisesRegex(ValueError, "every planned case"):
            normalize_capture(plan, original)
