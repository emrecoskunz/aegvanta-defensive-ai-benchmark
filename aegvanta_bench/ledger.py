"""Meter usage in a single local database across funding programs."""

import json
import sqlite3
from decimal import Decimal

FUNDING = {
    "openai_codex_fund": "openai",
    "openai_cybersecurity_grant": "openai",
    "openai_codex_oss": "openai",
    "anthropic_external_researcher": "anthropic",
}


def record_usage(database, receipt):
    """Import a metering receipt after an authorized call; no calls are made here."""
    provider, program = receipt["provider"], receipt["program"]
    if (
        provider not in ("openai", "anthropic")
        or FUNDING.get(program) != provider
        or receipt["experiment"] != provider
    ):
        raise ValueError("Provider, experiment and funding program must correspond")
    for field in ("request_id", "model", "pricing_reference"):
        if not isinstance(receipt[field], str) or not receipt[field].strip():
            raise ValueError("Missing receipt identifier, model or pricing reference")
    total = Decimal(0)
    lines = receipt["line_items"]
    if not isinstance(lines, list) or not lines:
        raise ValueError("Missing usage line items")
    # Keep provider-reported classes (including cache reads/writes) disjoint.
    kinds = set()
    for item in lines:
        tokens = item["tokens"]
        price = Decimal(str(item["usd_per_million"]))
        if (
            type(tokens) != int
            or tokens < 0
            or not price.is_finite()
            or price < 0
            or not isinstance(item["kind"], str)
            or not item["kind"].strip()
            or item["kind"] in kinds
        ):
            raise ValueError("Invalid or duplicate usage bucket")
        kinds.add(item["kind"])
        total += Decimal(tokens) * price / Decimal(1_000_000)
    payload = json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), allow_nan=False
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
            existing = db.execute(
                "SELECT receipt FROM usage WHERE provider=? AND request_id=?",
                (provider, receipt["request_id"]),
            ).fetchone()[0]
            if existing != payload:
                raise ValueError(
                    "Request already recorded with different attribution or usage"
                )
    finally:
        db.close()
    return total
