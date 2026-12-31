import json
import unittest
from copy import deepcopy
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_frozen_acquisition import captures_for, fixture_journal
from test_frozen_study import build_fixture, fixture_artifacts, saved_capture
from test_frozen_usage import declared_study_fixture
from test_study_manifest import calibration_sources, settings_for
from test_study_output_caps import fixture_caps
from test_usage_reconciliation import PROGRAMS, receipt

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import canonical, digest
from aegvanta_bench.ledger import record_usage
from aegvanta_bench.metrics import rate
from experiments.calibration_family_risk import (
    DEFERRED,
    ESCALATED,
    FALSE_CLOSURE,
    paired_family_outcomes,
)
from experiments.frozen_acquisition import METHOD, make_schedule, requests_for
from experiments.frozen_acquisition import audit as audit_acquisition
from experiments.claim_review import comparison
from experiments.claim_review_adjudication import issue as issue_adjudication
from experiments.claim_review_adjudication import seal as seal_adjudication
from experiments.frozen_claim_review import BINDINGS, PARTITION, issue_review
from experiments.frozen_study import (
    INTERVAL,
    join_references,
    load_observations,
    make_plan,
    score_study,
)
from experiments.frozen_usage import collect_costs, reconcile_study
from experiments.offline_transcripts import normalize_capture_records
from experiments.paired_comparison import deltas
from experiments.request_budget import STATUSES
from experiments.study_evidence import (
    PAIRED_FAMILY_OUTCOMES,
    check_family_intervals,
    verify_acquisition_replay,
    verify_reports,
    verify_score_replay,
)
from experiments.study_manifest import build_manifest


def pin(reports):
    files = {name: canonical(report) for name, report in reports.items()}
    return {name: (raw, sha256(raw).hexdigest()) for name, raw in files.items()}


def add_family_comparisons(reports, count):
    statuses = {str(i): DEFERRED for i in range(count)}
    for model in reports["score"]["models"].values():
        model["comparison"][PAIRED_FAMILY_OUTCOMES] = paired_family_outcomes(
            statuses, statuses
        )
        for arm in model["arms"].values():
            arm["selective_policy"] = {
                "threshold": None,
                "fit_partition": "pilot/calibration",
                "exploratory_family_false_closure": {
                    "escalation_required_families": count,
                    "confidence_cutoff": None,
                    "families_with_false_benign_closure": 0,
                    "families_escalated_without_false_closure": 0,
                    "families_with_all_required_slots_deferred": count,
                    "observed_false_closure_rate": 0.0 if count else None,
                },
            }


