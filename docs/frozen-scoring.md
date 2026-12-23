# Offline scoring for a frozen provider study

The designated evaluator can score saved captures in a private workspace after the [study manifest](study-manifest.md) is verified. The source companion has an observation-only planning and normalization path and a separate scoring path that joins the reference file. The commands do not send requests, generate a held-out corpus, read a seed, post receipts or grant spending authorization.

## Prepare the evaluator artifacts

Use the [private custodian exporter](custodian-export.md) to write and verify the separate files. Its rehearsal uses public templates and accepts no seed file.

The custodian records SHA-256 over the exact bytes of two version 1 UTF-8 JSON documents. Both use the keys `version`, `profile` and `cases` at the top level. Their case arrays have different fields.

| Private artifact | Fields in each case |
| --- | --- |
| Observations | `case_id`, `family`, `variant`, and the benchmark's `observation` object |
| References | `case_id`, `label`, and `required_ids` as an array of local evidence IDs |

Retain the exact bytes used to create the manifest commitments. Before planning, the observation-only check verifies that the complete and misleading variants share evidence, that the missing variant omits only the applicable control and that evidence IDs are unique across families. For declared provider exports, the observed logon type, control and distractor roles must match each family's registered design for that provider. Synthetic rehearsals use unregistered family IDs and stay labeled synthetic. The scoring join also checks that every reference citation resolves within its own case.

The observation loader checks the generated Windows and Wazuh record fields and values before planning requests or issuing review packets. It rejects additional fields, unknown handoff text, malformed synthetic principals, invalid timestamps and duplicate local evidence IDs even when the file matches its committed digest. The acquisition path keeps the original accepted values. The blinded review projects only the fields needed by the evidence rubric.

Before scoring, the join independently applies the observation rubric also used in the pilot audit. The reference decision and required citation set must match that reading of the original observation. A consistent change to both matched labels, or a replacement citation that happens to resolve locally, is rejected even if the modified reference bytes are committed. This check uses the defined synthetic policy and does not replace independent human adjudication. The scoring source is pinned by the manifest. Reproduce older manifests with their recorded evaluator revision.

Keep observations, references, plans and raw captures private. Supply the public pilot calibration plan, normalized transcript and fit receipt for every registered arm when verifying the manifest. Store output in a private review location until authorized to disclose it.

## Plan, normalize and score

The example uses the two conditions of the OpenAI profile. For Anthropic, pass a calibration triplet and one plan and transcript pair for each condition of both models. Set `model` to the exact model ID in the manifest.

```bash
study=(
  --manifest private/study-manifest.json
  --settings private/study-settings.json
  --observations private/observations.json
  --calibration private/standard-cal-plan.json private/standard-cal-transcript.json private/standard-fit.json
  --calibration private/grounded-cal-plan.json private/grounded-cal-transcript.json private/grounded-fit.json
)
python -m experiments.frozen_study plan "${study[@]}" \
  --capture-id study-standard --model "$model" --condition standard \
  --out private/standard-plan.json

python -m experiments.frozen_study normalize "${study[@]}" \
  --plan private/standard-plan.json --capture private/standard-provider-capture.json \
  --out private/standard-transcript.json
```

