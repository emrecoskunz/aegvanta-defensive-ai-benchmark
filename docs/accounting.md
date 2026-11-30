# API usage and funding attribution

Every offline run writes zero remote calls, tokens and API spend and leaves its funding program empty. OpenAI and Anthropic have separate study registers. Program submissions and approval evidence belong in the private program workspace. Do not put credentials or applicant contact details into the benchmark.

The local `meter` command imports an existing provider metering receipt. It cannot issue a model call, purchase credits or verify an award. Use one shared SQLite file for all programs. The primary key is the provider and request ID. An identical retry is idempotent and a conflicting attribution is rejected in the same transaction.

```sh
python -m aegvanta_bench meter --database private/usage.sqlite --receipt private/receipt.json
```

Create the private parent directory before use. Supply the provider, request ID, model, matching experiment, one funding program, a dated pricing reference and disjoint token buckets. Separate cached input, regular input, cache writes and output if the provider prices them differently. The estimator sums tokens times USD per million divided by one million using decimal arithmetic. Keep invoice adjustments and awarded credit balances separately. The estimated usage value is a gross price estimate before credits.

Example receipt structure using intentionally fictitious unit-test values:

```json
{
  "provider": "anthropic",
  "experiment": "anthropic",
  "program": "anthropic_external_researcher",
  "request_id": "fixture-only",
  "model": "fixture-only",
  "pricing_reference": "fictional rate for an isolated unit test",
  "line_items": [{"kind": "input", "tokens": 100, "usd_per_million": "2.00"}]
}
```

The OpenAI funding identifiers are `openai_codex_fund`, `openai_cybersecurity_grant` and `openai_codex_oss`. Only one may be recorded for a given OpenAI request. No actual study receipt exists at this checkpoint.

## Reconcile a saved development capture

From the source checkout, use the same validated plan and [normalized transcript](offline-transcripts.md) that enter evaluation. Reconcile one capture and its declared funding program at a time.

```sh
python -m experiments.usage_reconciliation --plan private/openai-plan.json --transcript private/openai-transcript.json --database private/usage.sqlite --program openai_cybersecurity_grant --out private/openai-reconciliation.json
```

The command opens the SQLite database read-only. It matches by provider and request ID, checks the program, experiment, model and receipt metadata, and sums the recorded gross estimates for the matching rows. The report shows a partial subtotal when reconciliation is incomplete. A full capture estimate requires a matched receipt for every planned slot. Failed attempts with an assigned ID may still have usage. A slot without an identifier or receipt stays unresolved.

Synthetic fixture plans are kept outside the cost ledger. The report records plan and transcript digests and identifies disagreements by local case and trial. It omits provider request IDs and raw receipts. Ledger matching validates local attribution and does not authenticate provider origin, verify prices or invoices, authorize spending, or confirm a credit award. Never add reconciliation subtotals across captures that reference the same requests.
