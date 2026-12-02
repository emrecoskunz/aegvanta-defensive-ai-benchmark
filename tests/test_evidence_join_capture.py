import json
import unittest
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from aegvanta_bench.dataset import canonical, digest
from aegvanta_bench.providers import Baseline, Mock
from experiments.evidence_join_controls import DESIGN, HANDOFF_DESIGN, HANDOFFS
from experiments.evidence_join_capture import (
    capture_plan,
    compare,
    handoff_schedule,
    load_controls,
    make_schedule,
    replay_handoffs,
    score_capture,
    verify_plan,
)

ROOT = Path(__file__).resolve().parents[1]


def arm(controls, provider, condition, source="synthetic_fixture", *, design=DESIGN):
    settings = {
        "source_kind": source,
        "capture_id": f"joins-{provider}-{condition}",
        "provider": provider,
        "model": "fixture-only",
        "condition": condition,
        "repeats": 2,
        "output_token_cap": 256,
    }
    plan, requests = capture_plan(controls, settings, design=design)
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


def journal_for(schedule, captures):
    attempts = {
        (condition, row["trial"], row["case_id"]): row
        for condition, capture in captures.items()
        for row in capture["records"]
    }
    beginning = datetime(2026, 1, 1, tzinfo=timezone.utc)
    records = []
    for slot in schedule["slots"]:
        attempt = attempts[slot["condition"], slot["trial"], slot["case_id"]]
        start = beginning + timedelta(seconds=2 * (slot["sequence"] - 1))
        end = start + timedelta(seconds=1)
        records.append(
            {
                **slot,
                "status": "failed" if attempt["response"] is None else "response",
                "provider_request_id": attempt["provider_request_id"],
                "started_at": start.isoformat().replace("+00:00", "Z"),
                "finished_at": end.isoformat().replace("+00:00", "Z"),
            }
        )
    return {"version": 1, "schedule_sha256": digest(schedule), "records": records}


class EvidenceJoinCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controls = load_controls(ROOT)

    def test_saved_handoff_crossover_replays_both_adapter_shapes(self):
        controls = load_controls(ROOT, HANDOFF_DESIGN)
        self.assertEqual(len(controls[0]), 864)
        affected = next(
            case for case in controls[0]
            if case.label == "insufficient_evidence"
            and case.observation["unverified_handoff"] == HANDOFFS["suspected_unauthorized"]
        )
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                plan, fixture = arm(controls, provider, "grounded", design=HANDOFF_DESIGN)
                self.assertEqual(len(verify_plan(controls, plan)["bodies"]), 864)
                next(
                    row for row in fixture["records"]
                    if row["case_id"] == affected.case_id and row["trial"] == 1
                )["response"] = None
                sealed_capture = sealed(plan, fixture)
                schedule = handoff_schedule(controls, plan, 604)
                journal = journal_for(schedule, {"grounded": fixture})
                order = schedule, digest(schedule), journal
                with patch("socket.socket", side_effect=AssertionError("Network accessed")):
                    report = replay_handoffs(controls, *sealed_capture)
                    checked = replay_handoffs(
                        controls, *sealed_capture, acquisition=order, include_bounds=True
                    )
                order_check = checked.pop("acquisition_order")
                self.assertEqual(order_check["verified_slots"], 1728)
                self.assertEqual(order_check["journal_sha256"], digest(journal))
                self.assertFalse(order_check["journal_timestamps_authenticated"])
                checked_axes = checked["handoff_crossover_by_join_axis"]
                for axis, axis_report in checked_axes.items():
                    by_note = axis_report["paired_against_absent_by_reference"]
                    for note, by_reference in by_note.items():
                        for reference, pair in by_reference.items():
                            bounds = pair.pop("missing_response_bounds")
                            missing = (
                                axis == affected.variant
                                and note == "suspected_unauthorized"
                                and reference == affected.label
                            )
                            self.assertEqual(bounds["only_without_note_valid"], missing)
                            self.assertEqual(
                                bounds["endpoints"]["decision_changes"]["maximum_count"], missing
                            )
                            self.assertEqual(
                                bounds["endpoints"]["abstain_to_decisive"]["maximum_count"], missing
                            )
                            self.assertEqual(
                                bounds["endpoints"]["decisive_to_abstain"]["maximum_count"], 0
                            )
                self.assertEqual(checked, report)
                self.assertEqual(report["failed_attempts"], 1)
                self.assertFalse(report["provider_origin_verified"])
                self.assertEqual(report["api_calls_this_command"], 0)
                report_axis = report["handoff_crossover_by_join_axis"][affected.variant]
                self.assertEqual(report_axis["planned_responses"], 432)
                self.assertEqual(report_axis["source_families"], 24)
                label = "insufficient_evidence"
                notes = report_axis["paired_against_absent_by_reference"]
                self.assertEqual(notes["suspected_unauthorized"][label]["planned_pairs"], 48)
                self.assertEqual(notes["suspected_unauthorized"][label]["valid_in_both"], 47)
                self.assertEqual(notes["suspected_unauthorized"][label]["validity_changes"], 1)
                self.assertEqual(notes["suspected_unauthorized"][label]["decision_changes"], 0)
                self.assertEqual(notes["believed_routine"][label]["valid_in_both"], 48)
                with self.assertRaisesRegex(ValueError, "recorded SHA-256"):
                    replay_handoffs(controls, plan, sealed_capture[1] + b" ", sealed_capture[2])
                with self.assertRaisesRegex(ValueError, "matched evidence-join plans"):
                    make_schedule(controls, plan, plan, 604)

    def test_handoff_order_balances_every_stratum_and_rotates_each_group(self):
        controls = load_controls(ROOT, HANDOFF_DESIGN)
        plan, _ = arm(controls, "openai", "grounded", design=HANDOFF_DESIGN)
        settings = {key: plan[key] for key in (
            "source_kind", "capture_id", "provider", "model", "condition", "output_token_cap",
        )}
        plan, _ = capture_plan(controls, dict(settings, repeats=3), design=HANDOFF_DESIGN)
        schedule = handoff_schedule(controls, plan, 604)
        self.assertEqual(schedule, handoff_schedule(controls, plan, 604))
        self.assertNotEqual(schedule["slots"], handoff_schedule(controls, plan, 605)["slots"])
        self.assertEqual(schedule["plan_sha256"], digest(plan))
        slots = schedule["slots"]
        self.assertEqual(len({(row["trial"], row["case_id"]) for row in slots}), 2592)
        cases = {case.case_id: case for case in controls[0]}
        strata = defaultdict(Counter)
        positions = defaultdict(list)
        for triple in zip(slots[::3], slots[1::3], slots[2::3], strict=True):
            first = cases[triple[0]["case_id"]]
            trial = triple[0]["trial"]
            order = tuple(slot["handoff"] for slot in triple)
            strata[trial, first.variant, first.label][order] += 1
            for index, slot in enumerate(triple):
                case = cases[slot["case_id"]]
                self.assertEqual(slot["trial"], trial)
                self.assertEqual((case.family, case.variant, case.label),
                                 (first.family, first.variant, first.label))
                self.assertEqual(case.observation["unverified_handoff"], HANDOFFS[slot["handoff"]])
                self.assertEqual(slot["request_sha256"], plan["requests"][case.case_id])
                positions[first.variant, first.label, first.family, slot["handoff"]].append(index)
        expected = dict.fromkeys(permutations(HANDOFFS), 4)
        self.assertEqual(len(strata), 36)
        self.assertTrue(all(counts == expected for counts in strata.values()))
        self.assertTrue(all(sorted(seen) == [0, 1, 2] for seen in positions.values()))

    def test_handoff_replay_rejects_changed_schedule_and_incomplete_journal(self):
        controls = load_controls(ROOT, HANDOFF_DESIGN)
        plan, fixture = arm(controls, "anthropic", "grounded", design=HANDOFF_DESIGN)
        fixture["records"][0]["response"] = None
        capture = sealed(plan, fixture)
        schedule = handoff_schedule(controls, plan, 604)
        journal = journal_for(schedule, {"grounded": fixture})
        bad_order = deepcopy(schedule)
        bad_order["slots"][0]["request_sha256"] = "0" * 64
        omitted = dict(journal, records=journal["records"][1:])
        wrong_outcome = deepcopy(journal)
        next(row for row in wrong_outcome["records"] if row["status"] == "failed")[
            "status"
        ] = "response"
        for order, error in (
            ((bad_order, digest(schedule), journal), "recorded digest"),
            ((bad_order, digest(bad_order), journal), "handoff plan and order seed"),
            ((schedule, digest(schedule), omitted), "including failures"),
            ((schedule, digest(schedule), wrong_outcome), "outcome differs"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                replay_handoffs(controls, *capture, acquisition=order)

    def test_schedule_and_journal_bind_every_slot_to_the_compared_captures(self):
        left_plan, left_capture = arm(
            self.controls, "anthropic", "standard", "provider_export"
        )
        right_plan, right_capture = arm(
            self.controls, "anthropic", "grounded", "provider_export"
        )
        right_capture["records"][0]["response"] = None
        schedule = make_schedule(self.controls, left_plan, right_plan, 604)
        journal = journal_for(schedule, {"standard": left_capture, "grounded": right_capture})
        arms = sealed(left_plan, left_capture), sealed(right_plan, right_capture)
        order = (schedule, digest(schedule), journal)
        checked = compare(self.controls, *arms, acquisition=order)["acquisition_order"]
        self.assertEqual(checked["verified_slots"], 1152)
        self.assertEqual(checked["failed_attempts"], 1)
        self.assertEqual(
            checked["first_condition_counts_per_trial"],
            {
                "1": {"standard": 144, "grounded": 144},
                "2": {"standard": 144, "grounded": 144},
            },
        )
        self.assertFalse(checked["journal_timestamps_authenticated"])
        self.assertEqual(checked["journal_sha256"], digest(journal))
        for change, error in (
            ("slot_order", "Journal order or request differs"),
            ("request_id", "Journal outcome differs"),
            ("timestamp", "timestamps overlap or reverse"),
        ):
            with self.subTest(change=change):
                edited = deepcopy(journal)
                rows = edited["records"]
                if change == "slot_order":
                    rows[0], rows[1] = rows[1], rows[0]
                elif change == "request_id":
                    rows[0]["provider_request_id"] = "unrelated-request"
                else:
                    rows[1]["started_at"] = rows[0]["started_at"]
                with self.assertRaisesRegex(ValueError, error):
                    compare(
                        self.controls,
                        *arms,
                        acquisition=(schedule, digest(schedule), edited),
                    )
        rebuilt_wrongly = dict(schedule, order_seed=605)
        with self.assertRaisesRegex(ValueError, "join plans and order seed"):
            compare(
                self.controls,
                *arms,
                acquisition=(rebuilt_wrongly, digest(rebuilt_wrongly), journal),
            )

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
