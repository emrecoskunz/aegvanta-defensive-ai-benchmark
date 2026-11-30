# Offline transcript replay

Use this companion experiment to score a captured run against the public development partition. It imports local JSON artifacts. Acquisition and provider authentication are separate work, and this experiment makes zero network calls. It accesses no evaluation seed or held-out observation. It leaves the preview protocol and the existing v0.1.0 command behavior intact.

## Exercise the pipeline with a synthetic fixture

Run these commands from the checkout.

```sh
python -m experiments.offline_transcripts plan --source-kind synthetic_fixture --capture-id tutorial --provider openai --model fixture-only --condition grounded --repeats 2 --out runs/replay-plan.json
python -m experiments.offline_transcripts fixture --plan runs/replay-plan.json --out runs/replay-transcript.json
python -m experiments.offline_transcripts score --plan runs/replay-plan.json --transcript runs/replay-transcript.json --out runs/replay-report.json
```

The plan binds the chosen provider, model, prompt text, repeat count, benchmark protocol and development observations. It also lists a digest of the exact adapter-built request for each case. IDs have no provider significance in a synthetic fixture. The fixture uses the benchmark's deliberately faulty offline Mock and its output is explicitly marked synthetic.

## Import an existing provider export

Use a `provider_export` plan with a unique capture ID, the provider and exact model identifier, condition and repeat count. Prepare an offline JSON transcript with object keys `version`, `plan_sha256` and `records`. Version is the integer 1. The plan digest uses the benchmark's `aegvanta_bench.dataset.digest(plan)`. Keep the original provider exports and acquisition records privately so an auditor can trace imported fields.

Record one entry for every case and trial, even if acquisition failed. An entry has six keys.

| Key | Meaning |
| --- | --- |
| `trial` | Integer from 1 through the planned repeat count |
| `case_id` | Development case ID in the plan |
| `request_sha256` | Digest of the submitted adapter request as in the plan |
| `status` | `response` for captured response text or `failed` for an acquisition failure |
| `output` | Captured decision JSON as text, or null with `failed` |
| `provider_request_id` | Provider identifier. A response requires an ID. A failed attempt may have null if no ID was issued. |

The score command rejects missing or duplicate case-trial slots, duplicate provider IDs, and mismatched plans or requests. It counts failed attempts and malformed results in the denominator and emits per-trial metrics and family-cluster intervals. It does not copy raw output or request IDs into the report.

The digest checks establish consistency between local artifacts and the current benchmark, while provider origin remains independently unverified. A successful import is not evidence of an authorized or billable model call. The scoring command posts no funding receipts. If independently verified receipts exist, post them through the documented metering command under the applicable study and program. [Accounting documentation](accounting.md)
