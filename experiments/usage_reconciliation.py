"""Reconcile saved development request IDs against the shared read-only ledger."""

import argparse
import sqlite3
from collections import Counter
from decimal import Decimal
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from aegvanta_bench.ledger import FUNDING, decode_receipt
from aegvanta_bench.usage_amounts import exact_costs
from experiments.ledger_integrity import match_recorded_amount
from experiments.offline_transcripts import (
    read_json,
    validate_transcript,
    verify_plan,
)

QUERY_BATCH = 500


def fetch_receipts(database, provider, request_ids):
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=15)
    receipts = {}
    try:
        db.execute("BEGIN")
        if not request_ids:
            db.execute(
                "SELECT request_id, experiment, program, usd_estimate, receipt"
                " FROM usage LIMIT 0"
            )
        for offset in range(0, len(request_ids), QUERY_BATCH):
            batch = request_ids[offset : offset + QUERY_BATCH]
            placeholders = ",".join("?" for _ in batch)
            rows = db.execute(
                f"""
                SELECT request_id, experiment, program, usd_estimate, receipt
                FROM usage WHERE provider=? AND request_id IN ({placeholders})
                """,
                (provider, *batch),
            )
            for request_id, experiment, program, estimate, receipt in rows:
                if request_id in receipts:
                    raise ValueError(
                        "Multiple ledger rows for the same provider request"
                    )
                receipts[request_id] = (experiment, program, estimate, receipt)
        return receipts
    finally:
        db.close()


def inspect_receipt(row, provider, request_id, model, expected_program):
    experiment, program, estimate, payload = row
    if program != expected_program:
        return "program_mismatch", None
    if experiment != provider:
        return "experiment_mismatch", None
    try:
        receipt = decode_receipt(payload)
    except (ArithmeticError, RecursionError, TypeError, ValueError):
        return "invalid_receipt", None
    expected = {
        "provider": provider,
        "request_id": request_id,
        "experiment": experiment,
        "program": program,
    }
    if not isinstance(receipt, dict) or any(
        receipt.get(key) != value for key, value in expected.items()
    ):
        return "receipt_metadata_mismatch", None
    if receipt.get("model") != model:
        return "model_mismatch", None
    return match_recorded_amount(estimate, receipt)


def match_receipt(receipts, provider, request_id, model, program):
    if request_id is None:
        return "no_request_id", None
    if request_id not in receipts:
        return "missing_receipt", None
    return inspect_receipt(receipts[request_id], provider, request_id, model, program)


def reconcile(plan, transcript, database, program):
    verify_plan(plan)
    if plan["source_kind"] != "provider_export":
        raise ValueError(
            "Only declared provider exports can be reconciled to the ledger"
        )
    provider, model = plan["provider"], plan["model"]
    if FUNDING.get(program) != provider:
        raise ValueError("Expected funding program must match the capture provider")
    _, ids, failures = validate_transcript(plan, transcript)
    records = sorted(
        transcript["records"], key=lambda row: (row["trial"], row["case_id"])
    )
    expected_ids = [
        row["provider_request_id"]
        for row in records
        if row["provider_request_id"] is not None
    ]
    receipts = fetch_receipts(database, provider, expected_ids)
    outcomes = Counter()
    issues = []
    terms = []
    for row in records:
        request_id = row["provider_request_id"]
        status, amount = match_receipt(receipts, provider, request_id, model, program)
        outcomes[status] += 1
        if amount is not None:
            terms.append((Decimal(1), amount))
        else:
            issues.append(
                {
                    "trial": row["trial"],
                    "case_id": row["case_id"],
                    "attempt_status": row["status"],
                    "issue": status,
                }
            )
    _, subtotal = exact_costs({"capture": terms}, denominator=1)
    return {
        "version": 1,
        "source_kind": plan["source_kind"],
        "partition": plan["partition"],
        "capture_id": plan["capture_id"],
        "provider": provider,
        "model": model,
        "condition": plan["condition"],
        "expected_program": program,
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "planned_attempts": len(records),
        "declared_provider_request_ids": ids,
        "failed_attempts": failures,
        "outcomes": dict(outcomes),
        "issues": issues,
        "all_planned_attempts_matched": not issues,
        "matched_gross_usd_estimate": str(subtotal) if outcomes["matched"] else None,
        "capture_gross_usd_estimate": None if issues else str(subtotal),
        "provider_origin_verified": False,
        "billing_verified": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--plan", "--transcript", "--database", "--out"):
        parser.add_argument(flag, required=True)
    parser.add_argument("--program", choices=FUNDING, required=True)
    args = parser.parse_args()
    try:
        report = reconcile(
            read_json(args.plan),
            read_json(args.transcript),
            args.database,
            args.program,
        )
        write_json(args.out, report)
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        ArithmeticError,
        RecursionError,
        sqlite3.Error,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
