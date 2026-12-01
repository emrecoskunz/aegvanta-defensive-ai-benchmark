"""Audit saved metering rows for arithmetic errors and duplicate attribution."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from aegvanta_bench.ledger import FUNDING
from experiments.study_budget import exact_costs, nonnegative_decimal


def nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def decode_receipt(payload):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate receipt field")
        return fields

    def invalid_constant(_):
        raise ValueError("Nonfinite receipt value")

    # An imported JSON number must retain the digits its author stored.
    return json.loads(
        payload,
        parse_float=Decimal,
        object_pairs_hook=unique_fields,
        parse_constant=invalid_constant,
    )


def recompute_cost(lines):
    if not isinstance(lines, list) or not lines:
        raise ValueError("Missing usage line items")
    kinds = set()
    terms = []
    for item in lines:
        kind, tokens = item["kind"], item["tokens"]
        if not nonempty_text(kind) or kind in kinds:
            raise ValueError("Invalid or duplicate usage bucket")
        if type(tokens) is not int or tokens < 0:
            raise ValueError("Invalid token count")
        rate = nonnegative_decimal(str(item["usd_per_million"]))
        terms.append((Decimal(tokens), rate))
        kinds.add(kind)
    _, total = exact_costs({"receipt": terms})
    return total


def match_recorded_amount(estimate, receipt):
    if not nonempty_text(receipt.get("pricing_reference")):
        return "invalid_receipt", None
    try:
        calculated = recompute_cost(receipt["line_items"])
    except (ArithmeticError, KeyError, RecursionError, TypeError, ValueError):
        return "invalid_receipt", None
    try:
        stored = nonnegative_decimal(estimate)
    except ValueError:
        return "invalid_estimate", None
    if stored != calculated:
        return "amount_mismatch", None
    return "matched", stored


def inspect_row(provider, request_id, experiment, program, estimate, payload):
    if not (
        nonempty_text(provider)
        and nonempty_text(request_id)
        and FUNDING.get(program) == provider
        and experiment == provider
    ):
        return "invalid_attribution"
    try:
        receipt = decode_receipt(payload)
        expected = {
            "provider": provider,
            "request_id": request_id,
            "experiment": experiment,
            "program": program,
        }
        if not isinstance(receipt, dict) or any(
            receipt.get(key) != value for key, value in expected.items()
        ):
            return "invalid_receipt"
        if not nonempty_text(receipt.get("model")):
            return "invalid_receipt"
    except (ArithmeticError, RecursionError, TypeError, ValueError):
        return "invalid_receipt"
    status, _ = match_recorded_amount(estimate, receipt)
    return status


def audit_ledgers(databases):
    if not databases:
        raise ValueError("At least one ledger is required")
    paths = []
    entries = defaultdict(list)
    outcomes = Counter()
    for database in databases:
        path = Path(database).resolve(strict=True)
        if any(path.samefile(other) for other in paths):
            raise ValueError("The same ledger was supplied more than once")
        paths.append(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            for row in db.execute(
                "SELECT provider, request_id, experiment, program, usd_estimate, receipt"
                " FROM usage"
            ):
                provider, request_id, _, program, _, _ = row
                outcomes[inspect_row(*row)] += 1
                if provider in FUNDING.values() and nonempty_text(request_id):
                    entries[provider, request_id].append(program)

    duplicate_groups = [programs for programs in entries.values() if len(programs) > 1]
    cross_program = sum(len(set(programs)) > 1 for programs in duplicate_groups)
    row_count = sum(outcomes.values())
    return {
        "version": 1,
        "databases_scanned": len(paths),
        "rows_scanned": row_count,
        "row_outcomes": dict(sorted(outcomes.items())),
        "repeated_provider_requests": len(duplicate_groups),
        "cross_program_requests": cross_program,
        "passed": outcomes["matched"] == row_count and not duplicate_groups,
        "billing_verified": False,
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", action="append", required=True)
    parser.add_argument("--out", type=Path, required=True, help="New JSON file")
    args = parser.parse_args()
    try:
        report = audit_ledgers(args.database)
        with args.out.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