def report_fixture(
    profile, kind="synthetic_fixture", *, review_plan=None, observations=None
):
    settings = settings_for(profile, kind)
    settings.update(
        version=2, output_token_caps=fixture_caps(profile), calibration_repeats=1
    )
    if review_plan is not None:
        settings["semantic_review_plan_sha256"] = sha256(
            canonical(review_plan)
        ).hexdigest()
    if observations is not None:
        settings["custody"]["observations_sha256"] = sha256(observations).hexdigest()
    calibration = calibration_sources(settings)
    manifest = build_manifest(settings, calibration)
    design = manifest["design"]
    models, conditions = design["models"], design["conditions"]
    per_arm = design["main_calls"] // (len(models) * len(conditions))
    complete = design["held_out_family_count"] * design["repeats"]
    scope = {
        "version": 1,
        "provider": profile,
        "source_kind": kind,
        "study_manifest_sha256": manifest["manifest_sha256"],
    }
    acquisition = {
        **scope,
        "method": METHOD,
        "verified_slots": design["main_calls"],
        "failed_attempts": len(models),
        "schedule_sha256": digest("fixture-schedule"),
        "requests_sha256": digest("fixture-requests"),
        "journal_sha256": digest("fixture-journal"),
        "plan_sha256": {},
        "transcript_sha256": {},
    }
    score = {
        **scope,
        "interval": INTERVAL,
        "families_scored": design["held_out_family_count"],
        "analysis": "synthetic_scoring_rehearsal"
        if kind == "synthetic_fixture"
        else "declared_held_out_captures",
        "models": {},
    }
    failures = {
        **scope,
        "interval": INTERVAL,
        "family_count": design["held_out_family_count"],
        "analysis": "exploratory_paired_acquisition_failures",
        "distinct_saved_response_body_count": design["main_calls"] - len(models),
        "models": {},
    }
    groups = {
        ("pilot/calibration", plan["model"], plan["condition"]): transcript
        for plan, transcript, _ in calibration
    }
    for model, condition in product(models, conditions):
        failed = int(condition == "standard")
        links = {
            "plan_sha256": digest("fixture-plan", profile, model, condition),
            "transcript_sha256": digest(
                "fixture-transcript", profile, model, condition
            ),
        }
        for name, checksum in links.items():
            acquisition[name].setdefault(model, {})[condition] = checksum
        score["models"].setdefault(model, {"arms": {}})["arms"][condition] = {
            **links,
            "failed_attempts": failed,
            "metrics": {
                "cases": per_arm,
                "invalid_outputs": failed,
                "claim_count": per_arm - failed,
                "unsupported_claim_count": 0,
                "unsupported_assertion_rate": 0.0,
                "confidence_n": per_arm - failed,
            },
        }
        failures["models"].setdefault(model, {"arms": {}})["arms"][condition] = {
            **links,
            "model": model,
            "condition": condition,
            "provider": profile,
            "capture_sha256": digest("fixture-capture", model, condition),
            "source_kind": kind,
            "failed_attempts": failed,
            "scheduled_slots": per_arm,
            "failed_attempts_by_reason": {"missing_saved_response": 1}
            if failed
            else {},
            "request_caps_by_attempt": [
                {
                    "output_token_cap": settings["output_token_caps"][model],
                    "attempts": per_arm,
                }
            ],
        }
        groups["study", model, condition] = {
            "records": [
                {
                    "status": "failed" if i < failed else "response",
                    "provider_request_id": f"fictional-main-{model}-{condition}-{i}",
                }
                for i in range(per_arm)
            ]
        }
    for model in score["models"].values():
        totals = {}
        for condition, arm in model["arms"].items():
            failed = arm["failed_attempts"]
            counts = {
                "unsupported_assertion_rate": (0, per_arm - failed),
                "complete_case_accuracy": (complete, complete),
                "invalid_output_rate": (failed, per_arm),
                "invalid_or_unsupported_output_rate": (failed, per_arm),
            }
            totals[condition] = {
                key: {
                    "numerator": numerator,
                    "denominator": denominator,
                    "rate": rate(numerator, denominator),
                }
                for key, (numerator, denominator) in counts.items()
            }
        model["comparison"] = {
            "delta_direction": "grounded_minus_standard",
            "endpoints": totals,
            "deltas": deltas(totals),
            "complete_case_pairs": {
                "both_correct": complete,
                "standard_only_correct": 0,
                "grounded_only_correct": 0,
                "neither_correct": 0,
            },
        }
    budget = {
        "version": 1,
        "profile": profile,
        "source_kind": kind,
        "schedule_sha256": acquisition["schedule_sha256"],
        "requests_sha256": acquisition["requests_sha256"],
        "planning_scope_sha256": design["planning_scope_sha256"],
        "budget_assumptions_sha256": digest("fixture-assumptions"),
        "estimate_within_supplied_budget": True,
        "main_output_limits_verified": True,
        "main_output_limit_counts_by_model": {
            model: {
                status: per_arm * len(conditions)
                if status == "within_assumption"
                else 0
                for status in STATUSES
            }
            for model in models
        },
        "execution_authorized": False,
    }
    reports = dict(
        manifest=manifest,
        acquisition=acquisition,
        score=score,
        failures=failures,
        budget=budget,
    )
    if kind == "provider_export":
        program = PROGRAMS[profile]
        reports["usage"] = {
            "version": 1,
            "analysis": "frozen_study_usage_reconciliation",
            "study_manifest_sha256": manifest["manifest_sha256"],
            "provider": profile,
            "score_file_sha256": sha256(canonical(score)).hexdigest(),
            "expected_program": program,
            **collect_costs(groups, {}, profile, program),
        }
    return reports


def usage_replay_fixture(profile, root):
    reports = report_fixture(profile, "provider_export")
    settings = reports["manifest"]["settings"]
    manifest, _, score, arms, calibration = declared_study_fixture(
        profile, settings=settings
    )
    acquisition, failures = reports["acquisition"], reports["failures"]
    failed = 0
    for model, entry in score["models"].items():
        for condition, arm in entry["arms"].items():
            for name in ("plan_sha256", "transcript_sha256"):
                acquisition[name][model][condition] = arm[name]
                failures["models"][model]["arms"][condition][name] = arm[name]
            count = arm["failed_attempts"]
            diagnosed = failures["models"][model]["arms"][condition]
            diagnosed["failed_attempts"] = count
            diagnosed["failed_attempts_by_reason"] = (
                {"missing_saved_response": count} if count else {}
            )
            failed += count
    reports["score"]["models"] = score["models"]
    acquisition["failed_attempts"] = failed
    failures["distinct_saved_response_body_count"] = (
        acquisition["verified_slots"] - failed
    )
    program = PROGRAMS[profile]
    database = root / "usage.sqlite"
    for plan, transcript, *_ in (arms[0], calibration[0]):
        request_id = transcript["records"][0]["provider_request_id"]
        record_usage(database, receipt(request_id, profile, model=plan["model"]))
    raw = canonical(reports["score"])
    reports["usage"] = reconcile_study(
        manifest,
        settings,
        raw,
        sha256(raw).hexdigest(),
        arms,
        calibration,
        database,
        program,
    )

    def write_groups(name, groups):
        result = []
        for index, group in enumerate(groups):
            paths = []
            for position, document in enumerate(group):
                path = root / f"{name}-{index}-{position}.json"
                path.write_bytes(canonical(document))
                paths.append(path)
            result.append(paths)
        return result

    return reports, {
        "calibration": write_groups("calibration", calibration),
        "arms": write_groups("arm", arms),
        "database": database,
    }


