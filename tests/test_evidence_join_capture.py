import json
import subprocess
import sys
import unittest
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.dataset import LABELS, canonical, digest, pilot_cases
from aegvanta_bench.providers import Baseline, Mock
from experiments.calibration_sensitivity import fit_threshold
from experiments.calibration_stress_capture import escalation_outcomes, replay
from experiments.capture_calibration import fit_capture
from experiments.evidence_join_capture import (
    CALIBRATION_STRESS,
    capture_plan,
    compare,
    handoff_schedule,
    load_controls,
    make_schedule,
    replay_handoffs,
    score_capture,
    verify_plan,
)
from experiments.evidence_join_controls import DESIGN, HANDOFF_DESIGN, HANDOFFS
from experiments.offline_transcripts import MAX_OUTPUT_CHARS, make_plan, normalize_capture, pilot_requests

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
    return plan, native_fixture(controls[0], plan, requests)


def native_fixture(cases, plan, requests):
    condition = plan["condition"]
    fixture = Baseline() if condition == "grounded" else Mock()
    records = []
    for trial in range(1, plan["repeats"] + 1):
        for case in cases:
            identifier = f"{condition}-{trial}-{case.case_id}"
            text = fixture.predict(case.observation, condition)
            if plan["provider"] == "openai":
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
                    if plan["source_kind"] == "provider_export"
                    else None,
                    "response": response,
                }
            )
    return {"version": 1, "plan_sha256": digest(plan), "records": records}


def sealed(plan, capture):
    raw = canonical(capture)
    return plan, raw, sha256(raw).hexdigest()


def calibration_fixture(provider, source, *, cap=256):
    plan = make_plan(
        source,
        f"calibration-{provider}",
        provider,
        "fixture-only",
        "grounded",
        2,
        partition="calibration",
        output_token_cap=cap,
    )
    cases = pilot_cases("calibration")
    return plan, native_fixture(
        cases, plan, pilot_requests(plan, partition="calibration")
    )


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


class CalibrationStressCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controls = load_controls(ROOT, CALIBRATION_STRESS)

    def test_escalation_bounds_preserve_failures_and_closed_cutoffs(self):
        benign, escalation, abstention = LABELS

        def record(family, prediction, confidence, *, failed=False):
            return {
                "truth": escalation,
                "family": family,
                "valid": prediction is not None,
                "prediction": prediction,
                "confidence": confidence,
                "acquisition_failed": failed,
            }

        rows = [
            record("active", escalation, 0.8),
            record("active", benign, 0.95),
            record("active", abstention, 0.95),
            record("active", benign, 0.7),
            record("closed", escalation, 0.95),
            record("active", None, None, failed=True),
            record("closed", None, None, failed=True),
            record("active", None, None),
            record("closed", None, None),
            dict(record("active", benign, 1.0), truth=benign),
        ]
        cutoffs = {"active": 0.8, "closed": None}
        report = escalation_outcomes(rows, cutoffs)
        self.assertEqual(report["planned_escalation_slots"], 9)
        self.assertEqual(report["unavailable_with_active_cutoff"], 2)
        self.assertEqual(
            report["observed_counts"],
            {
                "correct_escalation": 1,
                "false_benign_closure": 1,
                "model_abstention": 1,
                "below_cutoff_deferral": 1,
                "no_cutoff_deferral": 1,
                "acquisition_failed": 2,
                "invalid_output": 2,
            },
        )
        for outcome in report[
            "hypothetical_valid_replacements_at_fixed_cutoffs"
        ].values():
            self.assertEqual(
                outcome,
                {
                    "lower_count": 1,
                    "upper_count": 3,
                    "lower_rate": 1 / 9,
                    "upper_rate": 3 / 9,
                },
            )
        no_cutoff = escalation_outcomes(rows, dict.fromkeys(cutoffs))
        self.assertEqual(no_cutoff["unavailable_with_active_cutoff"], 0)
        self.assertEqual(no_cutoff["observed_counts"]["model_abstention"], 1)
        self.assertEqual(no_cutoff["observed_counts"]["no_cutoff_deferral"], 4)
        for outcome in no_cutoff[
            "hypothetical_valid_replacements_at_fixed_cutoffs"
        ].values():
            self.assertEqual(outcome["upper_rate"], 0)
        no_escalations = escalation_outcomes(rows[-1:], cutoffs)
        self.assertEqual(no_escalations["planned_escalation_slots"], 0)
        for outcome in no_escalations[
            "hypothetical_valid_replacements_at_fixed_cutoffs"
        ].values():
            self.assertIsNone(outcome["lower_rate"])
            self.assertIsNone(outcome["upper_rate"])

    def test_balanced_stress_replay_never_fits_on_stress_records(self):
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                plan, calibration = calibration_fixture(provider, "synthetic_fixture")
                calibrated = normalize_capture(
                    plan, calibration, partition="calibration"
                )
                fit = fit_capture(plan, calibrated)
                stress_plan, stress = arm(
                    self.controls, provider, "grounded", design=CALIBRATION_STRESS
                )
                self.assertEqual(
                    len(verify_plan(self.controls, stress_plan)["bodies"]), 72
                )
                escalation = next(
                    case.case_id
                    for case in self.controls[0]
                    if case.label == "escalation_required"
                )
                next(row for row in stress["records"] if row["case_id"] == escalation)[
                    "response"
                ] = None
                fits = []

                def record_fit(rows, risk):
                    fits.append(Counter(row["family"] for row in rows))
                    return fit_threshold(rows, risk)

                with (
                    patch(
                        "socket.socket", side_effect=AssertionError("Network accessed")
                    ),
                    patch(
                        "experiments.calibration_sensitivity.fit_threshold",
                        side_effect=record_fit,
                    ),
                ):
                    report = replay(
                        self.controls,
                        sealed(plan, calibration),
                        fit,
                        sealed(stress_plan, stress),
                    )
                self.assertEqual(
                    [sum(counts.values()) for counts in fits], [36] + [30] * 6
                )
                self.assertEqual(
                    {next(iter(fits[0].keys() - fold.keys())) for fold in fits[1:]},
                    set(fits[0]),
                )
                self.assertEqual(report["calibration"]["fit_sha256"], digest(fit))
                self.assertEqual(
                    report["calibration"]["fit_support"][
                        "escalation_required_families"
                    ],
                    1,
                )
                self.assertEqual(
                    report["stress"]["reference_counts"],
                    dict.fromkeys(
                        (
                            "benign",
                            "escalation_required",
                            "insufficient_evidence",
                        ),
                        48,
                    ),
                )
                self.assertEqual(report["stress"]["support"]["families"], 6)
                self.assertEqual(report["stress"]["failed_attempts"], 1)
                self.assertEqual(report["stress"]["invalid_outputs"], 1)
                self.assertEqual(
                    report["fixed_original_fit"]["pooled"]["correct_escalations"], 47
                )
                self.assertEqual(
                    report["exclude_source_family_from_fit"]["pooled"][
                        "deferred_escalations"
                    ],
                    1,
                )
                for analysis in (
                    "fixed_original_fit",
                    "exclude_source_family_from_fit",
                ):
                    outcome = report[analysis]["escalation_outcomes"]
                    self.assertEqual(outcome["planned_escalation_slots"], 48)
                    self.assertEqual(
                        outcome["observed_counts"]["acquisition_failed"], 1
                    )
                    self.assertEqual(outcome["observed_counts"]["model_abstention"], 0)
                    bounds = outcome["hypothetical_valid_replacements_at_fixed_cutoffs"]
                    self.assertEqual(bounds["correct_escalation"]["lower_count"], 47)
                    self.assertEqual(bounds["correct_escalation"]["upper_count"], 48)
                    self.assertEqual(bounds["false_benign_closure"]["upper_count"], 1)
                self.assertEqual(report["source_kind"], "synthetic_fixture")
                for fact in (
                    "stress_controls_used_for_fitting",
                    "independent_final_test",
                    "provider_origin_verified",
                ):
                    self.assertFalse(report[fact])
                self.assertEqual(report["api_calls_this_command"], 0)

    def test_rejects_inconsistent_locks_fit_config_and_reused_native_ids(self):
        # These invented native IDs exercise the provider-export validation path.
        source = "provider_export"
        plan, calibration = calibration_fixture("openai", source)
        stress_plan, stress = arm(
            self.controls, "openai", "grounded", source, design=CALIBRATION_STRESS
        )
        fit = fit_capture(
            plan, normalize_capture(plan, calibration, partition="calibration")
        )
        original, locked_stress = sealed(plan, calibration), sealed(stress_plan, stress)
        for field, value, message in (
            ("partition", "pilot/development", "original public pilot calibration"),
            ("output_token_cap", 512, "disagree on output_token_cap"),
            ("capture_id", stress_plan["capture_id"], "separate capture IDs"),
            ("source_kind", "synthetic_fixture", "disagree on source_kind"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                replay(
                    self.controls,
                    (dict(plan, **{field: value}), *original[1:]),
                    fit,
                    locked_stress,
                )
        for damaged_fit, other_stress, message in (
            (dict(fit, version=9), locked_stress, "Fit receipt differs"),
            (
                fit,
                (stress_plan, locked_stress[1] + b" ", locked_stress[2]),
                "recorded SHA-256",
            ),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(ValueError, message),
            ):
                replay(self.controls, original, damaged_fit, other_stress)
        for field, message in (
            ("provider_request_id", "reuse a provider request ID"),
            ("response", "reuse a provider response body ID"),
        ):
            duplicate = deepcopy(stress)
            duplicate["records"][0][field] = calibration["records"][0][field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                replay(self.controls, original, fit, sealed(stress_plan, duplicate))


class EvidenceJoinCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.controls = load_controls(ROOT)

    def test_oversized_completed_capture_keeps_its_slot(self):
        plan, capture = arm(self.controls, "anthropic", "grounded")
        first = capture["records"][0]
        text = first["response"]["content"][0]["text"]
        first["response"]["content"][0]["text"] = text.ljust(MAX_OUTPUT_CHARS + 1)
        scored, _, _ = score_capture(self.controls, *sealed(plan, capture))
        result = scored[first["trial"], first["case_id"]]
        self.assertFalse(result["valid"])
        self.assertFalse(result["acquisition_failed"])
        self.assertEqual(len(scored), len(capture["records"]))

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

    def test_non_object_plan_rejected_cleanly(self):
        left_plan, left_capture = arm(
            self.controls, "openai", "standard", "synthetic_fixture"
        )
        right_plan, right_capture = arm(
            self.controls, "openai", "grounded", "synthetic_fixture"
        )
        with self.assertRaisesRegex(ValueError, "matched evidence-join plans"):
            make_schedule(self.controls, [], right_plan, 604)
        with self.assertRaisesRegex(ValueError, "matched evidence-join plans"):
            compare(
                self.controls,
                ([], b"{}", "0" * 64),
                sealed(right_plan, right_capture),
            )
        with self.assertRaisesRegex(ValueError, "handoff crossover capture plan"):
            handoff_schedule(self.controls, [], 604)
        with self.assertRaisesRegex(ValueError, "handoff crossover capture plan"):
            replay_handoffs(self.controls, [], b"{}", "0" * 64)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad.json"
            bad.write_text("[]", encoding="utf-8")
            good = root / "good.json"
            good.write_text(json.dumps(right_plan), encoding="utf-8")
            cap = root / "capture.json"
            raw = canonical(right_capture)
            cap.write_bytes(raw)
            digest_hex = sha256(raw).hexdigest()
            out = root / "out.json"
            for argv in (
                [
                    "schedule",
                    "--standard-plan", str(bad),
                    "--grounded-plan", str(good),
                    "--order-seed", "604",
                    "--out", str(out),
                ],
                [
                    "compare",
                    "--standard", str(bad), str(cap), digest_hex,
                    "--grounded", str(good), str(cap), digest_hex,
                    "--out", str(out),
                ],
            ):
                proc = subprocess.run(
                    [sys.executable, "-m", "experiments.evidence_join_capture", *argv],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn("matched evidence-join plans", proc.stderr)
                self.assertFalse(out.exists())

            for argv, expected_msg in (
                (["requests", "--plan", str(bad), "--out", str(out)], "Invalid join capture plan fields"),
                (["handoff-schedule", "--plan", str(bad), "--order-seed", "604", "--out", str(out)], "Use a handoff crossover capture plan"),
                (["handoff-replay", "--plan", str(bad), "--capture", str(cap), "--capture-sha256", digest_hex, "--out", str(out)], "Use a handoff crossover capture plan"),
            ):
                proc = subprocess.run(
                    [sys.executable, "-m", "experiments.evidence_join_capture", *argv],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn(expected_msg, proc.stderr)
                self.assertFalse(out.exists())

