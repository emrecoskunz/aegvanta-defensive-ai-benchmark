import json
import re
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import canonical
from aegvanta_bench.providers import Mock
from experiments.claim_review import comparison
from experiments.frozen_claim_review import (
    BINDINGS,
    PARTITION,
    issue_review,
    select_review,
    verify_issued_source,
    visible_evidence,
)
from experiments.frozen_study import load_observations, make_plan
from experiments.offline_transcripts import normalize_capture_records
from experiments.pilot_review_form import render
from experiments.review_intervals import family_cluster_agreement
from experiments.study_manifest import build_manifest
from test_frozen_study import fixture_artifacts, saved_capture
from test_study_manifest import calibration_sources, settings_for


def review_fixture(profile):
    raw, references = fixture_artifacts(profile, 3)
    review_plan = b'{"version":1,"trial":2,"families":2,"sampling_seed":604}'
    settings = settings_for(profile)
    settings["custody"]["observations_sha256"] = sha256(raw).hexdigest()
    settings["custody"]["references_sha256"] = sha256(references).hexdigest()
    settings["semantic_review_plan_sha256"] = sha256(review_plan).hexdigest()
    calibration = calibration_sources(settings)
    manifest = build_manifest(settings, calibration)
    cohort = load_observations(raw, manifest)
    trial, families = select_review(manifest, cohort, review_plan)
    captures = []
    for arm in manifest["calibration"]:
        model, condition = arm["model"], arm["condition"]
        plan = make_plan(manifest, cohort, f"new-{condition}-{model}", model, condition)
        capture = saved_capture(plan, cohort, Mock())
        selected = [
            row
            for row in capture["records"]
            if row["trial"] == trial and cohort[row["case_id"]]["family"] in families
        ]
        selected[0]["response"] = None
        saved = selected[1]["response"]
        blocks = (
            saved["output"][0]["content"] if profile == "openai" else saved["content"]
        )
        blocks[0]["text"] = "invalid synthetic response"
        captures.append((plan, normalize_capture_records(plan, capture)))
    return manifest, cohort, review_plan, captures, calibration