def review_fixture(reports, source="synthetic_fixture"):
    manifest, acquisition = reports["manifest"], reports["acquisition"]
    design = manifest["design"]
    arms = sorted(product(design["models"], design["conditions"]))
    planned = 2 * len(design["variants"]) * len(arms)
    return {
        "version": 1,
        "partition": PARTITION,
        "study_manifest_sha256": manifest["manifest_sha256"],
        "transcript_source": manifest["settings"]["source_kind"],
        "review_plan_sha256": manifest["settings"]["semantic_review_plan_sha256"],
        "ratings_source": source,
        "provider_origin_verified": False,
        "human_independence_verified": False,
        "trial": 2,
        "sampled_families": 2,
        "claim_count": planned - 1,
        "response_counts": {
            "planned": planned,
            "failed": 1,
            "invalid_prediction": 0,
            "valid_prediction": planned - 1,
        },
        "file_sha256": {
            name: digest("fictional-review-file", name)
            for name in ("packet", "custodian", "first", "second")
        },
        "disagreements": [{"item": "PRIVATE-REVIEW-ALIAS", "predicate": "fixture"}],
        **{
            name: digest(
                [acquisition[name][model][condition] for model, condition in arms]
            )
            for name in ("plan_sha256", "transcript_sha256")
        },
    }


