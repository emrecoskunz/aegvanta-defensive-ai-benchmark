import unittest
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from aegvanta_bench.dataset import digest, pilot_cases
from experiments.acquisition_order import audit, make_schedule
from experiments.offline_transcripts import fixture_transcript, make_plan


class AcquisitionOrderTests(unittest.TestCase):
    def setUp(self):
        self.standard = make_plan(
            "synthetic_fixture", "one", "anthropic", "fixture-only", "standard", 2
        )
        self.grounded = make_plan(
            "synthetic_fixture", "two", "anthropic", "fixture-only", "grounded", 2
        )
        self.schedule = make_schedule(self.standard, self.grounded, 604)

    def test_trial_order_is_reproducible_and_family_counterbalanced(self):
        slots = self.schedule["slots"]
        families = {case.case_id: case.family for case in pilot_cases("development")}
        first_counts = defaultdict(Counter)
        family_counts = defaultdict(Counter)
        seen = set()
        for a, b in zip(slots[::2], slots[1::2], strict=True):
            self.assertEqual((a["trial"], a["case_id"]), (b["trial"], b["case_id"]))
            self.assertNotEqual(a["condition"], b["condition"])
            self.assertEqual(a["sequence"] + 1, b["sequence"])
            seen.add((a["trial"], a["case_id"]))
            first_counts[a["trial"]][a["condition"]] += 1
            family_counts[families[a["case_id"]]][a["condition"]] += 1
        self.assertEqual((len(slots), len(seen), len(family_counts)), (288, 144, 24))
        self.assertTrue(
            all(
                counts == {"standard": 36, "grounded": 36}
                for counts in first_counts.values()
            )
        )
        self.assertTrue(
            all(
                counts == {"standard": 3, "grounded": 3}
                for counts in family_counts.values()
            )
        )
        self.assertEqual(
            self.schedule, make_schedule(self.standard, self.grounded, 604)
        )
        self.assertNotEqual(
            slots, make_schedule(self.standard, self.grounded, 605)["slots"]
        )

    def journal_fixture(self):
        a, b = fixture_transcript(self.standard), fixture_transcript(self.grounded)
        a["records"][0].update(status="failed", output=None)
        attempts = {
            (condition, row["trial"], row["case_id"]): row
            for condition, transcript in (("standard", a), ("grounded", b))
            for row in transcript["records"]
        }
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = []
        for slot in self.schedule["slots"]:
            attempt = attempts[slot["condition"], slot["trial"], slot["case_id"]]
            start = timestamp + timedelta(seconds=slot["sequence"] * 2)
            end = start + timedelta(seconds=1)
            rows.append(
                dict(
                    slot,
                    started_at=start.isoformat().replace("+00:00", "Z"),
                    finished_at=end.isoformat().replace("+00:00", "Z"),
                    status=attempt["status"],
                    provider_request_id=attempt["provider_request_id"],
                )
            )
        journal = {
            "version": 1,
            "schedule_sha256": digest(self.schedule),
            "records": rows,
        }
        return a, b, journal

    def test_audit_retains_failed_slots_and_binds_the_two_transcripts(self):
        a, b, journal = self.journal_fixture()
        result = audit(
            self.schedule,
            digest(self.schedule),
            journal,
            self.standard,
            self.grounded,
            a,
            b,
        )
        self.assertEqual(result["verified_slots"], 288)
        self.assertEqual(
            result["first_condition_counts_per_trial"]["2"],
            {"standard": 36, "grounded": 36},
        )
        self.assertEqual(result["failed_attempts"], {"standard": 1, "grounded": 0})
        self.assertEqual(
            result["transcript_sha256"], {"standard": digest(a), "grounded": digest(b)}
        )
        self.assertFalse(result["provider_origin_verified"])
        self.assertFalse(result["journal_timestamps_authenticated"])

    def test_audit_rejects_order_status_and_timestamp_changes(self):
        for kind, error in (
            ("out_of_order", "order or request"),
            ("lost_failure", "each scheduled attempt"),
            ("status_changed", "outcome differs"),
            ("overlap", "timestamps overlap"),
        ):
            with self.subTest(kind=kind):
                a, b, journal = self.journal_fixture()
                rows = journal["records"]
                if kind == "out_of_order":
                    rows[0], rows[1] = rows[1], rows[0]
                elif kind == "lost_failure":
                    rows.remove(next(row for row in rows if row["status"] == "failed"))
                elif kind == "status_changed":
                    next(row for row in rows if row["status"] == "failed")["status"] = (
                        "response"
                    )
                else:
                    rows[1]["started_at"] = rows[0]["started_at"]
                with self.assertRaisesRegex(ValueError, error):
                    audit(
                        self.schedule,
                        digest(self.schedule),
                        journal,
                        self.standard,
                        self.grounded,
                        a,
                        b,
                    )

    def test_audit_rejects_substituted_or_resealed_schedule(self):
        a, b, journal = self.journal_fixture()
        changed = dict(self.schedule, order_seed=605)
        with self.assertRaisesRegex(ValueError, "recorded digest"):
            audit(
                changed,
                digest(self.schedule),
                journal,
                self.standard,
                self.grounded,
                a,
                b,
            )
        with self.assertRaisesRegex(ValueError, "does not match the plans"):
            audit(changed, digest(changed), journal, self.standard, self.grounded, a, b)
        for bad_schedule in ([], {}):
            with self.subTest(bad_schedule=bad_schedule), self.assertRaisesRegex(
                ValueError, "JSON object with order_seed"
            ):
                audit(
                    bad_schedule,
                    digest(bad_schedule),
                    journal,
                    self.standard,
                    self.grounded,
                    a,
                    b,
                )

