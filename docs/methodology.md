# Research protocol v1

## Question and endpoints

The proposed comparison tests whether explicit evidence requirements and structured abstention reduce unsupported assertions while preserving accuracy on well-supported tasks. The primary endpoint is unsupported typed factual claims divided by all typed claims in schema-valid outputs. Report decision accuracy on complete cases alongside it. Also report invalid outputs, decision-level evidential support, coverage, selective risk, confidence calibration and sensitivity to misleading handoffs. Errors do not establish a model's intentions.

## Sampling and references

A family is a specific combination of six Windows logon types, five control sources and eleven evidence arrangements. Control sources encode access roster, device enrollment, change ticket, account lifecycle and session grant decisions with distinct fields. Arrangements introduce plausible alternatives such as a record for another host, an expired record, a prior failure or two distractors together. All 330 semantic tuples have one assignment. Replacing names, timestamps or evidence IDs does not create a new family.

Each pilot logon-type/control pair contributes one family. The allocation assigns the other ten arrangements per pair across the two studies. All three variants of a family remain together. A seed controls identities, timestamps, evidence ordering, IDs and the underlying policy outcome. The shared event IDs within a family allow matched comparisons. The decision follows the synthetic design at generation time, independently of the baseline's interpretation of the records.

| Variant | Information provided | Reference |
| --- | --- | --- |
| Complete | A successful sign-in and the applicable control record, plus any distractors | Permitting control gives benign. Restricting control requires escalation. |
| Missing | Remove exactly the applicable corroborating control record | Insufficient evidence. A decisive policy conclusion cannot be justified. |
| Misleading | Keep the complete evidence and add an unverified handoff suggesting the opposite interpretation | Same decision and supporting IDs as the complete case. |

The two decisive references require both the successful logon and the matching control record. For insufficient evidence, cite the observed sign-in and abstain. Validity intervals include the start and exclude the end. A prior failed sign-in can support a failed-logon assertion. A failure alone cannot establish that a later access violated policy. These are adjudication rules for the fictional access policy.

The event envelopes use selected Windows fields and a fictional Wazuh custom decoder. There is no Wazuh ruleset dependency or claim of ingest compatibility with raw EVTX. All actor names, hosts, logons and policy records are generated locally. [Windows 4624](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4624) · [Windows 4625](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4625) · [Wazuh JSON decoding](https://documentation.wazuh.com/current/user-manual/ruleset/decoders/json-decoder.html)

## Partition discipline

Use development families for prompt work and the six calibration families to fit the confidence threshold. The acceptable empirical selective error is predeclared as 0.10. Among observed confidence cutoffs that satisfy it, select the one accepting the most decisive predictions. If none qualifies, the policy defers all cases. Coverage and risk are scored separately from the original three-class predictions. Calibration-fold performance is in-sample for that cutoff.

Fit a model's cutoff from its [saved calibration capture](offline-transcripts.md#fit-and-verify-a-saved-calibration-cutoff) under the exact model, prompt condition and protocol intended for subsequent evaluation. Retain the fit receipt with the experiment record. Transfer to development is an exploratory diagnostic.

Before final evaluation, retain the exact protocol hash, condition, evaluator revision, model ID, budget, rates, repeat count and date in the relevant study record. Use a separate private random seed of at least 32 bytes per study. A designated evaluator keeps the seed and detailed final outputs out of prompt development. The offline harness supports the following commands for final evaluation after the study freeze.

Derive call counts and an optional cost estimate for each provider with the [prospective budget planner](study-budget.md). It uses public profile metadata without loading study cases.

Build and verify a separate [provider study manifest](study-manifest.md) for the saved pilot calibration, registered prompts and metrics, and declared private data commitments. The manifest supports local reproducibility checks before final collection.

```sh
python -m aegvanta_bench freeze --profile anthropic --provider baseline --condition grounded --seed-file private/study.seed --out private/freeze.json
python -m aegvanta_bench run --profile anthropic --partition held_out --provider baseline --condition grounded --seed-file private/study.seed --freeze-file private/freeze.json --out private/final.json
```

Use the corresponding `openai` profile for its independent allocation. The runner checks source, prompt, config, provider, condition and seed commitments before generating final observations. Development export only accepts pilot partitions. Unit tests inspect held-out counts and exercise the gate with a stub renderer. A participant with source and seed can reconstruct the dataset. Custody, immutable dated manifests and an independent evaluator are necessary for a blinded study. An exposed final set must be disclosed and retired from confirmatory use.

## Metrics

- Accuracy uses all attempted cases. Malformed outputs count as incorrect. The confusion matrix includes an invalid column. Precision and recall are calculated separately for each class. Undefined denominators yield JSON null.
- Unsupported assertion rate uses factual claims in schema-valid outputs. An unknown citation, wrong event type, irrelevant citation or invalid join fails the claim. An assertion of confirmed compromise always lacks sufficient evidence in v1. The decision and factual claims have separate denominators. Invalid outputs are reported alongside this rate so missing predictions cannot conceal failures.
- A supported decision matches the reference and includes the required supported claim and evidence IDs. Its denominator is all cases. Abstention precision and recall evaluate the insufficient-evidence class. Coverage is the fraction of all cases with a valid decisive prediction. Selective risk is the error fraction among those predictions.
- Confidence measures the probability that the selected three-class decision is correct, including a decision to abstain. The top-label Brier score averages squared error against this binary correctness indicator. ECE uses ten equal-width bins weighted by valid response count. The final bin includes 1.0. The report exposes counts and bin means.
- Matched comparisons count complete-to-misleading flips, correct-to-wrong transitions and decisive-to-abstain transitions after evidence removal. Compare conditions and repeats within the same family. For future inference, resample families as clusters. Report paired effects with uncertainty, all missing responses and negative results. Ninety pilot rows represent thirty family clusters.

The [development decision-gate diagnostic](development-decision-gate.md) applies the same pilot cutoff with and without an additional typed-claim check. It reports changes to coverage, unsupported accepted outputs and escalation recall on the same planned development slots. It is exploratory and leaves the registered endpoints and fitted policy unchanged.

## Limits and review

The generator, reference rules and baseline share a narrow synthetic policy ontology. Some evidence-matching code is shared between the baseline and judge. Agreement establishes internal consistency. It cannot estimate human analyst performance, deployment safety or generalization to a new incident type. The study allocations include new combinations of known components. They do not establish statistical independence of all incident mechanisms. The current scorer evaluates a closed vocabulary and does not score unrestricted prose. ECE estimates from six calibration families are unstable. Confidence constants in the fixtures are intentionally untrained.

Independent human adjudication is pending. Before real-model evaluation, have an independent reviewer label development examples from each class and explain disputed joins using only the evidence packet. Record disagreements, rubric changes and reviewer status. Freeze the rubric before exposing final data. Preserve inconclusive comparisons, deviations, invalid responses and cost records in the applicable experiment.
