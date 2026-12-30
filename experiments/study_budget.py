"""Derive separate prospective study call counts and optional cost estimates."""

import argparse
import json
from datetime import date
from decimal import Decimal
from importlib.resources import files

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import CONFIG, digest
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.usage_amounts import exact_costs, nonnegative_decimal
from experiments.offline_transcripts import MAX_REPEATS, object_with_fields, read_json

MODEL_COST_FIELDS = {
    "input_token_cap",
    "output_token_cap",
    "retry_reserve",
    "input_usd_per_million",
    "output_usd_per_million",
    "rates_url",
    "rates_as_of",
}


def nonnegative_integer(value):
    if type(value) is not int or value < 0:
        raise ValueError("Token limits and retry reserves must be nonnegative integers")
    return value


def estimate_cost(
    models, core_calls_per_model, assumptions, *, calibration_calls_per_model=0
):
    object_with_fields(assumptions, {"budget_usd", "models"}, "cost assumptions")
    budget = nonnegative_decimal(assumptions["budget_usd"])
    object_with_fields(assumptions["models"], set(models), "model cost assumptions")
    calculations = {}
    terms_by_model = {}
    for model in models:
        settings = assumptions["models"][model]
        object_with_fields(settings, MODEL_COST_FIELDS, "model cost fields")
        input_cap = nonnegative_integer(settings["input_token_cap"])
        output_cap = nonnegative_integer(settings["output_token_cap"])
        retries = nonnegative_integer(settings["retry_reserve"])
        input_rate = nonnegative_decimal(settings["input_usd_per_million"])
        output_rate = nonnegative_decimal(settings["output_usd_per_million"])
        if (
            not isinstance(settings["rates_url"], str)
            or not settings["rates_url"].strip()
        ):
            raise ValueError("A pricing source is required for each model")
        if (
            not isinstance(settings["rates_as_of"], str)
            or date.fromisoformat(settings["rates_as_of"]).isoformat()
            != settings["rates_as_of"]
        ):
            raise ValueError("Pricing date must use YYYY-MM-DD")
        attempts = core_calls_per_model + calibration_calls_per_model + retries
        input_tokens = attempts * input_cap
        output_tokens = attempts * output_cap
        terms_by_model[model] = [
            (Decimal(tokens), rate)
            for tokens, rate in (
                (input_tokens, input_rate),
                (output_tokens, output_rate),
            )
            if tokens and rate
        ]
        calculations[model] = {
            "main_calls": core_calls_per_model,
            "calibration_calls": calibration_calls_per_model,
            "attempts_with_reserve": attempts,
            "budgeted_input_tokens": input_tokens,
            "budgeted_output_tokens": output_tokens,
            "assumptions": settings,
        }
    amounts, total = exact_costs(terms_by_model)
    for model, amount in amounts.items():
        calculations[model]["estimated_gross_usd"] = str(amount)
    return {
        "pricing_mode": "supplied_uncached_text_token_rates",
        "budget_usd": str(budget),
        "estimated_gross_usd": str(total),
        "within_supplied_budget": total <= budget,
        "by_model": calculations,
    }


def plan_study(profile, assumptions=None, *, calibration_repeats=0):
    if (
        type(calibration_repeats) is not int
        or not 0 <= calibration_repeats <= MAX_REPEATS
    ):
        raise ValueError(
            f"Calibration repeats must be an integer from 0 to {MAX_REPEATS}"
        )
    prereg = json.loads(
        files("aegvanta_bench").joinpath("prereg-v1.json").read_text(encoding="utf-8")
    )
    if (
        not isinstance(profile, str)
        or profile not in prereg
        or profile not in CONFIG["experiments"]
    ):
        raise ValueError("Unknown study profile")
    study = prereg[profile]
    config = CONFIG["experiments"][profile]
    families, repeats = study["held_out_families"], study["repeats_proposed"]
    if families != config["held_out"] or profile != config["provider"]:
        raise ValueError("Public preregistration and study profile disagree")
    variants = tuple(CONFIG["variants"])
    conditions = tuple(sorted(PROMPTS))
    models = (
        [study["candidate_snapshot"]]
        if profile == "openai"
        else study["candidate_models"]
    )
    if (
        not models
        or len(models) != len(set(models))
        or type(repeats) is not int
        or repeats < 1
    ):
        raise ValueError(
            "Study design requires distinct model IDs and positive repeats"
        )
    slots_per_family = len(variants) * len(conditions)
    main_calls = families * slots_per_family * repeats
    calibration_families = CONFIG["pilot"]["calibration"]
    calibration_calls_per_model = (
        calibration_families * slots_per_family * calibration_repeats
    )
    planned_calls_per_model = main_calls + calibration_calls_per_model
    public_design = digest(study, config, variants, conditions)
    return {
        "version": 1,
        "profile": profile,
        "purpose": "prospective_planning_only",
        "held_out_family_count": families,
        "variants": variants,
        "conditions": conditions,
        "models": models,
        "model_reference": study["model_source"],
        "repeats": repeats,
        "main_calls_per_model": main_calls,
        "main_calls": main_calls * len(models),
        "calibration": {
            "families": calibration_families,
            "repeats_per_condition": calibration_repeats,
            "calls_per_model": calibration_calls_per_model,
            "calls": calibration_calls_per_model * len(models),
        },
        "calls_before_retry_reserve": planned_calls_per_model * len(models),
        "public_design_sha256": public_design,
        "planning_scope_sha256": digest(
            public_design, calibration_families, calibration_repeats
        ),
        "preview_funding_verified": study["funding_verified"],
        "approved_budget_verified": False,
        "cost_estimate": None
        if assumptions is None
        else estimate_cost(
            models,
            main_calls,
            assumptions,
            calibration_calls_per_model=calibration_calls_per_model,
        ),
        "api_calls_this_command": 0,
        "study_cases_loaded": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=CONFIG["experiments"], required=True)
    parser.add_argument(
        "--assumptions", help="Optional private, dated price and token assumptions"
    )
    parser.add_argument(
        "--calibration-repeats",
        type=int,
        default=0,
        help="Planned public calibration repeats per model and prompt condition",
    )
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        assumptions = read_json(args.assumptions) if args.assumptions else None
        write_json(
            args.out,
            plan_study(
                args.profile, assumptions, calibration_repeats=args.calibration_repeats
            ),
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        ArithmeticError,
        RecursionError,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
