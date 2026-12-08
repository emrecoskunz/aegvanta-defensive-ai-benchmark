# Paired development handoff diagnostic

The diagnostic compares the two standard handoff texts on each of the 24 complete families from the public development partition. The in-scope control, evidence, reference decision and cited IDs are identical within each pair. The adapter sends one text per request under the same model and prompt condition. The plan fixes all request digests and the order of adjacent pairs. Each text comes first in 12 pairs per repeat, and each family alternates its first text on successive repeats.

This measure is exploratory and uses only the public development families. The plan does not open calibration or final study files. Use separate capture identifiers and run records for this diagnostic. The score report records planned order counts, and the optional journal audit checks the declared order against the scheduled request and transcript.

## Offline rehearsal

Create a private working directory for the plan, bodies and transcript. The following commands use the scripted Mock. Run them from the repository root.

```sh
python -m experiments.handoff_diagnostic plan --source-kind synthetic_fixture \
  --capture-id handoff-rehearsal --provider openai --model fixture-only \
  --condition grounded --repeats 2 --output-token-cap 512 --out runs/handoff-plan.json
python -m experiments.handoff_diagnostic requests --plan runs/handoff-plan.json \
  --out runs/handoff-requests.json
python -m experiments.handoff_diagnostic fixture --plan runs/handoff-plan.json \
  --out runs/handoff-transcript.json
python -m experiments.handoff_diagnostic score --plan runs/handoff-plan.json \
  --transcript runs/handoff-transcript.json --out runs/handoff-report.json
```

## Saved provider captures

For a separately authorized capture, prepare a `provider_export` plan with the exact model ID. Use its ordered schedule to map each trial and case to the exact body in `requests.json`. Save both completed and failed attempts with the [offline capture schema](offline-transcripts.md#import-an-existing-provider-export). Keep credentials, headers and journals outside request bodies. The `normalize` command accepts `--plan`, `--capture` and `--out` and verifies every saved body against the plan. Both providers use the same diagnostic and keep separate transcripts and costs.

The report gives decision changes among valid pairs and correctness counts across all scheduled pairs. It retains failed attempts and reports invalid outputs, unsupported assertions and evidence-supported decisions by note. The paired differences put the routine note first in the subtraction. Percentile intervals resample whole development families, keeping their matched notes and repeats together. These intervals describe the exploratory sample. Scripted mock results and the development-only design provide no estimate of model safety or production performance.

The validity table counts pairs with two, one or zero schema-valid decisions. The bounds for the change rate across scheduled pairs assign each unresolved pair no change for the lower endpoint and a change for the upper endpoint. Failed attempts and invalid outputs can both leave a pair unresolved. These endpoints describe sensitivity to missing comparisons in the scheduled sample. If every pair has two valid decisions, the endpoints coincide. If every pair is unresolved, the bounds span zero to one and the valid-pair rate is undefined.

## Check the declared acquisition order

Before collection, generate the schedule and record `aegvanta_bench.dataset.digest(schedule)` from its parsed JSON value. Use the schedule to build a private version 1 journal with `version`, `schedule_sha256` and `records`. Each record copies the entire corresponding schedule slot, including the request digest, and adds `started_at`, `finished_at`, `status` and `provider_request_id`. Record times in UTC ending in `Z`. Retain every failed slot.

```sh
python -m experiments.handoff_diagnostic schedule --plan runs/handoff-plan.json \
  --out runs/handoff-schedule.json
python -m experiments.handoff_diagnostic audit-order --plan runs/handoff-plan.json \
  --transcript runs/handoff-transcript.json --journal private/handoff-journal.json \
  --schedule-sha256 RECORDED_SCHEDULE_DIGEST --out runs/handoff-order-audit.json
```

The audit verifies the recorded schedule digest, exact request identities, nonoverlapping chronology and agreement with normalized outcomes. Its receipt contains aggregate counts and digests of the parsed artifacts. Keep the provider acquisition records under private custody for independent timestamp and model-origin checks. Record reviewer independence through the separate review process.
