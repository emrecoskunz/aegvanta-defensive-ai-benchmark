"""Meter usage in a single local database across funding programs."""

import json
import sqlite3
from decimal import Decimal

from .usage_amounts import nonnegative_decimal, receipt_cost

FUNDING = {
    "openai_codex_fund": "openai",
    "openai_cybersecurity_grant": "openai",
    "openai_codex_oss": "openai",
    "anthropic_external_researcher": "anthropic",
}


def decode_receipt(payload):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate receipt field")
        return fields

    def invalid_constant(_):
        raise ValueError("Nonfinite receipt value")

    return json.loads(
        payload,
        parse_float=Decimal,
        object_pairs_hook=unique_fields,
        parse_constant=invalid_constant,
    )


def encode_decimal(value):
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Receipt contains an unsupported JSON value")
    # Retain the original ledger representation for ordinary numeric tariffs.
    approximate = float(value)
    if Decimal(str(approximate)) == value:
        return approximate
    return str(value)


def record_usage(database, receipt):
    """Import a metering receipt after an authorized call; no calls are made here."""
    if not isinstance(receipt, dict):
        raise ValueError("Usage receipt must be an object")
    provider, program = receipt["provider"], receipt["program"]
    if (
        not isinstance(provider, str)
        or provider not in ("openai", "anthropic")
        or not isinstance(program, str)
        or FUNDING.get(program) != provider
        or receipt["experiment"] != provider
    ):
        raise ValueError("Provider, experiment and funding program must correspond")
    for field in ("request_id", "model", "pricing_reference"):
        if not isinstance(receipt[field], str) or not receipt[field].strip():
            raise ValueError("Missing receipt identifier, model or pricing reference")
    total = receipt_cost(receipt["line_items"])
    payload = json.dumps(
        receipt,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=encode_decimal,
    )
    db = sqlite3.connect(database, timeout=15)
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS usage (
                provider TEXT, request_id TEXT, experiment TEXT, program TEXT,
                usd_estimate TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(provider,request_id))""")
            db.execute(
                "INSERT INTO usage VALUES (?,?,?,?,?,?) ON CONFLICT(provider,request_id) DO NOTHING",
                (
                    provider,
                    receipt["request_id"],
                    provider,
                    program,
                    str(total),
                    payload,
                ),
            )
            experiment, recorded_program, estimate, saved_payload = db.execute(
                "SELECT experiment, program, usd_estimate, receipt FROM usage"
                " WHERE provider=? AND request_id=?",
                (provider, receipt["request_id"]),
            ).fetchone()
            if (experiment, recorded_program, saved_payload) != (
                provider,
                program,
                payload,
            ):
                raise ValueError(
                    "Request already recorded with different attribution or usage"
                )
            if nonnegative_decimal(estimate) != total:
                raise ValueError(
                    "Request already recorded with a different gross estimate"
                )
    finally:
        db.close()
    return total
