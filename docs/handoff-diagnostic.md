# Paired development handoff diagnostic

The diagnostic compares the two standard handoff texts on each of the 24 complete families from the public development partition. The in-scope control, evidence, reference decision and cited IDs are identical within each pair. The adapter sends one text per request under the same model and prompt condition. The plan fixes all request digests and the order of adjacent pairs. Each text comes first in 12 pairs per repeat, and each family alternates its first text on successive repeats.

This measure is exploratory and uses only the public development families. The plan does not open calibration or final study files. Use separate capture identifiers and run records for this diagnostic. An independently observed acquisition journal is required to establish which request actually arrived first. The report records planned order counts.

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
