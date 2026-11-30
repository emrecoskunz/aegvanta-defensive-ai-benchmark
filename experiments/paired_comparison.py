"""Compare saved standard and grounded development runs by matched family."""

import argparse
import random
from collections import Counter, defaultdict

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from aegvanta_bench.metrics import rate
from aegvanta_bench.trials import DEFAULT_DRAWS, DEFAULT_SEED, percentile_interval
from experiments.offline_transcripts import adjudicated_trials, read_json

CONDITIONS = ("standard", "grounded")
MATCHED_PLAN_FIELDS = (
    "partition",
    "provider",
    "model",
    "source_kind",
    "repeats",
    "protocol_sha256",
    "development_sha256",
)


def correct(row):
    return row["valid"] and row["truth"] == row["prediction"]


def count_endpoints(rows):
    complete = [row for row in rows if row["variant"] == "complete"]
    return {
        "unsupported_assertion_rate": (
            sum(row["unsupported"] for row in rows),
            sum(row["claims"] for row in rows),
        ),
        "complete_case_accuracy": (sum(map(correct, complete)), len(complete)),
        "invalid_output_rate": (sum(not row["valid"] for row in rows), len(rows)),
        "invalid_or_unsupported_output_rate": (
            sum(not row["valid"] or row["unsupported"] > 0 for row in rows),
            len(rows),
        ),
    }


def matched_families(standard, grounded):
    groups = defaultdict(list)
    outcomes = Counter()
    for standard_trial, grounded_trial in zip(standard, grounded, strict=True):
        for left, right in zip(standard_trial, grounded_trial, strict=True):
            if left["case"] != right["case"]:
                raise ValueError("Adjudicated trial slots do not align")
            groups[left["family"]].append((left, right))
            if left["variant"] == "complete":
                outcomes[correct(left), correct(right)] += 1
    blocks = []
    for family in sorted(groups):
        standard_rows, grounded_rows = zip(*groups[family])
        blocks.append(
            {
                "standard": count_endpoints(standard_rows),
                "grounded": count_endpoints(grounded_rows),
            }
        )
    return blocks, {
        "both_correct": outcomes[True, True],
        "standard_only_correct": outcomes[True, False],
        "grounded_only_correct": outcomes[False, True],
        "neither_correct": outcomes[False, False],
    }


def summarize_blocks(blocks):
    totals = {}
    for condition in CONDITIONS:
        totals[condition] = {}
        for name in blocks[0][condition]:
            numerator = sum(block[condition][name][0] for block in blocks)
            denominator = sum(block[condition][name][1] for block in blocks)
            totals[condition][name] = {
                "numerator": numerator,
                "denominator": denominator,
                "rate": rate(numerator, denominator),
            }
    return totals


def deltas(totals):
    standard, grounded = (totals[condition] for condition in CONDITIONS)
    result = {}
    for name, measurement in grounded.items():
        left, right = standard[name]["rate"], measurement["rate"]
        result[name] = None if left is None or right is None else right - left
    return result


def paired_intervals(blocks):
    rng = random.Random(DEFAULT_SEED)
    samples = defaultdict(list)
    for _ in range(DEFAULT_DRAWS):
        draw = rng.choices(blocks, k=len(blocks))
        for name, change in deltas(summarize_blocks(draw)).items():
            if change is not None:
                samples[name].append(change)
    return {
        name: {
            "interval_95": percentile_interval(samples[name]),
            "defined_draws": len(samples[name]),
        }
        for name in blocks[0]["standard"]
    }


def compare(standard_plan, standard_transcript, grounded_plan, grounded_transcript):
    if (standard_plan["condition"], grounded_plan["condition"]) != CONDITIONS:
        raise ValueError("Supply standard and grounded captures in that order")
    if standard_plan["capture_id"] == grounded_plan["capture_id"]:
        raise ValueError("Use separate capture IDs for the two conditions")
    for key in MATCHED_PLAN_FIELDS:
        if standard_plan[key] != grounded_plan[key]:
            raise ValueError(f"Comparison plans disagree on {key}")
    standard, standard_ids, standard_failed = adjudicated_trials(
        standard_plan, standard_transcript
    )
    grounded, grounded_ids, grounded_failed = adjudicated_trials(
        grounded_plan, grounded_transcript
    )
    if standard_ids and grounded_ids:
        reference = {
            row["provider_request_id"] for row in standard_transcript["records"]
        }
        if any(
            row["provider_request_id"] is not None
            and row["provider_request_id"] in reference
            for row in grounded_transcript["records"]
        ):
            raise ValueError("The capture arms reuse a provider request ID")
    blocks, outcomes = matched_families(standard, grounded)
    totals = summarize_blocks(blocks)
    return {
        "version": 1,
        "analysis": "exploratory_development_contrast",
        **{key: standard_plan[key] for key in MATCHED_PLAN_FIELDS},
        "family_count": len(blocks),
        "delta_direction": "grounded_minus_standard",
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
        "arms": {
            condition: {
                "capture_id": plan["capture_id"],
                "plan_sha256": digest(plan),
                "prompt_sha256": plan["prompt_sha256"],
                "transcript_sha256": digest(transcript),
                "failed_attempts": failed,
                "endpoints": totals[condition],
            }
            for condition, plan, transcript, failed in (
                ("standard", standard_plan, standard_transcript, standard_failed),
                ("grounded", grounded_plan, grounded_transcript, grounded_failed),
            )
        },
        "complete_case_pairs": outcomes,
        "deltas": deltas(totals),
        "intervals": {
            "method": "paired_family_block_percentile",
            "seed": DEFAULT_SEED,
            "draws": DEFAULT_DRAWS,
            "endpoints": paired_intervals(blocks),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    fields = (
        "standard-plan",
        "standard-transcript",
        "grounded-plan",
        "grounded-transcript",
    )
    for field in (*fields, "out"):
        parser.add_argument("--" + field, required=True)
    args = parser.parse_args()
    try:
        inputs = [read_json(getattr(args, name.replace("-", "_"))) for name in fields]
        write_json(args.out, compare(*inputs))
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