class FrozenClaimReviewTests(unittest.TestCase):
    def test_form_projects_frozen_claims_and_preserves_absent_citation_alias(self):
        fixture = review_fixture("openai")
        with TemporaryDirectory() as temp:
            issue_review(*fixture, Path(temp) / "review")
            path = Path(temp) / "review" / "reviewer" / "packet.json"
            packet = json.loads(path.read_bytes())
        claim = packet["items"][0]
        missing = "E-" + "d" * 24
        claim["citations"] = [missing]
        form = render(packet, sha256(canonical(packet)).hexdigest())
        payload = json.loads(
            re.search(
                rb'<script id="review-data" type="application/json">(.*?)</script>',
                form,
                re.DOTALL,
            ).group(1)
        )
        self.assertEqual(payload["items"][0]["citations"], [missing])
        event_ids = {
            event["id"]
            for event in payload["observations"][claim["observation"]]["evidence"]
        }
        self.assertNotIn(missing, event_ids)
        event = packet["observations"][claim["observation"]]["evidence"][0]
        nested = event["data"] if event["source"] == "wazuh" else event["win"]["eventdata"]
        nested["reviewer_hidden_note"] = "private fixture field"
        with self.assertRaisesRegex(ValueError, "Invalid .* fields"):
            render(packet, "1" * 64)

    def test_study_review_is_withheld_after_final_receipt_write_failure(self):
        fixture = review_fixture("openai")

        def write(path, data):
            if path.name == "issue-receipt.json":
                raise OSError("test final receipt write failure")
            write_json(path, data)

        with TemporaryDirectory() as temp:
            parent = Path(temp)
            root = parent / "review"
            with patch("experiments.frozen_claim_review.write_json", write):
                with self.assertRaisesRegex(OSError, "final receipt write failure"):
                    issue_review(*fixture, root)
            self.assertEqual(list(parent.iterdir()), [])
            issue_review(*fixture, root)
            receipt = json.loads((root / "custody/issue-receipt.json").read_bytes())
            packet = root / "reviewer/packet.json"
            self.assertEqual(
                receipt["packet_sha256"], sha256(packet.read_bytes()).hexdigest()
            )

    def test_pooled_reviewer_packet_excludes_custody_and_preserves_all_sampled_slots(
        self,
    ):
        for profile, arm_count in (("openai", 2), ("anthropic", 4)):
            with self.subTest(profile=profile), TemporaryDirectory() as tmp:
                inputs = review_fixture(profile)
                manifest, cohort, review_plan, captures, calibration = inputs
                root = Path(tmp) / "review"
                with patch(
                    "socket.socket", side_effect=AssertionError("network accessed")
                ):
                    issue_review(
                        manifest,
                        cohort,
                        review_plan,
                        reversed(captures),
                        calibration,
                        root,
                    )
                packet_file = root / "reviewer" / "packet.json"
                blank_file = root / "reviewer" / "blank.json"
                key_file = root / "custody" / "custodian.json"
                receipt = json.loads(
                    (root / "custody" / "issue-receipt.json").read_bytes()
                )
                self.assertEqual(
                    {p.name for p in packet_file.parent.iterdir()},
                    {"packet.json", "blank.json"},
                )
                raw = packet_file.read_text(encoding="utf-8")
                for hidden in (
                    "unverified_handoff",
                    "synthetic-policy",
                    "confidence",
                    "decision",
                    "machine_supported",
                    "condition",
                    *manifest["design"]["models"],
                    *list(cohort),
                    *{row["family"] for row in cohort.values()},
                ):
                    self.assertNotIn(hidden, raw)
                custody = json.loads(key_file.read_bytes())
                self.assertNotIn(custody["blinding_key"], raw)
                self.assertNotIn(custody["blinding_key"], blank_file.read_text())
                packet = json.loads(raw)
                self.assertEqual(
                    custody["counts"],
                    {
                        "planned": arm_count * 6,
                        "failed": arm_count,
                        "invalid_prediction": arm_count,
                        "valid_prediction": arm_count * 4,
                    },
                )
                self.assertEqual(custody["sampled_families"], 2)
                self.assertEqual(
                    {ref["arm"] for ref in custody["references"].values()},
                    set(range(arm_count)),
                )
                self.assertEqual(len(packet["items"]), arm_count * 8)
                self.assertTrue(
                    all(
                        row["judgment"] is None
                        for row in json.loads(blank_file.read_bytes())
                    )
                )
                self.assertEqual(
                    receipt["blank_sha256"], sha256(blank_file.read_bytes()).hexdigest()
                )
                ratings = [
                    {
                        "item": item["item"],
                        "judgment": "unestablished"
                        if item["predicate"] == "confirmed_compromise"
                        else "supported",
                        "rationale": "synthetic test only",
                    }
                    for item in packet["items"]
                ]
                first, second = (
                    root / "custody" / name for name in ("a.json", "b.json")
                )
                first.write_text(json.dumps(ratings), encoding="utf-8")
                ratings[0]["judgment"] = "contradicted"
                second.write_text(json.dumps(ratings), encoding="utf-8")
                args = (
                    packet_file,
                    key_file,
                    first,
                    second,
                    receipt["packet_sha256"],
                    receipt["custodian_sha256"],
                    "synthetic_fixture",
                )
                result = comparison(
                    *args,
                    partition=PARTITION,
                    binding_fields=BINDINGS,
                    include_family_intervals=True,
                )
                self.assertEqual(
                    result["reviewer_agreement"]["agreement_count"], arm_count * 8 - 1
                )
                self.assertEqual(result["all_citations_resolve_count"], arm_count * 8)
                self.assertEqual(
                    result["study_manifest_sha256"], manifest["manifest_sha256"]
                )
                self.assertFalse(result["human_independence_verified"])
                interval = result["family_cluster_agreement"]
                self.assertEqual(interval["sampled_families"], 2)
                self.assertEqual(interval["families_with_claims"], 2)
                self.assertEqual(
                    set(interval["comparisons"]),
                    {"reviewers", "machine_first", "machine_second"},
                )
                self.assertEqual(
                    interval["comparisons"]["reviewers"]["agreement_rate"][
                        "defined_draws"
                    ],
                    2000,
                )
                for row in custody["references"].values():
                    self.assertNotIn(row["family"], json.dumps(interval))
                self.assertNotIn("synthetic test only", json.dumps(result))
                with self.assertRaisesRegex(ValueError, "expected partition"):
                    comparison(*args)

    def test_rebuilds_the_blinded_packet_for_both_provider_profiles(self):
        for profile, arm_count in (("openai", 2), ("anthropic", 4)):
            with self.subTest(profile=profile), TemporaryDirectory() as tmp:
                manifest, cohort, plan, captures, calibration = review_fixture(profile)
                root = Path(tmp) / "review"
                issue_review(manifest, cohort, plan, captures, calibration, root)
                packet = (root / "reviewer/packet.json").read_bytes()
                blank = (root / "reviewer/blank.json").read_bytes()
                custodian = (root / "custody/custodian.json").read_bytes()
                issued = (root / "custody/issue-receipt.json").read_bytes()
                recorded = sha256(issued).hexdigest()
                inputs = (manifest, cohort, plan, list(reversed(captures)), calibration)
                materials = dict(
                    issued=issued,
                    issue_sha256=recorded,
                    packet=packet,
                    custodian=custodian,
                )
                with patch("secrets.token_bytes", side_effect=AssertionError("new key")):
                    result = verify_issued_source(*inputs, **materials, blank=blank)
                self.assertEqual(result["blank_sha256"], sha256(blank).hexdigest())
                self.assertTrue(result["blank_file_checked"])
                replay = verify_issued_source(*inputs, **materials)
                self.assertEqual(replay, {**result, "blank_file_checked": False})
                with self.assertRaisesRegex(ValueError, "Blank rating template bytes"):
                    verify_issued_source(*inputs, **materials, blank=b"[]\n")
                self.assertEqual(result["issue_receipt_sha256"], recorded)
                self.assertEqual(result["response_counts"]["planned"], arm_count * 6)
                self.assertEqual(result["claim_count"], arm_count * 8)
                self.assertEqual(result["sampled_families"], 2)
                self.assertFalse(result["reference_files_read"])
                self.assertNotIn(json.loads(custodian)["blinding_key"], json.dumps(result))

    def test_rejects_repinned_packet_and_custody_changes(self):
        sources = review_fixture("openai")
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "review"
            issue_review(*sources, root)
            packet = json.loads((root / "reviewer/packet.json").read_bytes())
            custody = json.loads((root / "custody/custodian.json").read_bytes())
            issue = json.loads((root / "custody/issue-receipt.json").read_bytes())

        def verify_repinned():
            packet_bytes = canonical(packet)
            issue["packet_sha256"] = custody["packet_file_sha256"] = sha256(
                packet_bytes
            ).hexdigest()
            custody_bytes = canonical(custody)
            issue["custodian_sha256"] = sha256(custody_bytes).hexdigest()
            issue_bytes = canonical(issue)
            return verify_issued_source(
                *sources,
                issued=issue_bytes,
                issue_sha256=sha256(issue_bytes).hexdigest(),
                packet=packet_bytes,
                custodian=custody_bytes,
            )

        verify_repinned()
        original_blank_sha256 = issue["blank_sha256"]
        issue["blank_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Blank rating template commitment"):
            verify_repinned()
        issue["blank_sha256"] = original_blank_sha256

        original_citation = packet["items"][0]["citations"][0]
        packet["items"][0]["citations"][0] = "E-" + "a" * 24
        with self.assertRaisesRegex(ValueError, "Issued packet differs"):
            verify_repinned()
        packet["items"][0]["citations"][0] = original_citation

        reference = next(iter(custody["references"].values()))
        reference["family"] = "fictional-replacement-family"
        with self.assertRaisesRegex(ValueError, "Issued custody differs"):
            verify_repinned()

        custody.pop("blinding_key")
        with self.assertRaisesRegex(ValueError, "lacks the issued study blinding key"):
            verify_repinned()

        packet_bytes = canonical(packet)
        issue["packet_sha256"] = sha256(packet_bytes).hexdigest()
        custodian_bytes = b"[]\n"
        issue["custodian_sha256"] = sha256(custodian_bytes).hexdigest()
        issue_bytes = canonical(issue)
        with self.assertRaisesRegex(ValueError, "JSON object"):
            verify_issued_source(
                *sources,
                issued=issue_bytes,
                issue_sha256=sha256(issue_bytes).hexdigest(),
                packet=packet_bytes,
                custodian=custodian_bytes,
            )

    def test_altered_selection_and_missing_arm_fail_before_writing_packet(self):
        manifest, cohort, raw, captures, calibration = review_fixture("openai")
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "not-created"
            with self.assertRaisesRegex(ValueError, "Review plan bytes"):
                issue_review(manifest, cohort, raw + b" ", captures, calibration, root)
            self.assertFalse(root.exists())
            with self.assertRaisesRegex(ValueError, "every registered study arm"):
                issue_review(manifest, cohort, raw, captures[:-1], calibration, root)
            self.assertFalse(root.exists())

    def test_projection_omits_nonrubric_fields_and_refuses_unrecognized_principals(
        self,
    ):
        raw, _ = fixture_artifacts("openai", 1)
        observation = json.loads(raw)["cases"][0]["observation"]
        windows = next(
            event for event in observation["evidence"] if event["source"] == "windows"
        )
        windows["free_text_note"] = "PRIVACY-SENTINEL-FREE-TEXT"
        windows["win"]["system"]["extra"] = "PRIVACY-SENTINEL-NESTED"
        projected = json.dumps(visible_evidence(observation))
        self.assertNotIn("PRIVACY-SENTINEL", projected)
        self.assertNotIn("unverified_handoff", projected)
        windows["win"]["eventdata"]["targetUserName"] = "UNRECOGNIZED-PRIVATE-TEXT"
        with self.assertRaisesRegex(ValueError, "synthetic principals"):
            visible_evidence(observation)

    def test_clustered_agreement_keeps_empty_and_correlated_families(self):
        references = {
            "a1": {"family": "a"},
            "a2": {"family": "a"},
            "b1": {"family": "b"},
            "b2": {"family": "b"},
        }
        paired = {
            "a1": ("y", "y"),
            "a2": ("n", "n"),
            "b1": ("y", "n"),
            "b2": ("n", "y"),
        }
        comparisons = {"rehearsal": (("y", "n"), paired)}
        result = family_cluster_agreement(references, comparisons, 3)
        self.assertEqual(
            result,
            family_cluster_agreement(
                dict(reversed(list(references.items()))), comparisons, 3
            ),
        )
        self.assertEqual(result["families_with_claims"], 2)
        values = result["comparisons"]["rehearsal"]
        self.assertEqual(values["agreement_rate"]["interval"], [0.0, 1.0])
        self.assertEqual(values["cohen_kappa"]["interval"], [-1.0, 1.0])
        self.assertEqual(
            values["agreement_rate"]["defined_draws"],
            values["cohen_kappa"]["defined_draws"],
        )
        self.assertGreater(values["agreement_rate"]["defined_draws"], 0)
        self.assertLess(values["agreement_rate"]["defined_draws"], result["draws_run"])

    def test_clustered_agreement_keeps_undefined_kappa_and_one_family_null(self):
        references = {"a": {"family": "a"}, "b": {"family": "b"}}
        comparisons = {"rehearsal": (("y", "n"), {"a": ("y", "y"), "b": ("y", "y")})}
        varied_clusters = family_cluster_agreement(references, comparisons, 2)
        values = varied_clusters["comparisons"]["rehearsal"]
        self.assertEqual(values["agreement_rate"]["interval"], [1.0, 1.0])
        self.assertEqual(values["cohen_kappa"], {"interval": None, "defined_draws": 0})
        references["b"]["family"] = "a"
        single = family_cluster_agreement(references, comparisons, 2)
        self.assertEqual(single["draws_run"], 0)
        self.assertEqual(
            single["comparisons"]["rehearsal"]["agreement_rate"],
            {"interval": None, "defined_draws": 0},
        )
