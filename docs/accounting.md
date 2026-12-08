# API usage and funding attribution

Every offline run writes zero remote calls, tokens and API spend and leaves its funding program empty. OpenAI and Anthropic have separate study registers. Program submissions and approval evidence belong in the private program workspace. Do not put credentials or applicant contact details into the benchmark.

The local `meter` command imports an existing provider metering receipt. It cannot issue a model call, purchase credits or verify an award. Use one shared SQLite file for all programs. The primary key is the provider and request ID. A matching retry is idempotent. A conflicting attribution, receipt or stored estimate is rejected in the same transaction.

```sh
python -m aegvanta_bench meter --database private/usage.sqlite --receipt private/receipt.json
```

Create the private parent directory before use. Supply the provider, request ID, model, matching experiment, one funding program, a dated pricing reference and disjoint token buckets. Separate cached input, regular input, cache writes and output if the provider prices them differently. The estimator sums tokens times USD per million divided by one million using exact decimal arithmetic. Prefer decimal strings for prices. The command also accepts JSON numbers and stores rates that require extra digits as exact decimal strings. If exact arithmetic exceeds the supported range, the import fails before opening the database. Keep invoice adjustments and awarded credit balances separately. The estimated usage value is a gross price estimate before credits.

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

## Check ledger integrity

Run the integrity check before relying on reconciled cost estimates. The command
opens each supplied database read-only, recomputes gross estimates from saved
token buckets and tariffs using exact decimal arithmetic, and detects repeated
provider request IDs within and across the supplied files. For migration checks,
use stable, complete SQLite snapshots, because files are read in separate
transactions. The amount comparison preserves every digit in tariffs recorded
as JSON numbers or decimal strings.

```sh
python -m experiments.ledger_integrity --database private/usage.sqlite --out private/ledger-integrity.json
```

For a cross-file audit, repeat `--database` with each distinct file. The report
gives aggregate counts and omits receipts, prices and request IDs. A failed
audit exits with status 1. Use a new report path for each audit. An empty ledger
can pass with zero rows. The audit covers only the supplied files and cannot
authenticate providers, verify approved rates or reconcile invoices.

An old rounded row may fail an audit or an identical re-import. Retain the
original record and reconcile it to its saved receipt and invoice before relying
on its amount.

## Reconcile a saved development capture

From the source checkout, use the same validated plan and [normalized transcript](offline-transcripts.md) that enter evaluation. Reconcile one capture and its declared funding program at a time.

```sh
python -m experiments.usage_reconciliation --plan private/openai-plan.json --transcript private/openai-transcript.json --database private/usage.sqlite --program openai_cybersecurity_grant --out private/openai-reconciliation.json
```

The command opens the SQLite database read-only. It matches by provider and request ID, checks the program, experiment, model and receipt metadata, and recomputes the gross estimate from the matched row's saved line items. Rows with an invalid receipt, invalid estimate or an amount mismatch stay unresolved and contribute no amount. All accepted amounts are summed without intermediate rounding. The report shows a partial subtotal when reconciliation is incomplete. A full capture estimate requires a matched receipt for every planned slot. Failed attempts with an assigned ID may still have usage. A slot without an identifier or receipt stays unresolved.

Synthetic fixture plans are kept outside the cost ledger. The report records plan and transcript digests and identifies disagreements by local case and trial. It omits provider request IDs and raw receipts. Ledger matching validates local attribution and does not authenticate provider origin, verify prices or invoices, authorize spending, or confirm a credit award. Never add reconciliation subtotals across captures that reference the same requests.

## Reconcile a frozen provider study

The evaluator records the SHA-256 of the exact [frozen score file](frozen-scoring.md) before transferring its sealed capture plans and normalized transcripts to the accounting coordinator. Keep the score file, manifest, funding authorization and ledger private. The audit verifies the study manifest from the public calibration inputs and binds every normalized capture to the separately recorded score digest. It needs neither the final observation file nor the reference answer file.

Supply each calibration triplet and every registered study arm. This example shows the two OpenAI conditions with one expected funding program.

```bash
python -m experiments.frozen_usage \
  --manifest private/study-manifest.json --settings private/study-settings.json \
  --score private/study-score.json --score-sha256 RECORDED_SCORE_SHA256 \
  --calibration private/standard-cal-plan.json private/standard-cal-transcript.json private/standard-fit.json \
  --calibration private/grounded-cal-plan.json private/grounded-cal-transcript.json private/grounded-fit.json \
  --arm private/standard-plan.json private/standard-transcript.json \
  --arm private/grounded-plan.json private/grounded-transcript.json \
  --database private/usage.sqlite --program openai_cybersecurity_grant \
  --out private/study-usage-audit.json
```

The audit requires declared provider exports and rejects request IDs reused across calibration and study captures. It reads one SQLite snapshot and applies the same amount and attribution tests as development reconciliation. Gross estimates are added without intermediate rounding. The report gives separate calibration and study subtotals, including matching receipts from failed slots. The complete planned-slot total is null until every planned slot has a verified local match. The report omits provider request IDs, original case IDs and raw receipts.

Record the audit file digest. The [study report verifier](study-evidence.md#recompute-the-score-from-custody-inputs) can replay the audit against the same local ledger and capture sources. A successful replay adds the complete report's content digest to the coverage counts.

The arithmetic validator is covered by the evaluator protocol and frozen companion-source digests. Reproduce an earlier manifest at its declared evaluator revision. Use the current source to prepare and freeze any subsequent study.

The scope covers only request IDs captured for planned slots. Reconcile earlier retries, exploratory calls, provider discounts and adjustments with their own privately retained records and invoice review. The audit does not authenticate the score's author, grant spending permission, or verify billing.
