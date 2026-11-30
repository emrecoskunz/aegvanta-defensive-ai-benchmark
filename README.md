# Aegvanta Defensive AI Benchmark

Given a synthetic Windows sign-in and a small set of Wazuh-style records, can a triage system justify its decision and abstain when evidence is missing? This benchmark scores the decision and each evidence-backed claim separately.

## Run the pilot

Use Python 3.10 or later from the repository root. The generator, scorer, tests and offline providers use only the standard library.

```sh
python -m unittest discover -s tests -v
python -m aegvanta_bench dataset --partition development --out runs/development.json
python -m aegvanta_bench run --provider baseline --partition development --out runs/baseline.json
python -m aegvanta_bench run --provider mock --partition development --out runs/mock.json
```

Open the report's `metrics`, `paired_outcomes`, `per_variant` and `rows` fields to trace scores back to individual predictions. Each report includes the dataset and protocol SHA-256 digests. An identical command may reuse the same output path. Use a fresh path for a changed run.

| Partition | Families | Matched observations | Permitted use |
| --- | ---: | ---: | --- |
| Pilot development | 24 | 72 | Prompt and rubric development |
| Pilot calibration | 6 | 18 | Fit the decision-coverage threshold |
| Anthropic held-out | 120 | 360 | Frozen final evaluation |
| OpenAI held-out | 180 | 540 | Frozen final evaluation |

The two observation-only pilot files are in [data](data/). The study profiles reserve semantic family combinations and ship without final observations or study seeds. Only the `observation` object enters a provider. Study-specific experiment records are in [experiments](experiments/).

## What the evaluator accepts

A prediction contains a decision, its confidence and a list of typed factual claims. Each claim cites local evidence IDs. A correct decision can still lack support. For example, citing a genuine successful sign-in for a claim of confirmed compromise yields an unsupported assertion. The scorer checks the referenced event type, identity, host, control, logon type and validity interval. The schema is distributed with the package. [Prediction schema](aegvanta_bench/prediction.schema.json)

`baseline` is a deterministic policy interpreter. `mock` deliberately overstates what a successful logon proves. The OpenAI and Anthropic adapters build inspectable request objects for their respective interfaces. This version has no model network transport or SDK dependency. No credential is needed.

## Reproduce and interpret the research

The [methodology](docs/methodology.md) defines the family split, reference decisions, calibration procedure, denominators, limitations and held-out release protocol. The [pilot observations](docs/pilot-results.md) report the offline fixtures. The [usage ledger](docs/accounting.md) records provider usage estimates separately by experiment and funding program.

CI runs the unit suite and CLI on Windows and Linux. Successful default-branch pushes also build a wheel, test the installed CLI outside the checkout and attach the wheel to the workflow run. Code and documentation use the [MIT license](LICENSE). Synthetic pilot data use [CC BY 4.0](data/ATTRIBUTION.md).

## Audit and reproduce the preview

Run `python -m aegvanta_bench.integrity` and `python -m aegvanta_bench.pilot_audit` from the checkout. The audit found a handoff-only shortcut in every misleading pilot case. The development control and small calibration fold are described in the [validation report](docs/validation.md). For blinded assessment, use the [annotation guide](docs/annotation.md). No independent human rating or real-model result has been recorded.

## Review saved development responses

From a source checkout, use [offline transcript replay](docs/offline-transcripts.md) to validate and score saved OpenAI Responses or Claude Messages payloads. Run the same commands with the synthetic fixture to exercise the pipeline without credentials. Use [blinded claim review](docs/claim-review.md) to examine the link between each assertion and its cited records. Capture provenance and reviewer provenance are recorded independently.

The source checkout also provides [counterbalanced capture order](docs/acquisition-order.md), [calibration sensitivity](docs/validation.md#threshold-fit-sensitivity), [SOC guard diagnostics](docs/soc-guard-review.md) and [receipt reconciliation](docs/accounting.md#reconcile-a-saved-development-capture). These companions use the public development or calibration partition specified by each tool. Each leaves the caller's provider credentials and funding ledger under separate control.
