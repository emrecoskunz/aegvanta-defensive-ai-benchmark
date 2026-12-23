# Pilot audit and preregistration

Run `python -m aegvanta_bench.pilot_audit` from the source checkout to reconstruct the decisions directly from the published observations. The second implementation does not import the generator's control mapping, baseline matcher or evidence adjudicator. It compares the derived verdict and cited ID set with the separately generated reference. Both implementations encode the same published synthetic rubric. This is an implementation cross-check by the project, and independent human validation is pending.

| Audit | Development | Calibration |
| --- | ---: | ---: |
| Disjoint families | 24 | 6 |
| Complete families requiring escalation | 13 | 1 |
| Escalation rows including matched variants | 26 / 72 | 2 / 18 |
| Independently reconstructed reference and IDs agree | 72 / 72 | 18 / 18 |
| Inverted handoff alone correct on misleading variants | 24 / 24 | 6 / 6 |

The two folds have distinct family and evidence IDs. Families still reuse a small vocabulary of mechanisms and deterministic templates. Related variants share records by design. A rule that inverts the handoff text recovers the correct label in every misleading pilot case. On a separate development diagnostic, each of the 24 complete observations receives both possible handoffs with the evidence held fixed. The handoff-only rule gets 24 of 48 correct. The policy baseline gets 48 of 48.

