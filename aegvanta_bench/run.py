"""Pilot and frozen final-evaluation entry points."""

import json
import platform
from importlib.resources import files
from itertools import product
from pathlib import Path

from . import __version__
from .dataset import CONFIG, VARIANTS, allocation, digest, pilot_cases, render
from .evidence import adjudicate
from .metrics import (
    fit_threshold,
    operating_point,
    paired_outcomes,
    stable_calibration_metrics,
    summarize,
)
from .providers import PROMPTS, Baseline, Mock
from .trials import cluster_intervals

OFFLINE = {"baseline": Baseline, "mock": Mock}
PARTITIONS = ("development", "calibration")


def protocol_hash():
    resource = files("aegvanta_bench")
    inputs = {
        f.name: f.read_text(encoding="utf-8")
        for f in resource.iterdir()
        if f.name.endswith((".json", ".py"))
    }
    return digest(inputs)


def read_seed(path):
    seed = Path(path).read_bytes()
    if len(seed) < 32:
        raise ValueError(
            "A final evaluation requires a private seed of at least 32 bytes"
        )
    return seed.hex()


def freeze_record(profile, provider, condition, seed, repeats=1):
    if (
        type(repeats) is not int
        or repeats < 1
        or profile not in CONFIG["experiments"]
        or provider not in OFFLINE
        or condition not in PROMPTS
    ):
        raise ValueError("Unknown final evaluation setting")
    return {
        "version": 1,
        "profile": profile,
        "provider": provider,
        "condition": condition,
        "purpose": "final_evaluation",
        "repeats": repeats,
        "seed_commitment": digest(seed),
        "protocol_sha256": protocol_hash(),
        "family_count": CONFIG["experiments"][profile]["held_out"],
    }


def select_cases(
    profile, partition, provider, condition, lock=None, seed_file=None, repeats=1
):
    if partition in PARTITIONS:
        if profile != "pilot" or lock is not None or seed_file is not None:
            raise ValueError("Development and calibration use only the pilot profile")
        return pilot_cases(partition)
    if (
        partition != "held_out"
        or profile not in CONFIG["experiments"]
        or not lock
        or not seed_file
    ):
        raise ValueError(
            "Held-out evaluation requires its study profile, frozen protocol and private seed"
        )
    seed = read_seed(seed_file)
    expected = freeze_record(profile, provider, condition, seed, repeats)

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate field in freeze lock")
        return fields

    def invalid_constant(_):
        raise ValueError("Nonfinite constant in freeze lock")

    try:
        recorded = json.loads(
            Path(lock).read_text(encoding="utf-8"),
            object_pairs_hook=unique_fields,
            parse_constant=invalid_constant,
        )
    except RecursionError as error:
        raise ValueError("Freeze lock JSON is nested too deeply") from error
    if recorded != expected:
        raise ValueError(
            "Protocol, condition, provider, profile or seed differs from the freeze"
        )
    return [render(f, v, seed) for f, v in product(allocation()[profile], VARIANTS)]


def evaluate(cases, provider, condition):
    rows = []
    for case in cases:
        raw = provider.predict(case.observation, condition)
        row = adjudicate(case, raw)
        row["raw_output"] = raw
        rows.append(row)
    return rows


def report(
    profile, partition, provider, condition, lock=None, seed_file=None, repeats=1
):
    if type(repeats) is not int or repeats < 1:
        raise ValueError("Need a positive integer repeat count")
    # Fit exclusively on the fixed pilot calibration fold before rendering evaluation observations.
    calibration = evaluate(pilot_cases("calibration"), OFFLINE[provider](), condition)
    threshold = fit_threshold(calibration)
    cases = select_cases(
        profile, partition, provider, condition, lock, seed_file, repeats
    )
    trials = [evaluate(cases, OFFLINE[provider](), condition) for _ in range(repeats)]
    rows = trials[0]
    score = stable_calibration_metrics if profile == "pilot" else summarize
    return {
        "benchmark_version": __version__,
        "first_trial": 1,
        "trial_count": repeats,
        "additional_trials": [
            {"trial": i, "metrics": score(t), "rows": t}
            for i, t in enumerate(trials[1:], 2)
        ],
        "cluster_intervals": cluster_intervals(trials),
        "protocol_sha256": protocol_hash(),
        "python": platform.python_version(),
        "profile": profile,
        "partition": partition,
        "provider": provider,
        "condition": condition,
        "provenance": "mock_fixture" if provider == "mock" else "deterministic_rule",
        "real_model_evaluated": False,
        "usage": {
            "api_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "api_cost_usd": "0",
            "funding_program": None,
        },
        "dataset_sha256": digest(
            [(c.case_id, c.observation, c.label, c.required_ids) for c in cases]
        ),
        "selective_policy": {
            "fit_partition": "pilot/calibration",
            "calibration_families": len({r["family"] for r in calibration}),
            "max_empirical_risk": 0.1,
            "evaluation": operating_point(rows, threshold),
        },
        "metrics": score(rows),
        "paired_outcomes": paired_outcomes(rows),
        "per_variant": {
            v: score([r for r in rows if r["variant"] == v]) for v in VARIANTS
        },
        "rows": rows,
    }
