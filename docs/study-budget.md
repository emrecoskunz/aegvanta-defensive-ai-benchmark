# Prospective study counts and budget

Run the planner once per profile from the source checkout.

```sh
python -m experiments.study_budget --profile openai --out runs/openai-planned-counts.json
python -m experiments.study_budget --profile anthropic --out runs/anthropic-planned-counts.json
```

The command derives main calls from public preregistration metadata using the number of families, variants, prompt conditions, proposed repeats and candidate models. It binds the counts to a digest of that design. The current preview proposes 3,240 OpenAI calls and 4,320 Anthropic calls, before extra attempts. Planning reads only the public design metadata and neither generates nor loads study cases.

Pass `--calibration-repeats 1` to count one public calibration capture per prompt condition and model. Each repeat adds 36 planned calls per model across both conditions. The report lists calibration and held-out counts separately and binds the selected calibration repeats to a planning digest. By default the estimate includes zero calibration repeats. [Saved calibration workflow](offline-transcripts.md#fit-and-verify-a-saved-calibration-cutoff)

If the study's token caps and rates have been documented, add `--assumptions private/openai-budget-assumptions.json` for the matching profile. The assumptions contain a decimal string `budget_usd` and a `models` object with an entry for every candidate model in that profile. Each entry has these fields.

| Field | Purpose |
| --- | --- |
| `input_token_cap`, `output_token_cap` | Assumed token ceiling per attempt, expressed as integers |
| `retry_reserve` | Additional planned attempts for this model, expressed as an integer |
| `input_usd_per_million`, `output_usd_per_million` | Uncached text-token prices in USD, expressed as decimal strings |
| `rates_url`, `rates_as_of` | Pricing source and observation date in YYYY-MM-DD form |

The tool applies the same per-attempt token caps to the main calls, planned calibration calls and explicit retry reserve, then applies the supplied rates with decimal arithmetic. The estimate covers the supplied uncached text-token assumptions. Account-specific discounts, pricing tiers, cache charges, regional adjustments, tool charges and taxes require their own accounting. Without assumptions the estimate is null. The command makes no provider call, grants no spending permission and records no usage or funding receipt. Reconcile real usage separately after authorized execution. [Usage and funding attribution](accounting.md)

The budget comparison uses the exact total across models. If the supplied magnitudes exceed the available arithmetic precision, the command exits with an error before writing an estimate.

## Check prepared main request limits

After [offline request preparation](frozen-acquisition.md), compare the recorded body limits with the same estimate assumptions and calibration repeat count. Use the schedule and request digests recorded at preparation.

```sh
python -m experiments.request_budget \
  --schedule private/prepared-requests/schedule.json --schedule-sha256 RECORDED_SCHEDULE_SHA256 \
  --requests private/prepared-requests/requests.json --requests-sha256 RECORDED_REQUESTS_SHA256 \
  --assumptions private/budget-assumptions.json --calibration-repeats 1 \
  --out private/request-budget-audit.json
```

The report counts every scheduled main attempt. It reports absent, invalid and above-assumption limits separately. Version 2 study settings bind a per-model cap to calibration and main request bodies. The auditor checks each sealed cap against the body before comparing it with the budget assumption. Legacy settings leave the OpenAI field absent and the Claude field at 1,024. The check covers limits on the scheduled main requests. Input token counts, calibration requests, extra attempts, provider billing and spending authorization need separate evidence. Changing a limit changes the request digest and requires a matching calibration fit under the new cap.