class StudyEvidenceTests(unittest.TestCase):
    def test_combined_review_replay_checks_projection_before_agreement(self):
        plan = {"version": 1, "trial": 2, "families": 2, "sampling_seed": 604}
        raw, _ = fixture_artifacts("openai", 3)
        reports = report_fixture("openai", review_plan=plan, observations=raw)
        reports["review_plan"] = plan
        manifest = reports["manifest"]
        calibration = calibration_sources(manifest["settings"])
        cohort = load_observations(raw, manifest)
        captures = []
        for arm in manifest["calibration"]:
            model, condition = arm["model"], arm["condition"]
            arm_plan = make_plan(manifest, cohort, condition, model, condition)
            capture = saved_capture(
                arm_plan,
                cohort,
                output_token_cap=manifest["settings"]["output_token_caps"][model],
            )
            if condition == "standard":
                capture["records"][0]["response"] = None
            transcript = normalize_capture_records(arm_plan, capture)
            captures.append((arm_plan, transcript))
            for name, value in (
                ("plan_sha256", digest(arm_plan)),
                ("transcript_sha256", digest(transcript)),
            ):
                reports["acquisition"][name][model][condition] = value
                for report in ("score", "failures"):
                    reports[report]["models"][model]["arms"][condition][name] = value

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            observations = root / "observations.json"
            observations.write_bytes(raw)

            def persisted(name, groups):
                paths = []
                for index, group in enumerate(groups):
                    files = [
                        root / f"{name}-{index}-{field}.json"
                        for field in range(len(group))
                    ]
                    for file, document in zip(files, group, strict=True):
                        write_json(file, document)
                    paths.append(files)
                return paths

            inputs = {
                "observations": observations,
                "calibration": persisted("calibration", calibration),
                "arms": persisted("capture", captures),
            }
            review_root = root / "issued"
            issue_review(
                manifest, cohort, canonical(plan), captures, calibration, review_root
            )
            packet = review_root / "reviewer/packet.json"
            custody = review_root / "custody/custodian.json"
            issue = json.loads((review_root / "custody/issue-receipt.json").read_bytes())
            ratings = [
                {"item": row["item"], "judgment": "supported", "rationale": "Fixture"}
                for row in json.loads(packet.read_bytes())["items"]
            ]
            first, second = root / "first.json", root / "second.json"
            write_json(first, ratings)
            write_json(
                second,
                [
                    {**row, "judgment": "contradicted"} if i < 2 else row
                    for i, row in enumerate(ratings)
                ],
            )

            def repin_agreement(packet_path, custody_path):
                paths = (packet_path, custody_path, first, second)
                packet_pin, custody_pin = (
                    sha256(path.read_bytes()).hexdigest() for path in paths[:2]
                )
                reports["review_issue"] = {
                    **issue,
                    "packet_sha256": packet_pin,
                    "custodian_sha256": custody_pin,
                }
                reports["review"] = comparison(
                    *paths,
                    packet_pin,
                    custody_pin,
                    "synthetic_fixture",
                    partition=PARTITION,
                    binding_fields=BINDINGS,
                    include_family_intervals=True,
                )
                return paths

            paths = repin_agreement(packet, custody)
            with self.assertRaisesRegex(ValueError, "requires agreement replay inputs"):
                verify_reports(pin(reports), review_source_replay=inputs)
            with patch(
                "experiments.study_evidence.join_references",
                side_effect=AssertionError("source replay opened the reference join"),
            ):
                receipt = verify_reports(
                    pin(reports), review_replay=paths, review_source_replay=inputs
                )
            semantic = receipt["semantic_review"]
            self.assertEqual(semantic["source_replay"]["observation_cases"], len(cohort))
            self.assertEqual(len(semantic["source_replay"]["content_sha256"]), 64)
            self.assertEqual(len(semantic["review_content_sha256"]), 64)
            self.assertEqual(receipt["held_out_cases_loaded"], 0)
            self.assertNotIn("score_replay", receipt)

            original = {
                name: (path, reports["review"]["file_sha256"][name])
                for name, path in (
                    ("packet", packet),
                    ("first", first),
                    ("second", second),
                )
            }
            third = root / "third.json"
            write_json(
                third,
                [
                    {**row, "judgment": judgment, "rationale": "Private third rationale"}
                    for row, judgment in zip(ratings, ("unestablished", "unresolved"))
                ],
            )
            third_file = third, sha256(third.read_bytes()).hexdigest()
            third_directory = root / "third-review"
            third_issue = issue_adjudication(original, third_directory)
            reports["adjudication"] = seal_adjudication(
                original, third_directory, third_issue, third_file, "synthetic_fixture"
            )
            third_paths = (third_directory, third)
            with self.assertRaisesRegex(ValueError, "replay inputs together"):
                verify_reports(pin(reports), review_replay=paths)
            with self.assertRaisesRegex(ValueError, "replay of the original agreement"):
                verify_reports(pin(reports), adjudication_replay=third_paths)
            with patch(
                "experiments.study_evidence.join_references",
                side_effect=AssertionError("adjudication opened the reference join"),
            ):
                with_third = verify_reports(
                    pin(reports), review_replay=paths, adjudication_replay=third_paths
                )
            initial = with_third["semantic_review"]
            followup = initial["adjudication"]
            self.assertEqual(
                initial["review_content_sha256"], semantic["review_content_sha256"]
            )
            self.assertEqual(with_third["held_out_cases_loaded"], 0)
            self.assertNotIn("score_replay", with_third)
            self.assertEqual(
                followup,
                {
                    "content_sha256": sha256(
                        canonical(reports["adjudication"])
                    ).hexdigest(),
                    "adjudication_source": "synthetic_fixture",
                    "disputed_claims": 2,
                    "outcomes": {
                        "matches_first": 0,
                        "matches_second": 0,
                        "matches_neither": 1,
                        "unresolved": 1,
                    },
                    "human_independence_verified": False,
                },
            )
            self.assertNotIn("Private third rationale", json.dumps(with_third))
            genuine = reports["adjudication"]
            reports["adjudication"] = {
                **genuine,
                "outcomes": {**genuine["outcomes"], "unresolved": 0},
            }
            with self.assertRaisesRegex(
                ValueError, "adjudication differs from deterministic replay"
            ):
                verify_reports(
                    pin(reports), review_replay=paths, adjudication_replay=third_paths
                )

            swapped = {**original, "first": original["second"], "second": original["first"]}
            foreign_directory = root / "other-review"
            foreign_issue = issue_adjudication(swapped, foreign_directory)
            reports["adjudication"] = seal_adjudication(
                swapped, foreign_directory, foreign_issue, third_file, "synthetic_fixture"
            )
            with self.assertRaisesRegex(
                ValueError, "reviewer files differ from the locked receipt"
            ):
                verify_reports(
                    pin(reports),
                    review_replay=paths,
                    adjudication_replay=(foreign_directory, third),
                )
            reports.pop("adjudication")

            altered_packet, altered_custody = root / "repinned.json", root / "mapping.json"
            changed = json.loads(packet.read_bytes())
            changed["items"][0]["citations"][0] = "E-" + "a" * 24
            write_json(altered_packet, changed)
            mapping = json.loads(custody.read_bytes())
            mapping["packet_file_sha256"] = sha256(altered_packet.read_bytes()).hexdigest()
            write_json(altered_custody, mapping)
            paths = repin_agreement(altered_packet, altered_custody)
            legacy = verify_reports(pin(reports), review_replay=paths)
            self.assertNotIn("source_replay", legacy["semantic_review"])
            with self.assertRaisesRegex(ValueError, "Issued packet differs"):
                verify_reports(
                    pin(reports), review_replay=paths, review_source_replay=inputs
                )

    def test_review_replay_requires_a_bound_issue_receipt_before_opening_review_inputs(
        self,
    ):
        plan = {"version": 1, "trial": 2, "families": 2, "sampling_seed": 604}
        reports = report_fixture("openai", review_plan=plan)
        review = review_fixture(reports)
        reports.update(review=review, review_plan=plan)
        nonexistent = (
            "packet-absent",
            "custody-absent",
            "first-absent",
            "second-absent",
        )
        with self.assertRaisesRegex(ValueError, "requires the pinned issue receipt"):
            verify_reports(pin(reports), review_replay=nonexistent)
        issue = {
            "version": 1,
            "study_manifest_sha256": review["study_manifest_sha256"],
            "review_plan_sha256": review["review_plan_sha256"],
            "sampled_families": review["sampled_families"],
            "packet_sha256": review["file_sha256"]["packet"],
            "custodian_sha256": review["file_sha256"]["custodian"],
            "blank_sha256": digest("blank-file"),
            "human_independence_verified": False,
        }
        reports["review_issue"] = issue
        linked = verify_reports(pin(reports))
        self.assertTrue(linked["semantic_review"]["issue_receipt_link_verified"])
        self.assertNotIn("review_content_sha256", linked["semantic_review"])
        issue["packet_sha256"] = digest("unrelated-packet")
        with self.assertRaisesRegex(
            ValueError, "issue receipt disagrees on packet_sha256"
        ):
            verify_reports(pin(reports), review_replay=nonexistent)

    def test_acquisition_replay_rejects_a_report_that_disagrees_with_its_source(self):
        manifest, calibration, observations, _ = build_fixture("openai")
        cohort = load_observations(observations, manifest)
        captures = captures_for(manifest, cohort)
        schedule = make_schedule(
            manifest, cohort, [plan for plan, _ in captures], calibration, 604
        )
        requests = canonical(requests_for(schedule, cohort))
        journal = fixture_journal(schedule, captures)
        report = audit_acquisition(
            manifest,
            cohort,
            captures,
            calibration,
            schedule,
            digest(schedule),
            requests,
            sha256(requests).hexdigest(),
            journal,
        )
        report["distinct_bodies"] += 1
        with TemporaryDirectory() as directory:
            root = Path(directory)
            schedule_file, requests_file, journal_file, budget_file = (
                root / f"{name}.json"
                for name in ("schedule", "requests", "journal", "budget")
            )
            schedule_file.write_bytes(canonical(schedule))
            requests_file.write_bytes(requests)
            journal_file.write_bytes(canonical(journal))
            inputs = (schedule_file, requests_file, journal_file, budget_file)
            with self.assertRaisesRegex(ValueError, "one raw capture per replay arm"):
                verify_acquisition_replay(
                    manifest,
                    cohort,
                    captures,
                    calibration,
                    reports={"acquisition": report},
                    acquisition_inputs=inputs,
                    raw_captures=[],
                )
            with self.assertRaisesRegex(
                ValueError, "Recorded acquisition report differs"
            ):
                verify_acquisition_replay(
                    manifest,
                    cohort,
                    captures,
                    calibration,
                    reports={"acquisition": report},
                    acquisition_inputs=inputs,
                    raw_captures=[root / "absent"] * len(captures),
                )

    def test_score_replay_recomputes_content_and_checks_calibration_before_custody(
        self,
    ):
        manifest, calibration, observations, references = build_fixture("openai")
        cohort = load_observations(observations, manifest)
        cases = join_references(cohort, references, manifest)
        arms = captures_for(manifest, cohort)
        report = score_study(manifest, cohort, cases, arms, calibration)
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def group(name, artifacts):
                paths = [
                    root / f"{name}-{index}.json" for index in range(len(artifacts))
                ]
                for path, artifact in zip(paths, artifacts, strict=True):
                    path.write_bytes(
                        artifact if isinstance(artifact, bytes) else canonical(artifact)
                    )
                return paths

            paths = {
                "custody": group(
                    "custody", (manifest["settings"], observations, references)
                ),
                "calibration": [
                    group(f"cal-{index}", parts)
                    for index, parts in enumerate(calibration)
                ],
                "arms": [
                    group(f"arm-{index}", parts) for index, parts in enumerate(arms)
                ],
            }
            with (
                patch("socket.socket", side_effect=AssertionError("Network accessed")),
                patch(
                    "aegvanta_bench.run.read_seed",
                    side_effect=AssertionError("Seed read"),
                ),
            ):
                replay = verify_score_replay(manifest, report, **paths)
                self.assertEqual(
                    replay,
                    {
                        "score_content_sha256": sha256(canonical(report)).hexdigest(),
                        "scored_cases": len(cases),
                    },
                )
                model = next(iter(report["models"].values()))
                model["arms"]["standard"]["metrics"]["unsupported_assertion_rate"] = 0.5
                with self.assertRaisesRegex(
                    ValueError, "differs from deterministic replay"
                ):
                    verify_score_replay(manifest, report, **paths)
            paths["calibration"][0][2].write_bytes(b"{}")
            with (
                patch(
                    "experiments.study_evidence.load_observations",
                    side_effect=AssertionError(
                        "Custody loaded before calibration verification"
                    ),
                ),
                self.assertRaisesRegex(ValueError, "Fit receipt differs"),
            ):
                verify_score_replay(manifest, report, **paths)

    def test_synthetic_report_sets_keep_provider_and_budget_scope_separate(self):
        for profile, expected in (("openai", 3240), ("anthropic", 4320)):
            with self.subTest(profile=profile):
                inputs = report_fixture(profile)
                with (
                    patch(
                        "socket.socket", side_effect=AssertionError("Network accessed")
                    ),
                    patch(
                        "sqlite3.connect", side_effect=AssertionError("Ledger opened")
                    ),
                ):
                    result = verify_reports(pin(inputs))
                self.assertEqual(result["provider"], profile)
                self.assertEqual(result["scheduled_main_slots"], expected)
                self.assertTrue(result["score_endpoint_totals_checked"])
                self.assertEqual(result["held_out_cases_loaded"], 0)
                self.assertIsNone(result["declared_usage_coverage"])
                self.assertNotIn("semantic_review", result)
                self.assertNotIn("fixed_cutoff_family_outcomes", result)
                self.assertFalse(result["execution_authorized"])

    def test_paired_outcome_scope_is_checked_with_a_repinned_score(self):
        reports = report_fixture("anthropic")
        models = reports["score"]["models"]
        first = next(iter(models))
        for families in (0, 1, 3):
            add_family_comparisons(reports, families)
            outcome = verify_reports(pin(reports))["fixed_cutoff_family_outcomes"]
            self.assertEqual(outcome["by_model"], dict.fromkeys(models, families))
            self.assertTrue(outcome["interval_support_checked"])

        for defect, message in (
            ("arm_totals", "fixed-cutoff arm totals"),
            ("arm_rate", "observed_false_closure_rate"),
            ("incorrect_cutoff", "fixed-cutoff arm policy"),
            ("incorrect_delta", "fixed-cutoff rate differences"),
            ("unsupported_interval", "outside its transition support"),
            ("partial", "must cover every model"),
        ):
            changed = deepcopy(reports)
            model = changed["score"]["models"][first]
            pair = model["comparison"][PAIRED_FAMILY_OUTCOMES]
            policy = model["arms"]["standard"]["selective_policy"]
            if defect == "arm_totals":
                table = pair["transitions_standard_to_grounded"]
                table[DEFERRED][DEFERRED] -= 1
                table[ESCALATED][DEFERRED] += 1
            elif defect == "incorrect_cutoff":
                policy["threshold"] = 0.95
            elif defect == "arm_rate":
                policy["exploratory_family_false_closure"][
                    "observed_false_closure_rate"
                ] = 0.5
            elif defect == "incorrect_delta":
                pair["rate_deltas"][DEFERRED] = 0.25
            elif defect == "unsupported_interval":
                pair["intervals"]["rate_deltas"][DEFERRED]["interval_95"] = [0, 1]
            elif defect == "partial":
                model["comparison"].pop(PAIRED_FAMILY_OUTCOMES)
            with (
                self.subTest(defect=defect),
                self.assertRaisesRegex(ValueError, message),
            ):
                verify_reports(pin(changed))

    def test_registered_endpoint_totals_reject_even_when_score_is_repinned(self):
        for profile in ("openai", "anthropic"):
            original = report_fixture(profile)
            for defect, message in (
                ("rate", "score arm disagrees on unsupported_assertion_rate"),
                ("claims", "inconsistent claim or invalid-output counts"),
                ("failed", "inconsistent claim or invalid-output counts"),
                ("claim_limit", "inconsistent claim or invalid-output counts"),
                ("pairs", "complete case pairs has inconsistent outcome counts"),
                ("accuracy", "score comparison disagrees on endpoints"),
                ("delta", "score comparison disagrees on deltas"),
                ("combined", "inconsistent invalid-or-unsupported count"),
            ):
                with self.subTest(profile=profile, defect=defect):
                    changed = deepcopy(original)
                    result = next(iter(changed["score"]["models"].values()))
                    metrics = result["arms"]["standard"]["metrics"]
                    comparison = result["comparison"]
                    endpoints = comparison["endpoints"]["standard"]
                    if defect == "rate":
                        metrics["unsupported_assertion_rate"] = 2
                    elif defect == "claims":
                        metrics["claim_count"] = 0
                    elif defect == "failed":
                        metrics["invalid_outputs"] = 0
                    elif defect == "claim_limit":
                        metrics["claim_count"] = 16 * metrics["cases"] + 1
                    elif defect == "pairs":
                        comparison["complete_case_pairs"]["neither_correct"] += 1
                    elif defect == "accuracy":
                        endpoints["complete_case_accuracy"]["rate"] = -1
                    elif defect == "delta":
                        comparison["deltas"]["unsupported_assertion_rate"] = 1
                    else:
                        endpoints["invalid_or_unsupported_output_rate"]["numerator"] += 1
                    with self.assertRaisesRegex(ValueError, message):
                        verify_reports(pin(changed))

    def test_arm_without_schema_valid_outputs_has_undefined_claim_rate(self):
        reports = report_fixture("openai")
        result = next(iter(reports["score"]["models"].values()))
        metrics = result["arms"]["standard"]["metrics"]
        slots = metrics["cases"]
        metrics.update(
            invalid_outputs=slots,
            claim_count=0,
            confidence_n=0,
            unsupported_assertion_rate=None,
        )
        comparison = result["comparison"]
        endpoints = comparison["endpoints"]["standard"]
        endpoints["unsupported_assertion_rate"].update(denominator=0, rate=None)
        endpoints["complete_case_accuracy"].update(numerator=0, rate=0.0)
        for endpoint in ("invalid_output_rate", "invalid_or_unsupported_output_rate"):
            endpoints[endpoint].update(numerator=slots, rate=1.0)
        comparison["deltas"] = deltas(comparison["endpoints"])
        with self.assertRaisesRegex(ValueError, "exceeds all valid responses"):
            verify_reports(pin(reports))
        pairs = comparison["complete_case_pairs"]
        pairs.update(grounded_only_correct=pairs["both_correct"], both_correct=0)
        receipt = verify_reports(pin(reports))
        self.assertTrue(receipt["score_endpoint_totals_checked"])

    def test_intervals_with_only_opposite_transitions_exclude_unreachable_differences(
        self,
    ):
        comparison = paired_family_outcomes(
            {"a": FALSE_CLOSURE, "b": ESCALATED},
            {"a": ESCALATED, "b": FALSE_CLOSURE},
        )
        intervals = comparison["intervals"]
        table = comparison["transitions_standard_to_grounded"]
        check_family_intervals(intervals, table, 2)
        intervals["rate_deltas"][FALSE_CLOSURE]["interval_95"] = [-1.0, 0.5]
        with self.assertRaisesRegex(ValueError, "outside its transition support"):
            check_family_intervals(intervals, table, 2)

    def test_separately_pinned_cross_study_reports_are_rejected(self):
        reports = report_fixture("openai")
        model = next(iter(reports["score"]["models"]))
        for role, action, error in (
            (
                "score",
                lambda doc: doc.update(study_manifest_sha256=digest("wrong-study")),
                "score disagrees on study_manifest_sha256",
            ),
            (
                "failures",
                lambda doc: doc["models"][model]["arms"]["standard"].update(
                    transcript_sha256=digest("unrelated-capture")
                ),
                "failure arm disagrees on transcript",
            ),
            (
                "budget",
                lambda doc: doc.update(schedule_sha256=digest("unrelated-schedule")),
                "budget disagrees on schedule_sha256",
            ),
        ):
            with self.subTest(role=role), self.assertRaisesRegex(ValueError, error):
                changed = deepcopy(reports)
                action(changed[role])
                verify_reports(pin(changed))
        files = pin(reports)
        raw, checksum = files["acquisition"]
        files["acquisition"] = raw + b" ", checksum
        with self.assertRaisesRegex(ValueError, "acquisition file differs"):
            verify_reports(files)

    def test_usage_must_preserve_provider_score_and_partial_coverage(self):
        reports = report_fixture("anthropic", "provider_export")
        result = verify_reports(pin(reports))
        self.assertEqual(
            result["declared_usage_coverage"],
            {
                "expected_program": PROGRAMS["anthropic"],
                "matched_slots": 0,
                "all_planned_slots_matched": False,
            },
        )
        self.assertFalse(result["billing_verified"])
        changed = deepcopy(reports)
        changed["usage"]["score_file_sha256"] = digest("unrelated-score-file")
        with self.assertRaisesRegex(ValueError, "usage disagrees on score_file_sha256"):
            verify_reports(pin(changed))
        changed = deepcopy(reports)
        changed["usage"]["expected_program"] = PROGRAMS["openai"]
        with self.assertRaisesRegex(
            ValueError, "matching provider export and funding program"
        ):
            verify_reports(pin(changed))

    def test_usage_replay_rechecks_partial_costs_for_each_provider(self):
        for profile in PROGRAMS:
            with self.subTest(profile=profile), TemporaryDirectory() as directory:
                reports, replay = usage_replay_fixture(profile, Path(directory))
                before = replay["database"].read_bytes()
                with patch(
                    "socket.socket", side_effect=AssertionError("Network accessed")
                ):
                    result = verify_reports(pin(reports), usage_replay=replay)
                    self.assertEqual(
                        result["declared_usage_coverage"],
                        {
                            "expected_program": PROGRAMS[profile],
                            "matched_slots": 2,
                            "all_planned_slots_matched": False,
                            "usage_report_content_sha256": sha256(
                                canonical(reports["usage"])
                            ).hexdigest(),
                        },
                    )
                    self.assertFalse(result["billing_verified"])
                    self.assertEqual(result["held_out_cases_loaded"], 0)
                    self.assertNotIn("score_replay", result)
                    self.assertNotIn(b"matched_gross_usd_estimate", canonical(result))
                    self.assertNotIn(b"fictional-study-request", canonical(result))

                    reports["usage"]["matched_gross_usd_estimate"] = "99999.00"
                    with self.assertRaisesRegex(
                        ValueError, "Recorded usage differs from deterministic replay"
                    ):
                        verify_reports(pin(reports), usage_replay=replay)
                self.assertEqual(replay["database"].read_bytes(), before)

    def test_usage_replay_requires_a_pinned_provider_report(self):
        with patch(
            "experiments.study_evidence.replay_usage_content",
            side_effect=AssertionError("Usage inputs opened before report validation"),
        ):
            with self.assertRaisesRegex(ValueError, "requires a pinned usage report"):
                verify_reports(pin(report_fixture("openai")), usage_replay={})
            reports = report_fixture("anthropic", "provider_export")
            reports["usage"]["expected_program"] = PROGRAMS["openai"]
            with self.assertRaisesRegex(ValueError, "matching provider export"):
                verify_reports(pin(reports), usage_replay={})

    def test_semantic_review_matches_all_arms_and_preserves_declared_ratings_source(
        self,
    ):
        for profile, source, expected in (
            ("openai", "synthetic_fixture", 12),
            ("anthropic", "declared_human", 24),
        ):
            with self.subTest(profile=profile, source=source):
                reports = report_fixture(profile)
                reports["review"] = review_fixture(reports, source)
                documents = pin(reports)
                result = verify_reports(documents)
                self.assertEqual(
                    result["semantic_review"],
                    {
                        "ratings_source": source,
                        "trial": 2,
                        "sampled_families": 2,
                        "planned_slots": expected,
                        "claim_count": expected - 1,
                        "sampling_plan_bytes_verified": False,
                        "human_independence_verified": False,
                    },
                )
                self.assertEqual(
                    result["report_file_sha256"]["review"], documents["review"][1]
                )
                self.assertNotIn(b"PRIVATE-REVIEW-ALIAS", canonical(result))

    def test_repinned_review_from_different_capture_or_plan_is_rejected(self):
        reports = report_fixture("anthropic")
        current = review_fixture(reports)
        for field, value in (
            ("transcript_sha256", digest("other-capture-set")),
            ("review_plan_sha256", digest("other-selection")),
            ("human_independence_verified", True),
        ):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, f"review disagrees on {field}"),
            ):
                reports["review"] = dict(current, **{field: value})
                verify_reports(pin(reports))

    def test_review_intervals_require_the_committed_plan_and_declared_sample(self):
        plan = {"version": 1, "trial": 2, "families": 2, "sampling_seed": 604}
        for profile in ("openai", "anthropic"):
            with self.subTest(profile=profile):
                reports = report_fixture(profile, review_plan=plan)
                review = review_fixture(reports)
                review["claim_families"] = 2
                review["family_cluster_agreement"] = {
                    "sampled_families": 2,
                    "families_with_claims": 2,
                }
                reports["review"] = review
                with self.assertRaisesRegex(
                    ValueError, "requires its committed review plan"
                ):
                    verify_reports(pin(reports))
                reports["review_plan"] = plan
                documents = pin(reports)
                receipt = verify_reports(documents)
                self.assertTrue(
                    receipt["semantic_review"]["sampling_plan_bytes_verified"]
                )
                self.assertEqual(
                    receipt["report_file_sha256"]["review_plan"],
                    documents["review_plan"][1],
                )
                self.assertNotIn(b"sampling_seed", canonical(receipt))
                for target, data, expected in (
                    (
                        "review",
                        {**review, "trial": 3},
                        "review frozen sample disagrees on trial",
                    ),
                    (
                        "review",
                        {**review, "sampled_families": 3},
                        "review frozen sample disagrees on sampled_families",
                    ),
                    (
                        "review_plan",
                        {**plan, "sampling_seed": 786},
                        "Review plan bytes differ",
                    ),
                    (
                        "review",
                        {**review, "claim_count": 0},
                        "inconsistent number of families",
                    ),
                    (
                        "review",
                        {**review, "claim_count": 999},
                        "inconsistent.*claims|disagree with its study or claims",
                    ),
                ):
                    with (
                        self.subTest(target=target, check=expected),
                        self.assertRaisesRegex(ValueError, expected),
                    ):
                        verify_reports(pin({**reports, target: data}))
                unpaired = {
                    name: report for name, report in reports.items() if name != "review"
                }
                with self.assertRaisesRegex(
                    ValueError, "semantic review comparison with its plan"
                ):
                    verify_reports(pin(unpaired))

    def test_verify_reports_rejects_malformed_nested_json_structures_with_value_error(self):
        reports = report_fixture("openai", "provider_export")
        model = reports["manifest"]["design"]["models"][0]

        minimal_manifest = {"manifest_sha256": digest({})}
        with self.assertRaisesRegex(ValueError, "manifest settings"):
            verify_reports(pin({**reports, "manifest": minimal_manifest}))

        bad_metrics_manifest = deepcopy(reports["manifest"])
        bad_metrics_manifest["metrics"] = []
        bad_metrics_manifest.pop("manifest_sha256")
        bad_metrics_manifest["manifest_sha256"] = digest(bad_metrics_manifest)
        with self.assertRaisesRegex(ValueError, "manifest metrics"):
            verify_reports(pin({**reports, "manifest": bad_metrics_manifest}))

        family_reports = report_fixture("openai")
        add_family_comparisons(family_reports, 2)
        family_reports["score"]["models"][model]["arms"]["standard"][
            "selective_policy"
        ] = []
        with self.assertRaisesRegex(ValueError, "fixed-cutoff arm policy"):
            verify_reports(pin(family_reports))

        for mutate, label, pattern in (
            (
                lambda r: r["score"]["models"].__setitem__(model, []),
                "score_model_list",
                "score model entry",
            ),
            (
                lambda r: r["score"]["models"][model].__setitem__("comparison", []),
                "score_comparison_list",
                "score comparison",
            ),
            (
                lambda r: r["score"]["models"][model]["comparison"][
                    "endpoints"
                ].__setitem__("standard", []),
                "score_endpoint_list",
                "score endpoint arm",
            ),
            (
                lambda r: r["failures"]["models"].__setitem__(model, []),
                "failures_model_list",
                "failures model entry",
            ),
            (
                lambda r: r["usage"].__setitem__("expected_program", []),
                "usage_program_list",
                "funding program",
            ),
            (
                lambda r: r["usage"]["phases"].__setitem__("study", []),
                "usage_phase_list",
                "usage phase",
            ),
            (
                lambda r: r["usage"]["phases"]["study"].__setitem__("arms", {}),
                "usage_arms_dict",
                "usage phase arms",
            ),
            (
                lambda r: r["budget"].pop("main_output_limit_counts_by_model"),
                "budget_missing_counts",
                "Invalid budget models",
            ),
        ):
            with self.subTest(case=label):
                changed = deepcopy(reports)
                mutate(changed)
                with self.assertRaisesRegex(ValueError, pattern):
                    verify_reports(pin(changed))