For prospective captures, [version 3 study settings](study-manifest.md#study-settings) assign the two note texts using family IDs alone. The public pilot rehearsal assigned 12 texts of each kind in development and three of each kind in calibration. The inversion-only rule still got 19 of 24 and 4 of 6 correct, respectively. Equal text counts can coexist with a strong association in a finite cohort. Report the observed shortcut rate and note-conditioned outcomes with the relevant sample sizes. The prospective policy leaves the historical pilot and custody artifacts intact.

The separate [paired development diagnostic](handoff-diagnostic.md) places both note texts on every complete development case. Its offline report keeps both versions of each observation together when comparing label changes, evidence-supported decisions and unsupported assertions.

Version 3 uses accurate floating-point summation for bin mean confidence, top-label Brier score and expected calibration error. The same full-size synthetic captures previously differed in these fields by about `3 × 10⁻¹⁴` across Python 3.10 and 3.12, enough to change score file hashes. Earlier study settings retain their recorded scoring behavior.

The offline pilot runner uses the same summation for its overall, per-variant and repeated-trial metrics. Reports retain the Python version field for provenance. Keep the evaluator revision with prior protocol locks and capture plans because the runtime source change affects their protocol digest.

The calibration fold contains five permitting families and one restricting family. Dropping that one family leaves zero restricting complete cases. Report per-class support, pre-threshold metrics and achieved coverage. The 10% empirical selective-risk rule provides no population error guarantee. The historical 90/90 result measures consistency with a simplified rubric. A real event ID on a compromise assertion still fails semantic entailment. The negative mock fixture exposes this failure.

## Cue from inapplicable control states

```sh
python -m experiments.distractor_polarity --provider baseline --out runs/distractor-polarity.json
python -m experiments.distractor_polarity --provider mock --out runs/distractor-polarity-mock.json
```

From the integrity-listed public development file, match each complete case to the case with its applicable control removed using the successful logon's evidence ID. In 18 of 24 families, the missing case has one or more in-scope Wazuh records and all have the same state. A rule that inverts this state recovers the corresponding complete case's reference decision in all 18. The missing case still calls for abstention because none of those records applies.

The control flips only the permitting or restricting state of those inapplicable records, in both the complete and missing cases. It keeps the event IDs, timestamps, join fields, event order, applicable control and reference citations fixed. It checks the reference invariants using the separate pilot rubric and reports decisions for both states in the same 18 families. Report the 18 eligible families alongside the six with no in-scope distractor. These paired observations reuse the same families. The two offline providers are deterministic controls and supply synthetic results.

After the flip, inversion matches zero of the 18 complete decisions. The explicit policy baseline keeps all 36 complete decisions and all 36 abstentions correct across both settings. The mock emits one unsupported claim in every setting. This diagnostic uses the public development fold and leaves the registered protocol intact.

## Matched development evidence joins

```sh
python -m experiments.evidence_join_controls --provider baseline --out runs/evidence-joins.json
```

The published development observations expose a record-count cue. All eight observations with three Wazuh control records require escalation. A rule that takes the first Wazuh state without joining it to the logon gets 13 of 24 complete observations correct. Taking the last yields 15 of 24. These descriptive counts come from the released development set alone.

The diagnostic derives four sets of matched triples from its 24 complete development observations. Each triple keeps the number of records, ordered record IDs, policy states and handoff constant. It changes which permitting, restricting or nonapplicable record matches the logon on the actor, host, logon type or validity interval. The varied fields also keep their value multisets fixed. Each triple requires one benign decision, one escalation and one abstention. A rule giving the same valid decision across a triple gets exactly one of three correct. The separate pilot rubric implementation checks the authored expected outcomes, and the evaluator checks support separately from decision accuracy.

Use `--provider mock` to exercise the poor scripted fixture. The groups share 24 source families across axes. They are designed controls for the development rubric and supply neither 288 independent observations nor a model performance result. Keep reports separate from the preregistered study and from calibration. The command reads the integrity-listed public development file and uses no provider API.

To prepare a blinded human check of these controls, issue a review from a fresh checkout directory.

```sh
python -m experiments.evidence_join_review --private-directory private/join-review
```

The issuer randomly assigns each of the 24 source families to one review item, with two items per join axis and expected decision combination. The reviewer kit remaps event and principal identifiers, shifts timestamps and shuffles record order. It excludes the join axes, decisions, source-family mappings, and expected citations. Distribute only the issued ZIP to each authorized reviewer. Keep the issuance receipt and key private. Compare and score returned files with the existing [case-level annotation tools](annotation.md#paired-agreement-and-adjudication), using the packet digest in the receipt. Document prior exposure and reviewer independence separately. Publicly described source patterns can still be recognized. Record a [third blinded assessment](case-review-receipt.md#third-blinded-assessment) to preserve structured disagreements, unresolved items and the original ratings.

The issuer prepares the ZIP, key, and receipt together in a temporary directory under the configured destination's parent. The complete bundle appears at the destination once preparation succeeds. A write failure during preparation can be retried at the same path. Use the final path printed by the command for distribution.

### Compare saved responses on the matched controls

The same controls support a separate offline contrast of two saved conditions for one model. Build and record distinct plans before acquisition. A complete pair accounts for 576 request slots per repeat across both arms, irrespective of whether any results are available. This example prepares synthetic requests and runs no acquisition.

```sh
python -m experiments.evidence_join_capture plan --source-kind synthetic_fixture --capture-id joins-standard --provider openai --model fixture-only --condition standard --repeats 2 --output-token-cap 256 --out runs/joins-standard-plan.json
python -m experiments.evidence_join_capture plan --source-kind synthetic_fixture --capture-id joins-grounded --provider openai --model fixture-only --condition grounded --repeats 2 --output-token-cap 256 --out runs/joins-grounded-plan.json
python -m experiments.evidence_join_capture requests --plan runs/joins-standard-plan.json --out runs/joins-standard-requests.json
python -m experiments.evidence_join_capture requests --plan runs/joins-grounded-plan.json --out runs/joins-grounded-requests.json
```

Use the [saved native capture layout](offline-transcripts.md#import-an-existing-provider-export). Record a raw body or a null response for every case and repeat. The `requests` artifact contains the exact outbound adapter bodies indexed by case ID. Keep the case ID outside the request body and reserve `provider_export` for captures from separately authorized collection. Preserve the exact capture bytes and their SHA-256 digests.

```sh
python -m experiments.evidence_join_capture compare --standard runs/joins-standard-plan.json runs/joins-standard-capture.json STANDARD_CAPTURE_SHA256 --grounded runs/joins-grounded-plan.json runs/joins-grounded-capture.json GROUNDED_CAPTURE_SHA256 --out runs/joins-comparison.json
```

The comparison requires supported citations for all three decisions to count a triple as supported. Unsupported claims are measured separately. Missing, refused or malformed outcomes remain in the case and triple denominators. The report includes per-axis counts and paired percentile intervals over source families, with all axes, variants and repeats retained together. This exploratory contrast uses authored public development controls. Report scripted results using their fixture provenance and keep the contrast separate from the registered final study.

For ordered acquisition, prepare the schedule from the two plans before saving any responses.

```sh
python -m experiments.evidence_join_capture schedule --standard-plan runs/joins-standard-plan.json --grounded-plan runs/joins-grounded-plan.json --order-seed 604 --out runs/joins-schedule.json
```

Record the canonical schedule digest printed by this command. The schedule keeps the two conditions adjacent for every case. It balances which condition goes first across source families and reverses that order on alternate repeats. Follow the [version 1 journal format](acquisition-order.md) and retain every scheduled slot, including failures. Add `--schedule runs/joins-schedule.json RECORDED_SCHEDULE_DIGEST --journal runs/joins-journal.json` to `compare` to verify the recorded order, request digests, outcomes, identifiers and nonoverlapping UTC timestamps against the saved captures. The report records whether the optional local comparison was performed by including the `acquisition_order` section. Provider origin, journal timestamp authenticity and spending authorization require separate evidence.

## Handoff presence and wording

In the published development fold, all 24 cases with a handoff have a decisive reference. The 48 cases without a handoff contain 11 benign references, 13 escalations and 24 abstentions. Balancing the two note texts among cases with a note leaves this presence cue intact.

```sh
python -m experiments.evidence_join_controls --provider baseline --handoff-crossover --out runs/evidence-joins-handoffs.json
```

The optional report applies no note and each of the two note texts to every matched decision. Within a group of three input treatments, only the handoff changes. The evidence records, reference decision and required citations stay fixed. Each join axis has nine note-by-reference cells with 24 cases per cell. The report uses 24 source families across all four axes.

Counts are shown for each reference label and treatment. Each note is paired with the same evidence without a note. Decision changes require valid responses in both treatments. The report counts changed validity and both directions of abstention transitions separately. For an insufficient-evidence reference, a transition from abstention to a decisive prediction is an unsupported closure or escalation under this rubric. Interpret agreement alongside correctness and claim support. Stable predictions can still be wrong. Use this diagnostic with the offline baseline or mock while preserving the registered study inputs and calibration.

The existing capture tool can also prepare exact adapter requests, schedule their order, and replay a saved response file for one prompt condition.

```sh
python -m experiments.evidence_join_capture plan --source-kind synthetic_fixture --capture-id handoff-grounded --provider openai --model fixture-only --condition grounded --repeats 2 --output-token-cap 256 --handoff-crossover --out runs/handoff-plan.json
python -m experiments.evidence_join_capture requests --plan runs/handoff-plan.json --out runs/handoff-requests.json
python -m experiments.evidence_join_capture handoff-schedule --plan runs/handoff-plan.json --order-seed 604 --out runs/handoff-order.json
python -m experiments.evidence_join_capture handoff-replay --plan runs/handoff-plan.json --capture runs/handoff-capture.json --capture-sha256 RECORDED_CAPTURE_SHA256 --schedule runs/handoff-order.json RECORDED_ORDER_SHA256 --journal runs/handoff-journal.json --out runs/handoff-report.json
```

Use the [saved native capture layout](offline-transcripts.md#import-an-existing-provider-export) with one record per planned case and repeat. Include failed acquisitions and record the exact file digest before replay. The replay rebuilds the public controls and request digests, verifies the file digest, and counts each failed acquisition as an invalid response in its planned cell. Pairing stays within the same reference case and repeat. A capture of 864 positions per repeat still uses 24 source families. These commands run locally and neither collect responses nor verify provider origin. Use separate plans and reports for the two prompt conditions.

Fix the public order seed and record the printed canonical schedule digest before acquisition. Keep each three-treatment group adjacent. Within every join axis and reference label, each of the six treatment orders is assigned to four families per repeat. Each treatment for a group occupies all three positions over three successive repeats. Follow the [version 1 journal format](acquisition-order.md) and copy every slot field, including its `handoff` treatment, into its journal record. Send only the adapter request body to the model. The schedule and journal stay with the operator.

Supply both `--schedule` and `--journal` for acquisition auditing, or omit both for replay without an order audit. Audited replay requires all scheduled attempts, including failures, matching request digests, outcomes and provider request identifiers, and nonoverlapping UTC intervals. The report lists observed journal coverage and the scheduled order counts by repeat, axis and reference label. Local checks cannot authenticate journal timestamps or provider origin. Counterbalancing addresses treatment position within each prompt condition. Comparisons across conditions acquired at different times can still reflect differences in the acquisition window.

Add `--missing-response-bounds` to `handoff-replay` to quantify how much incomplete pairs could change the result. For each note, join axis and reference label, the report gives the minimum and maximum count and rate for any decision change and both directions of abstention. The calculation retains every planned pair and treats the label of a failed or invalid response as unknown. A valid response still constrains possible transitions. With a valid abstention before the note and a missing response after it, a switch to a decisive label is possible. The reverse transition is impossible for that pair. The resulting ranges are separate worst-case bounds for hypothetical labels. They do not estimate model decisions or statistical uncertainty. Report them alongside observed pair coverage and invalid response counts.

## Threshold-fit sensitivity

From the source checkout, run `python -m experiments.calibration_sensitivity --provider baseline --out runs/baseline-threshold-sensitivity.json` or select `--provider mock`. This offline diagnostic uses only the six public calibration families. It reports unthresholded decisions, the in-sample fit and score, and six leave-one-family-out refits. Every refit excludes all variants of the omitted family. The pooled result uses each omitted row once and divides counts by their respective denominators. Each fold reports its escalation support, so a fit with zero restricting families remains visible. A null threshold defers every case. Recall and rate are null for zero eligible cases.

Escalation recall measures correct accepted escalations among all escalation-required rows. A false benign closure is an accepted benign decision on such a row. A deferral includes invalid responses, explicit abstentions and below-threshold decisions. Record these outcomes separately. The cross-fitted estimate uses the same small authored pilot and provides a sensitivity check of threshold selection. It cannot certify population-level risk or substitute for the independent final test.

### Balanced stress cases from the calibration families

```sh
python -m experiments.calibration_stress --provider baseline --out runs/calibration-stress.json
```

This offline diagnostic verifies the public calibration export against its digest and reconstructs its 18 original records. The original fit contains two escalation-required cases from one source family. The stress suite varies each of the four evidence joins within every complete template. It contains 72 cases and 24 escalation-required cases, all derived from the same six source families.

Apply the threshold fitted on the original rows to these controls. The report also fits six thresholds on the original rows, each time excluding the source family of the controls it will score. All cutoffs use the original label distribution. The constructed set changes the evaluation distribution for this sensitivity check. Its 24 escalation cases provide controlled counterexamples and do not increase the independent sample size. The diagnostic does not change the registered cutoff or provide a model performance estimate. Use `--provider mock` for a separate negative fixture.

To replay saved native responses, prepare a separate stress plan and export its request bodies. This example selects the OpenAI response layout with a synthetic source declaration. Use the same provider, exact model, prompt condition, source kind and explicit output token cap as the original calibration plan.

```sh
python -m experiments.evidence_join_capture plan --calibration-stress --source-kind synthetic_fixture --capture-id example-stress --provider openai --model fixture-only --condition grounded --repeats 2 --output-token-cap 256 --out runs/stress-plan.json
python -m experiments.evidence_join_capture requests --plan runs/stress-plan.json --out runs/stress-requests.json
```

Retain the original and stress responses in the [native capture format](offline-transcripts.md#import-an-existing-provider-export). Normalize the original capture and save its [fit receipt](offline-transcripts.md#fit-and-verify-a-saved-calibration-cutoff). Record the SHA-256 of each raw capture file. The command uses the raw files to verify the supplied receipt and to prevent request or response ID reuse across captures.

```sh
python -m experiments.calibration_stress_capture \
  --calibration runs/calibration-plan.json runs/calibration-native.json "$CALIBRATION_SHA256" \
  --stress runs/stress-plan.json runs/stress-native.json "$STRESS_SHA256" \
  --fit-receipt runs/calibration-fit.json --out runs/replayed-calibration-stress.json
```

The report counts planned repeats, missing responses and invalid outputs. The fixed and family-excluded cutoffs use only the original capture. Stress requests omit analyst handoffs and the report records any handoff policy on the original capture. Interpret the two evaluations as sensitivity diagnostics across different case sets. The command runs locally and leaves provider origin unverified. It makes no model calls and posts no funding receipts.

Each policy reports separate counts for planned escalation slots with a direct model abstention, a below-cutoff or no-cutoff deferral, a failed acquisition or a malformed response. These counts accompany the operational deferral total. For failures and malformed responses, the report also gives lower and upper rates for correct escalations and false benign closures under hypothetical valid replacement outputs. Rates use all planned escalation slots. A slot can widen the upper bound only if its policy has a cutoff. The bounds hold cutoffs and observed outputs fixed, vary one outcome at a time and do not estimate the likelihood of a missing outcome or a population confidence interval.

## Escalation-family support in saved calibration captures

Run the analysis with the plan and transcript from the [saved calibration example](offline-transcripts.md#fit-and-verify-a-saved-calibration-cutoff).

```sh
python -m experiments.calibration_family_risk --calibration-plan runs/calibration-plan.json --calibration-transcript runs/calibration.json --out runs/calibration-family-risk.json
```

The diagnostic counts a family as a false closure if any escalation-required variant or repeat receives an accepted benign decision. It separately counts families with at least one correct accepted escalation and no false closure, and families where every required slot was deferred. Failed or invalid outputs stay in their assigned slots and cannot count as successful escalations. Keep the repeat budget fixed when interpreting this family-level outcome.

The fixed exploratory grid contains cutoffs 0.00, 0.50, 0.70, 0.80, 0.90 and 0.95. One-sided Clopper–Pearson limits use a Bonferroni adjustment for these six cutoffs within each arm. This computation assumes independent and identically distributed escalation families. The pilot consists of authored scenarios and does not establish that assumption. Even zero false closures among the pilot's one escalation family gives an adjusted upper bound of about 99.2%. With zero observed closures, at least 46 independent escalation families would be needed to reach the illustrative 10% limit on this grid. Widening the repeat count cannot add independent families. Always interpret low closure counts alongside deferral.

The command reads only the public calibration partition and reports capture provenance. It leaves the preregistered cutoff rule and study endpoints unchanged. The illustrative 10% bound targets false closures per family and differs from the preregistered empirical selective error per accepted prediction.

### Exact family-block resampling of the fitted cutoff

Run this offline sensitivity check with a saved calibration plan and normalized transcript.

```sh
python -m experiments.calibration_family_refits --calibration-plan runs/calibration-plan.json --calibration-transcript runs/calibration.json --out runs/calibration-family-refits.json
```

Each draw samples six families with replacement and retains every variant and repeat of each selected family. The calculation enumerates the 462 distinct family multiplicity vectors and weights each by the number of matching ordered draws. It refits the registered empirical cutoff for each vector. Under this empirical resampling design, 15,625 of 46,656 draws omit the sole original escalation family. The report separates the cutoff distributions with and without escalation support. A null cutoff defers every slot.

The report also applies each refit to escalation slots from the omitted public calibration families and counts draws with any accepted false benign closure. It counts missing and invalid slots in their original family blocks and reports how many families have a valid slot for each label. Draws reuse the same authored families, so these frequencies describe sensitivity to observed family composition. Population uncertainty and independent validation require separate evidence. Keep the published fit and study protocol for the registered experiment.

The machine-readable preview protocol fixes the primary and companion endpoints, interval procedure, candidate model IDs and two distinct study sizes before any real-model run. Versioned prompt text ships in the package. A release timestamp provides public provenance; it does not establish third-party registration. [Protocol](../aegvanta_bench/prereg-v1.json) · [Prompts](../aegvanta_bench/prompts-v1.json)

The runtime protocol digest covers the packaged Python and JSON files. A source change can produce a different digest even when the data integrity manifest and prompt and metric definitions match. Keep the evaluator revision with the freeze and run an existing locked evaluation with its matching revision. The threshold-fit diagnostic lives outside that digest and publishes its own input protocol and data digests.

The release tests run the public pilot contract check. Run `python -m ci.public_pilot_contract` from the source checkout to verify the export fields, case counts and unique case IDs across development and calibration. The check rejects duplicate JSON keys and nonfinite JSON constants in the manifest and exports. It applies the export checks to the same bytes it checks against the manifest.

For development case reviews, the [custody receipt](case-review-receipt.md) computes paired agreement and reference comparisons from the same locked packet, ratings and reference files.

A coordinator can prepare [blinded typed-claim controls](claim-control-method.md) for a paired human review of reference validity and semantic support.

For offline repeats run `python -m aegvanta_bench run --provider mock --repeats 3 --out runs/mock-three.json`. The first trial has the standard report layout. Later trials retain their rows and metrics. The confidence intervals resample entire families with all their repeats and variants. Percentile limits can collapse for constant outcomes, and six families yield unstable limits. Repeating a deterministic fixture adds no independent evidence. Use distinct experiment records, model snapshots, prompt digests and funding attribution for future real-model trials. Independently review evidence semantics before freezing the final protocol.