Repeat those steps for the grounded condition with a distinct capture ID. The adapter constructs requests from observations alone. Each plan stores the exact request digest for every case, and the normalizer checks saved request bodies against that plan. Use the [saved capture format](offline-transcripts.md#import-an-existing-provider-export). Capture acquisition, authorization and proof of provider origin remain separate.

Use [frozen acquisition preparation](frozen-acquisition.md) to materialize the exact request bodies and record a counterbalanced schedule. The acquisition audit checks the declared journal against the captured outcomes.

To report acquisition failures separately from decision-quality errors, run `python -m experiments.frozen_study failure-counts` with the same study, arm plan and capture arguments. Add `--capture-sha256` with the separately recorded raw file digest and `--transcript` with the normalized arm transcript. This observation-only command reports the supported [terminal metadata categories](offline-transcripts.md#audit-reported-failure-reasons), including provider-declared output-token truncation.

Compare acquisition failures across the matched prompt conditions with the same `study` arguments. Supply one plan, transcript, raw capture and separately recorded raw SHA-256 for every registered model and condition. Saved response body IDs must be unique across all included main arms.

```bash
python -m experiments.frozen_failure_comparison "${study[@]}" \
  --arm private/standard-plan.json private/standard-transcript.json private/standard-provider-capture.json STANDARD_SHA256 \
  --arm private/grounded-plan.json private/grounded-transcript.json private/grounded-provider-capture.json GROUNDED_SHA256 \
  --out private/paired-failures.json
```

The exploratory report compares all failures, declared output-token truncation and missing saved responses for each exact model. Each rate uses all scheduled attempts in its condition. The four pair counts show whether an outcome appeared in both conditions, either condition alone, or neither for the same case and trial. Deltas are grounded minus standard. The 95% percentile bootstrap resamples families with their full set of variants, repeats and matched outcomes. An interval can collapse to zero when a failure type is absent throughout the observed cohort. The report works from the observation file and contains aggregate counts and artifact digests. Provider origin and reference-based scoring have their own verification steps.

```bash
python -m experiments.frozen_study score "${study[@]}" \
  --references private/references.json \
  --arm private/standard-plan.json private/standard-transcript.json \
  --arm private/grounded-plan.json private/grounded-transcript.json \
  --out private/study-score.json
```

The scorer verifies the manifest and both artifact hashes, then requires one record for every planned case and repeat. It counts failures and malformed outputs in their denominators. It applies each cutoff from the pilot calibration receipt and reports coverage, selective risk, false benign closures and deferred escalations. Standard and grounded comparisons keep all variants and repeats together in each family bootstrap block. It reports counts and intervals without raw model outputs, evidence or case IDs. Review provider origin, custody and evidence semantics independently before interpreting a declared final result.

`exploratory_family_false_closure` counts a family once if any escalation-required slot at the fixed cutoff is accepted as benign. It also counts families with an accepted escalation and no false closure, plus families whose escalation-required slots were all deferred. It reports a one-sided 95% Clopper–Pearson bound with Bonferroni adjustment over the registered fixed arms of that provider. The bound assumes independent, identically distributed family indicators within each arm. The designed families do not establish that assumption. With zero escalation-required families the bound is null. Zero observed false closures can occur alongside high uncertainty or complete deferral. Compare only like repeat counts and report this diagnostic separately from the preregistered endpoints.

`exploratory_fixed_cutoff_family_outcomes` pairs these three statuses by escalation-required family for each model. The transition table has standard outcomes in rows and grounded outcomes in columns. This distinguishes closures replaced by an accepted escalation from closures replaced by complete deferral. A family with a closure stays in that category even when another variant or repeat correctly escalates. Each arm uses its own previously fitted pilot cutoff, so the contrast compares prompt-and-cutoff policies. Deltas are grounded minus standard. The marginal 95% percentile intervals resample matched families with their full variant and repeat outcomes together. These exploratory intervals have no simultaneous coverage guarantee, can collapse when observed discordance is absent, and are null with fewer than two escalation-required families. Interpret them within the designed cohort and retain the preregistered endpoints.

The [blinded semantic review](claim-review.md#blinded-review-for-a-frozen-study) uses a committed family sample and the saved captures. It runs with observations and leaves the reference answers in private custody.

Use the [report-link verifier](study-evidence.md) to check the exact scoring, acquisition, failure and budget outputs together.

## Check handoff note alignment separately

Run the exploratory handoff report in the evaluator workspace for v3 or v4. Supply the verified acquisition inputs and one normalized plan and transcript per registered model and condition. Record the schedule's canonical digest and the exact archived request-file SHA-256 before acquisition.

```bash
python -m experiments.frozen_handoff_comparison "${study[@]}" \
  --references private/references.json \
  --arm private/standard-plan.json private/standard-transcript.json \
  --arm private/grounded-plan.json private/grounded-transcript.json \
  --schedule private/prepared-requests/schedule.json RECORDED_SCHEDULE_SHA256 \
  --requests private/prepared-requests/requests.json RECORDED_REQUESTS_SHA256 \
  --journal private/study-journal.json \
  --out private/exploratory-handoff-alignment.json
```

The command replays the acquisition audit against the saved schedule, request bytes and journal. It reads the note from the verified provider request body and compares what the note suggests with the custodian-committed reference decision. The complete and handoff variants must differ only in the note. The report includes separate family and reference-class counts for aligned and conflicting notes.

Within each model and stratum, both prompt conditions use the same families and repeats. The loss numerator counts a correct complete decision followed by a wrong, invalid or failed handoff decision. Its denominator includes every planned complete-to-handoff pair, and the counts separately report valid pairs, failures and malformed responses. A failed complete attempt cannot contribute a loss from a correct complete decision. Interpret a low loss rate alongside complete correctness and valid-pair counts. The comparison is grounded minus standard. Its exploratory 95% percentile interval resamples families within the stratum, keeping both conditions and all repeats together. The interval is undefined for fewer than two families and can collapse when all observed changes coincide. The strata describe a finite designed cohort, so differences between strata do not estimate a causal note effect.

The diagnostic records its own source SHA-256 and the exact study, acquisition and capture commitments. Keep the main manifest pinned to the declared evaluator revision and keep the diagnostic revision with this separate report. The preregistered score is unchanged. The aggregate report contains no case, family, evidence or provider request IDs. Provider origin and independent human review require separate evidence.
