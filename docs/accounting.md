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
