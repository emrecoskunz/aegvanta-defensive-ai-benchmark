"""Family-cluster intervals for exploratory semantic-review agreement."""

import random
from collections import Counter

from aegvanta_bench.dataset import CONFIG
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED, percentile_interval

MAX_SAMPLE_FAMILIES = max(
    profile["held_out"] for profile in CONFIG["experiments"].values()
)


def agreement_from_table(cells, size):
    total = sum(cells)
    if not total:
        return None, None
    observed = sum(cells[i * size + i] for i in range(size))
    expected = sum(
        sum(cells[i * size : (i + 1) * size]) * sum(cells[i::size]) for i in range(size)
    )
    possible = total**2 - expected
    return observed / total, (
        total * observed - expected
    ) / possible if possible else None


def family_tables(references, group_ids, size, categories, pairs):
    positions = {value: index for index, value in enumerate(categories)}
    tables = [[0] * len(categories) ** 2 for _ in range(size)]
    for item, (first, second) in pairs.items():
        family = group_ids[references[item]["family"]]
        cell = positions[first] * len(categories) + positions[second]
        tables[family][cell] += 1
    return tables


def family_cluster_agreement(references, comparisons, sampled_families):
    """Resample the same complete family blocks for all agreement statistics."""
    family_ids = sorted({row["family"] for row in references.values()})
    if (
        type(sampled_families) is not int
        or not 1 <= sampled_families <= MAX_SAMPLE_FAMILIES
        or len(family_ids) > sampled_families
    ):
        raise ValueError(
            "Invalid planned family count for semantic agreement intervals"
        )
    group_ids = {family: index for index, family in enumerate(family_ids)}
    stats = ("agreement_rate", "cohen_kappa")
    sampled_values = {name: {stat: [] for stat in stats} for name in comparisons}
    draws_run = DEFAULT_DRAWS if len(group_ids) >= 2 else 0
    tables = {
        name: family_tables(references, group_ids, sampled_families, categories, pairs)
        for name, (categories, pairs) in comparisons.items()
    }
    rng = random.Random(DEFAULT_SEED)
    indices = range(sampled_families)
    for _ in range(draws_run):
        weights = Counter(rng.choices(indices, k=sampled_families))
        for name, (categories, _) in comparisons.items():
            combined = [0] * len(categories) ** 2
            for family, weight in weights.items():
                for cell, count in enumerate(tables[name][family]):
                    combined[cell] += weight * count
            for stat, value in zip(
                stats, agreement_from_table(combined, len(categories))
            ):
                if value is not None:
                    sampled_values[name][stat].append(value)
    return {
        "method": "family_block_percentile",
        "level": 0.95,
        "seed": DEFAULT_SEED,
        "draws": DEFAULT_DRAWS,
        "draws_run": draws_run,
        "sampled_families": sampled_families,
        "families_with_claims": len(group_ids),
        "comparisons": {
            name: {
                stat: {
                    "interval": percentile_interval(draws),
                    "defined_draws": len(draws),
                }
                for stat, draws in values.items()
            }
            for name, values in sampled_values.items()
        },
    }
