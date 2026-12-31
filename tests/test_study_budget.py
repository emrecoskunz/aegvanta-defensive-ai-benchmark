import subprocess
import sys
import unittest
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from experiments.study_budget import estimate_cost, plan_study


def fictitious_assumptions(models):
    return {
        "budget_usd": "13",
        "models": {
            model: {
                "input_token_cap": 1000,
                "output_token_cap": 500,
                "retry_reserve": 10,
                "input_usd_per_million": "2",
                "output_usd_per_million": "4",
                "rates_url": "fictional price fixture",
                "rates_as_of": "2026-12-01",
            }
            for model in models
        },
    }


class StudyBudgetTests(unittest.TestCase):
    def test_proposed_calls_use_public_metadata_without_render_or_network(self):
        with (
            patch(
                "aegvanta_bench.dataset.render",
                side_effect=AssertionError("study case access"),
            ),
            patch("socket.socket", side_effect=AssertionError("network use")),
        ):
            a = plan_study("openai")
            b = plan_study("anthropic")
        self.assertEqual(
            (a["held_out_family_count"], a["main_calls_per_model"], a["main_calls"]),
            (180, 3240, 3240),
        )
        self.assertEqual(
            (b["held_out_family_count"], b["main_calls_per_model"], b["main_calls"]),
            (120, 2160, 4320),
        )
        self.assertEqual(len(b["models"]), 2)
        self.assertNotEqual(a["public_design_sha256"], b["public_design_sha256"])
        for result in (a, b):
            self.assertIsNone(result["cost_estimate"])
            self.assertFalse(result["approved_budget_verified"])
            self.assertEqual(result["api_calls_this_command"], 0)

    def test_decimal_budget_includes_retained_retry_reserve(self):
        models = plan_study("openai")["models"]
        assumptions = fictitious_assumptions(models)
        estimate = plan_study("openai", assumptions)["cost_estimate"]
        by_model = estimate["by_model"][models[0]]
        self.assertEqual(by_model["attempts_with_reserve"], 3250)
        self.assertEqual(by_model["budgeted_output_tokens"], 1_625_000)
        self.assertEqual(Decimal(estimate["estimated_gross_usd"]), Decimal(13))
        self.assertTrue(estimate["within_supplied_budget"])
        assumptions["budget_usd"] = "12.99"
        self.assertFalse(
            plan_study("openai", assumptions)["cost_estimate"]["within_supplied_budget"]
        )

    def test_prospective_calibration_is_a_distinct_budget_component(self):
        models = plan_study("anthropic")["models"]
        assumptions = fictitious_assumptions(models)
        assumptions["budget_usd"] = "17.5"
        with patch(
            "aegvanta_bench.dataset.render", side_effect=AssertionError("data loaded")
        ):
            without = plan_study("anthropic", assumptions)
            with_calibration = plan_study(
                "anthropic", assumptions, calibration_repeats=2
            )
            openai = plan_study("openai", calibration_repeats=1)
        self.assertEqual(without["main_calls"], with_calibration["main_calls"])
        self.assertEqual(
            without["public_design_sha256"], with_calibration["public_design_sha256"]
        )
        self.assertNotEqual(
            without["planning_scope_sha256"], with_calibration["planning_scope_sha256"]
        )
        self.assertEqual(with_calibration["calibration"]["calls"], 144)
        self.assertEqual(with_calibration["calls_before_retry_reserve"], 4464)
        self.assertEqual(openai["calls_before_retry_reserve"], 3276)
        estimate = with_calibration["cost_estimate"]
        self.assertEqual(Decimal(estimate["estimated_gross_usd"]), Decimal("17.936"))
        self.assertTrue(without["cost_estimate"]["within_supplied_budget"])
        self.assertFalse(estimate["within_supplied_budget"])
        self.assertEqual(estimate["by_model"][models[0]]["calibration_calls"], 72)
        self.assertEqual(estimate["by_model"][models[0]]["attempts_with_reserve"], 2242)
        for invalid in (-1, True, 21):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(ValueError, "Calibration repeats"),
            ):
                plan_study("anthropic", calibration_repeats=invalid)

    def test_cost_above_budget_cannot_round_down_to_the_boundary(self):
        models = ["first", "second"]
        assumptions = fictitious_assumptions(models)
        assumptions["budget_usd"] = "1"
        for model, rate in zip(models, ("1", "1e-28")):
            assumptions["models"][model].update(
                input_token_cap=1_000_000,
                input_usd_per_million=rate,
                output_token_cap=0,
                retry_reserve=0,
            )
        with localcontext() as context:
            context.prec = 4
            result = estimate_cost(models, 1, assumptions)
        self.assertEqual(
            Decimal(result["estimated_gross_usd"]),
            Decimal("1.0000000000000000000000000001"),
        )
        self.assertFalse(result["within_supplied_budget"])

        assumptions["models"]["second"]["input_usd_per_million"] = "1e-10000"
        with self.assertRaises(ArithmeticError):
            estimate_cost(models, 1, assumptions)

    def test_rejects_cross_profile_rates_and_invalid_values(self):
        openai = plan_study("openai")["models"]
        anthropic = plan_study("anthropic")["models"]
        with self.assertRaisesRegex(ValueError, "model cost assumptions"):
            plan_study("openai", fictitious_assumptions(anthropic))
        for invalid_profile in ("unknown", []):
            with self.subTest(profile=invalid_profile), self.assertRaises(ValueError):
                plan_study(invalid_profile)
        for field, value in (
            ("input_token_cap", -1),
            ("retry_reserve", True),
            ("input_usd_per_million", "NaN"),
            ("rates_as_of", "20261201"),
            ("rates_as_of", 20261201),
            ("rates_as_of", None),
        ):
            with self.subTest(field=field, value=value):
                assumptions = fictitious_assumptions(openai)
                assumptions["models"][openai[0]][field] = value
                with self.assertRaises(ValueError):
                    plan_study("openai", assumptions)

    def test_cli_reports_deeply_nested_assumptions_with_exit_code_two(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            assumptions = Path(tmp) / "assumptions.json"
            out = Path(tmp) / "budget.json"
            assumptions.write_bytes(b'{"a":' * 20000 + b"1" + b"}" * 20000)
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "experiments.study_budget",
                    "--profile",
                    "openai",
                    "--assumptions",
                    str(assumptions),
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
