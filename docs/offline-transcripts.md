# Offline transcript replay

Use this companion experiment to score a captured run against the public development partition or fit a cutoff from the public calibration partition. It imports local JSON artifacts. Acquisition and provider authentication are separate work, and this experiment makes zero network calls. It accesses no evaluation seed or held-out observation. Plan and replay must use the same evaluator digest. See [runtime digest and threshold fit](validation.md) for what the digest covers.

## Exercise the pipeline with a synthetic fixture

Run these commands from the checkout.

```sh
python -m experiments.offline_transcripts plan --source-kind synthetic_fixture --capture-id tutorial --provider openai --model fixture-only --condition grounded --repeats 2 --out runs/replay-plan.json
python -m experiments.offline_transcripts fixture --plan runs/replay-plan.json --out runs/replay-transcript.json
python -m experiments.offline_transcripts score --plan runs/replay-plan.json --transcript runs/replay-transcript.json --out runs/replay-report.json
```

The plan binds the chosen provider, model, prompt text, repeat count, benchmark protocol and development observations. It also lists a digest of the exact adapter-built request for each case. IDs have no provider significance in a synthetic fixture. The fixture uses the benchmark's deliberately faulty offline Mock and its output is explicitly marked synthetic.

Add `--handoff-policy balanced_handoff_v1 --output-token-cap CAP` to generate a version 3 plan for either public pilot partition. Use the same policy for paired conditions and calibration transfer. The plan keeps the original partition commitment and binds the adjusted request bodies. See [the study settings](study-manifest.md#study-settings) for the matching manifest fields.

Add `--distractor-policy balanced_distractor_states_v1` to those arguments for a version 4 plan. Use the same distractor policy in each paired condition and in the matching calibration plan. Scoring and blinded review reconstruct the evidence presented in those requests.

## Import an existing provider export

Use a `provider_export` plan with a unique capture ID, the provider and exact returned model identifier, condition and repeat count. Keep the original provider exports and acquisition records privately so an auditor can trace imported fields. The normalizer supports saved nonstreaming OpenAI Responses and Claude Messages bodies. [OpenAI response object](https://developers.openai.com/api/reference/resources/responses/methods/retrieve) · [Claude message object](https://platform.claude.com/docs/en/api/messages/create)

Prepare a JSON capture with keys `version`, `plan_sha256` and `records`. Version is the integer 1. The plan digest is `aegvanta_bench.dataset.digest(plan)`. Each record has these keys.

| Key | Meaning |
| --- | --- |
| `trial` and `case_id` | The planned repeat index and public pilot case |
| `request` | The saved outbound JSON body. Keep credentials and HTTP headers outside this field. Its canonical digest must equal the plan's request digest. |
| `provider_request_id` | The provider's HTTP request identifier. Use the actual captured header value. A capture with no response body and no assigned identifier can use null. |
| `response` | The saved successful HTTP response body, or null for an acquisition or HTTP error. Preserve original error data separately. |

```sh
python -m experiments.offline_transcripts normalize --plan runs/replay-plan.json --capture runs/provider-capture.json --out runs/normalized.json
python -m experiments.offline_transcripts score --plan runs/replay-plan.json --transcript runs/normalized.json --out runs/replay-report.json
```

Normalization validates actual saved request bodies against the plan and checks the returned model identifier. It rejects unclosed responses and duplicates in request IDs and response body IDs. Only assistant decision text enters scoring. Intermediate commentary and reasoning are omitted. A refusal, response truncation or tool result leaves the planned slot failed. Use `synthetic_fixture` with a null HTTP request ID to exercise these same paths with invented API-shaped bodies.

## Audit reported failure reasons

Record the SHA-256 of the saved raw capture before analysis. Use the same partition and plan to verify terminal metadata against the normalized transcript.

```sh
python -m experiments.offline_transcripts failure-counts --plan runs/replay-plan.json \
  --capture runs/provider-capture.json --capture-sha256 RECORDED_CAPTURE_SHA256 \
  --transcript runs/normalized.json --out runs/failure-counts.json
```

The audit checks every planned slot and publishes aggregate counts without response text or identifiers. It counts explicit output-token truncation separately from a missing saved body. A missing body leaves the underlying transport or HTTP outcome unknown. Other categories use supported terminal metadata such as filtering, failure, cancellation, refusal or context-window limits. Unrecognized causes remain unclassified. The report also includes the declared output token caps and the corresponding attempt counts. It does not authenticate provider origin, change the scoring denominator or identify why a returned decision failed adjudication. [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/retrieve) · [Claude stop reasons](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons)

## Normalized transcript format

If an acquisition tool already emits normalized records, feed its transcript directly to `score`. The outer JSON keys are the same as the capture's.

Record one entry for every case and trial, even if acquisition failed. An entry has six keys.

| Key | Meaning |
| --- | --- |
| `trial` | Integer from 1 through the planned repeat count |
| `case_id` | Case ID in the plan |
| `request_sha256` | Digest of the submitted adapter request as in the plan |
| `status` | `response` for captured response text or `failed` for an acquisition failure |
| `output` | Captured decision JSON as text, or null with `failed` |
| `provider_request_id` | Provider identifier. A response requires an ID. A failed attempt may have null if no ID was issued. |

The transcript retains completed response text in full. A response longer than 8,192 characters counts as one invalid output in its planned slot. Acquisition failures are counted separately.

The score command rejects missing or duplicate case-trial slots, duplicate provider IDs, and mismatched plans or requests. It counts failed attempts and malformed results in the denominator and emits per-trial metrics and family-cluster intervals. It does not copy raw output or request IDs into the report.

The digest checks establish consistency between local artifacts and the current benchmark, while provider origin remains independently unverified. A successful import is not evidence of an authorized or billable model call. The scoring command posts no funding receipts. If independently verified receipts exist, post them through the documented metering command under the applicable study and program. [Accounting documentation](accounting.md)

Use the normalized plan and transcript for [blinded human review of individual assertions](claim-review.md).
The same files can be used for [SOC guard diagnostics](soc-guard-review.md).

## Compare matched prompt conditions

Prepare distinct `standard` and `grounded` plans for the same provider, exact model, source kind and repeat count. Pair the conditions by case and trial using plans fixed before capture. Use the same development partition and protocol. See [counterbalanced capture order](acquisition-order.md) to fix a sequence and audit the private acquisition journal. A recorded failure keeps its assigned slot. Use distinct actual provider request IDs across arms.

```sh
python -m experiments.paired_comparison --standard-plan runs/standard-plan.json --standard-transcript runs/standard.json --grounded-plan runs/grounded-plan.json --grounded-transcript runs/grounded.json --out runs/paired-report.json
```

Every delta is the grounded rate minus the standard rate. Read unsupported assertions per claim alongside complete-case accuracy, the invalid-output rate and the fraction of all slots that returned an invalid output or at least one unsupported claim. The last two rates expose missing or unusable responses that contribute no claims to the unsupported-assertion denominator. Failed or malformed outputs count as incorrect on complete cases. Consult the four counts of complete-case pairs before interpreting a net difference.

The 95% percentile intervals use 2,000 paired bootstrap draws with seed 604. Each draw samples whole families, carrying both conditions, all variants and all repeats together. Unsupported-assertion rates are micro-averaged over the claims within that arm. If either arm emits zero valid claims in a draw, its unsupported-assertion delta is undefined. The report records the number of defined draws and uses null when no interval can be estimated.

This is an exploratory development contrast. Matching local case and trial records does not establish randomization, provider origin or equal acquisition conditions. The comparison neither reads held-out inputs nor changes the frozen protocol. Report synthetic and declared provider captures separately.

## Fit and verify a saved calibration cutoff

Select `--partition calibration` when creating a calibration plan and when running `fixture` or `normalize` against it. Keep one plan and transcript for each exact model and prompt condition. The plan covers the 18 public calibration cases per repeat and records the calibration observation fingerprint. Existing development plans keep their original format.

```sh
python -m experiments.offline_transcripts plan --partition calibration --source-kind synthetic_fixture --capture-id example-calibration --provider openai --model fixture-only --condition grounded --output-token-cap 256 --out runs/calibration-plan.json
python -m experiments.offline_transcripts requests --partition calibration --plan runs/calibration-plan.json --out runs/calibration-requests.json
python -m experiments.offline_transcripts fixture --partition calibration --plan runs/calibration-plan.json --out runs/calibration.json
python -m experiments.capture_calibration fit --calibration-plan runs/calibration-plan.json --calibration-transcript runs/calibration.json --out runs/calibration-fit.json
```

The illustrative token cap produces a version 2 plan. The offline `requests` command verifies the plan and emits the exact bodies indexed by case ID. Each OpenAI body carries `max_output_tokens` and each Claude body carries `max_tokens`. Use the cap registered for the model in the [study settings](study-manifest.md#study-settings). OpenAI counts reasoning tokens within its output ceiling. The provider's model and account limits still apply. [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create) · [Claude Messages API](https://platform.claude.com/docs/en/api/messages/create)

The fit receipt links the cutoff to canonical digests of the saved plan and complete transcript. It records the cap when one was set, failed attempts, invalid outputs, the in-sample error and coverage, and the leave-one-family-out sensitivity. Each omitted family includes all of its variants and repeats. When no cutoff satisfies the empirical risk rule, the cutoff is null and the selective policy defers every case.

A separate development capture with the matching model, prompt condition, protocol and source kind can test how the saved cutoff transfers. The command recomputes the receipt from the original calibration artifacts, checks family and provider request ID separation, and reports both pre-threshold and post-threshold outcomes. The report marks the transfer as exploratory because development may have informed prompt selection. A passing transfer supplies no guarantee about final cases or production systems.

```sh
python -m experiments.capture_calibration transfer --fit-receipt runs/calibration-fit.json --calibration-plan runs/calibration-plan.json --calibration-transcript runs/calibration.json --development-plan runs/replay-plan.json --development-transcript runs/replay-transcript.json --out runs/threshold-transfer.json
```

Retain the fit receipt, original artifacts and evaluator revision with the relevant experiment's private records. Actual provider origin requires independent acquisition evidence. Use the public pilot calibration data for fitting and reserve the held-out material for the separately frozen evaluation.
