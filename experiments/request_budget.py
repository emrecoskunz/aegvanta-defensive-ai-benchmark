"""Check prepared main request output limits against a prospective budget."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import product

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from experiments.acquisition_order import slot_key
from experiments.frozen_acquisition import METHOD
from experiments.offline_transcripts import (
    MIN_OUTPUT_TOKENS,
    OUTPUT_FIELDS,
    SOURCE_KINDS,
    decode_json,
    object_with_fields,
    read_json,
    read_json_bytes,
    validate_output_token_cap,
)
from experiments.study_budget import plan_study

STATUSES = ("within_assumption", "above_assumption", "missing", "invalid")


def count_scheduled_bodies(schedule, design):
    slots = schedule["slots"]
    if not isinstance(slots, list) or any(not isinstance(slot, dict) for slot in slots):
        raise ValueError("Schedule slots must be a list of objects")
    keys = {slot_key(slot) for slot in slots}
    arms = set(
        product(design["models"], design["conditions"], range(1, design["repeats"] + 1))
    )
    case_count = design["held_out_family_count"] * len(design["variants"])
    if (
        len(keys) != len(slots)
        or {key[:3] for key in keys} != arms
        or len({key[3] for key in keys}) != case_count
        or len(keys) != case_count * len(arms)
    ):
        raise ValueError(
            "Schedule does not cover the registered main slots exactly once"
        )
    return Counter((slot["model"], slot["request_sha256"]) for slot in slots)


def audit(schedule, schedule_sha256, raw, requests_sha256, assumptions, repeats):
    if digest(schedule) != schedule_sha256:
        raise ValueError("Schedule differs from its recorded digest")
    if sha256(raw).hexdigest() != requests_sha256:
        raise ValueError("Request file differs from its recorded SHA-256")
    if not isinstance(schedule, dict) or not {
        "version",
        "method",
        "provider",
        "source_kind",
        "slots",
    } <= schedule.keys():
        raise ValueError("Invalid frozen acquisition schedule")
    profile = schedule["provider"]
    source = schedule["source_kind"]
    if (
        type(schedule["version"]) is not int
        or schedule["version"] != 1
        or schedule["method"] != METHOD
        or profile not in OUTPUT_FIELDS
        or source not in SOURCE_KINDS
    ):
        raise ValueError("Invalid frozen acquisition schedule")

    request_file = decode_json(raw)
    object_with_fields(
        request_file, {"version", "schedule_sha256", "bodies"}, "request file"
    )
    bodies = request_file["bodies"]
    if (
        type(request_file["version"]) is not int
        or request_file["version"] != 1
        or request_file["schedule_sha256"] != schedule_sha256
        or not isinstance(bodies, dict)
    ):
        raise ValueError("Request file does not belong to the supplied schedule")

    design = plan_study(profile, assumptions, calibration_repeats=repeats)
    estimate = design["cost_estimate"]
    if estimate is None:
        raise ValueError("Budget assumptions are required to check output limits")
    models = estimate["by_model"]
    sealed_caps = schedule.get("output_token_caps", {})
    if "output_token_caps" in schedule:
        object_with_fields(sealed_caps, set(models), "scheduled output token caps")
        for cap in sealed_caps.values():
            validate_output_token_cap(profile, cap)
    slots = count_scheduled_bodies(schedule, design)
    if {key for _, key in slots} != set(bodies):
        raise ValueError("Schedule and request file cover different bodies")

    results = {model: Counter() for model in models}
    limit_field = OUTPUT_FIELDS[profile]
    for (model, key), count in slots.items():
        body = bodies[key]
        if (
            model not in models
            or not isinstance(body, dict)
            or body.get("model") != model
            or digest(body) != key
        ):
            raise ValueError("Invalid model or request body digest")
        ceiling = models[model]["assumptions"]["output_token_cap"]
        value = body.get(limit_field)
        if model in sealed_caps and (
            type(value) is not int or value != sealed_caps[model]
        ):
            raise ValueError(
                "Request body limit differs from the scheduled output token cap"
            )
        if limit_field not in body:
            status = "missing"
        elif type(value) is not int or value < MIN_OUTPUT_TOKENS[profile]:
            status = "invalid"
        elif value > ceiling:
            status = "above_assumption"
        else:
            status = "within_assumption"
        results[model][status] += count

    counts = {
        model: {status: statuses[status] for status in STATUSES}
        for model, statuses in results.items()
    }
    return {
        "version": 1,
        "profile": profile,
        "source_kind": source,
        "schedule_sha256": schedule_sha256,
        "requests_sha256": requests_sha256,
        "budget_assumptions_sha256": digest(assumptions),
        "planning_scope_sha256": design["planning_scope_sha256"],
        "estimate_within_supplied_budget": estimate["within_supplied_budget"],
        "main_output_limits_verified": all(
            counts[model]["within_assumption"] == models[model]["main_calls"]
            for model in models
        ),
        "main_output_limit_counts_by_model": counts,
        "input_token_counts_verified": False,
        "execution_authorized": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in (
        "schedule",
        "schedule-sha256",
        "requests",
        "requests-sha256",
        "assumptions",
        "out",
    ):
        parser.add_argument(f"--{field}", required=True)
    parser.add_argument("--calibration-repeats", type=int, default=0)
    args = parser.parse_args()
    try:
        report = audit(
            read_json(args.schedule),
            args.schedule_sha256,
            read_json_bytes(args.requests),
            args.requests_sha256,
            read_json(args.assumptions),
            args.calibration_repeats,
        )
        write_json(args.out, report)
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
