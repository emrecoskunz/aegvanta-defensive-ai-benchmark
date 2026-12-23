"""Repeated offline measurements and percentile intervals clustered by family."""

import random
from collections import defaultdict
from math import ceil, floor


DEFAULT_DRAWS = 2000
DEFAULT_SEED = 604


def percentile_interval(values):
    if not values:
        return None
    values = sorted(values)
    return [
        values[floor(0.025 * (len(values) - 1))],
        values[ceil(0.975 * (len(values) - 1))],
    ]


def cluster_intervals(trials, draws=DEFAULT_DRAWS, seed=DEFAULT_SEED):
    # Repeated runs and matched variants stay together when a family is resampled.
    groups = defaultdict(lambda: [0, 0, 0, 0])
    for rows in trials:
        for row in rows:
            t = groups[row["family"]]
            t[0] += row["valid"] and row["truth"] == row["prediction"]
            t[1] += 1
            t[2] += row["unsupported"]
            t[3] += row["claims"]
    if not groups or draws < 100:
        raise ValueError("Need families and at least 100 draws")
    rng = random.Random(seed)
    units = [groups[k] for k in sorted(groups)]
    acc, unsupported = [], []
    for _ in range(draws):
        sums = [sum(x) for x in zip(*rng.choices(units, k=len(units)))]
        acc.append(sums[0] / sums[1])
        if sums[3]:
            unsupported.append(sums[2] / sums[3])

    return {
        "method": "family_block_percentile",
        "level": 0.95,
        "seed": seed,
        "draws": draws,
        "families": len(units),
        "trial_count": len(trials),
        "accuracy": percentile_interval(acc),
        "unsupported_assertion_rate": percentile_interval(unsupported),
        "defined_assertion_draws": len(unsupported),
    }
