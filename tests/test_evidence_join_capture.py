import json
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from aegvanta_bench.dataset import canonical, digest
from aegvanta_bench.providers import Baseline, Mock
from experiments.evidence_join_capture import (
    capture_plan,
    compare,
    load_controls,
    score_capture,
    verify_plan,
)

ROOT = Path(__file__).resolve().parents[1]


def arm(controls, provider, condition, source="synthetic_fixture"):
    settings = {
        "source_kind": source,
        "capture_id": f"joins-{provider}-{condition}",
        "provider": provider,
        "model": "fixture-only",
        "condition": condition,
        "repeats": 2,
        "output_token_cap": 256,
    }
    plan, requests = capture_plan(controls, settings)
    fixture = Baseline() if condition == "grounded" else Mock()
    records = []
    for trial in range(1, plan["repeats"] + 1):
        for case in controls[0]:
            identifier = f"{condition}-{trial}-{case.case_id}"
            text = fixture.predict(case.observation, condition)
            if provider == "openai":
                response = {
                    "id": f"resp-{identifier}",
                    "object": "response",
                    "model": plan["model"],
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
                    "id": f"msg-{identifier}",
                    "type": "message",
                    "role": "assistant",
                    "model": plan["model"],
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": text}],
                }
            records.append(
                {
                    "trial": trial,
                    "case_id": case.case_id,
                    "request": requests["bodies"][case.case_id],
                    "provider_request_id": identifier
                    if source == "provider_export"
                    else None,
                    "response": response,
                }
            )
    return plan, {"version": 1, "plan_sha256": digest(plan), "records": records}


def sealed(plan, capture):
    raw = canonical(capture)
    return plan, raw, sha256(raw).hexdigest()


class EvidenceJoinCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controls = load_controls(ROOT)

    def test_both_native_shapes_preserve_failures_and_match_source_families(self):
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                standard, left = arm(self.controls, provider, "standard")
                grounded, right = arm(self.controls, provider, "grounded")
                right["records"][0]["response"] = None
                response = right["records"][1]["response"]
                content = (
                    response["output"][0]["content"]
                    if provider == "openai"
                    else response["content"]
                )
                content[0]["text"] = "malformed decision"
                with patch(
                    "socket.socket", side_effect=AssertionError("Network accessed")
                ):
                    result = compare(
                        self.controls, sealed(standard, left), sealed(grounded, right)
                    )
                self.assertEqual(result["source_families"], 24)
                self.assertEqual(result["api_calls_this_command"], 0)
                self.assertFalse(result["provider_origin_verified"])
                self.assertEqual(
                    result["matched_triples_with_every_decision_supported"],
                    {
                        "both": 0,
                        "standard_only": 0,
                        "grounded_only": 191,
                        "neither": 1,
                    },
                )
                self.assertEqual(
                    result["endpoints"]["grounded"]["decision_accuracy"]["denominator"],
                    576,
                )
                self.assertEqual(
                    result["endpoints"]["grounded"]["decision_accuracy"]["numerator"],
                    574,
                )
                self.assertEqual(
                    result["endpoints"]["grounded"]["acquisition_failure_rate"][
                        "numerator"
                    ],
                    1,
                )
                self.assertEqual(
                    result["endpoints"]["grounded"][
                        "invalid_or_unsupported_output_rate"
                    ]["numerator"],
                    2,
                )
                self.assertEqual(
                    result["endpoints"]["standard"]["unsupported_assertion_rate"][
                        "numerator"
                    ],
                    576,
                )
                self.assertEqual(result["intervals"]["draws"], 2000)

    def test_binding_detects_tampering_and_cross_arm_replay(self):
        left_plan, left_capture = arm(
            self.controls, "openai", "standard", "provider_export"
        )
        right_plan, right_capture = arm(
            self.controls, "openai", "grounded", "provider_export"
        )
        requests = verify_plan(self.controls, left_plan)
        request = next(iter(requests["bodies"].values()))
        self.assertEqual(
            set(json.loads(request["input"])), {"observation", "output_schema"}
        )
        self.assertEqual(request["max_output_tokens"], 256)
        with self.assertRaisesRegex(ValueError, "public development join controls"):
            verify_plan(
                self.controls, dict(left_plan, control_references_sha256="0" * 64)
            )
        _, raw, checksum = sealed(left_plan, left_capture)
        with self.assertRaisesRegex(ValueError, "recorded SHA-256"):
            score_capture(self.controls, left_plan, raw + b"\n", checksum)
        invalid_request = deepcopy(left_capture)
        invalid_request["records"][0]["request"]["max_output_tokens"] = 300
        with self.assertRaisesRegex(ValueError, "Request digest disagrees"):
            score_capture(self.controls, *sealed(left_plan, invalid_request))

        reused_id = deepcopy(right_capture)
        reused_id["records"][0]["provider_request_id"] = left_capture["records"][0][
            "provider_request_id"
        ]
        with self.assertRaisesRegex(ValueError, "reuse a provider request ID"):
            compare(
                self.controls,
                sealed(left_plan, left_capture),
                sealed(right_plan, reused_id),
            )
        right_capture["records"][0]["response"]["id"] = left_capture["records"][0][
            "response"
        ]["id"]
        with self.assertRaisesRegex(ValueError, "body ID is reused"):
            compare(
                self.controls,
                sealed(left_plan, left_capture),
                sealed(right_plan, right_capture),
            )
