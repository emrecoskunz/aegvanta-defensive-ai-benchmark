# Verify study report links

After a frozen study, record the exact file SHA-256 of each completed report in the private study record. Use those recorded digests to verify that the reports refer to the same study, planned requests, and saved captures.

```bash
python -m experiments.study_evidence \
  --manifest private/study-manifest.json MANIFEST_SHA256 \
  --acquisition private/study-acquisition-audit.json ACQUISITION_SHA256 \
  --score private/study-score.json SCORE_SHA256 \
  --failures private/paired-failures.json FAILURES_SHA256 \
  --budget private/request-budget-audit.json BUDGET_SHA256 \
  --out private/study-evidence-receipt.json
```

The verifier checks each file against its separately recorded digest. Acquisition, scoring and failure reports must share the same manifest and the same plan and transcript digests for every model and condition. The reports must agree on scheduled and failed attempts. The budget report must point to the same schedule and request file and use the manifest's calibration scope.

The report-only check reconciles the unsupported-assertion rate, complete-case accuracy, invalid-output rate and between-condition differences with the scoring counts. Each valid output must contribute between one and sixteen claims. A failed acquisition contributes an invalid output. Complete-case pair totals must cover every registered family and repeat. The verifier also checks that the count of invalid or unsupported outputs is possible given the number of invalid outputs and unsupported claims. The receipt's `score_endpoint_totals_checked` field records these aggregate checks. Use score replay to verify the counts and intervals from the original observations, references and captures.

When a score includes the exploratory fixed-cutoff family comparison, the verifier checks the transition counts against both arm summaries and their manifest cutoffs. It recomputes the rate differences and checks whether each interval endpoint is attainable when resampling those transitions. The receipt records the verified family count for each model. Older scores without this comparison still link.

## Recompute the score from custody inputs

An evaluator with access to the original local inputs can append these options to the command above. Repeat the calibration and arm options for every registered model and condition.

```bash
--replay-custody private/settings.json private/observations.json private/references.json \
--replay-calibration private/calibration-plan.json private/calibration-transcript.json private/calibration-fit.json \
--replay-arm private/frozen-plan.json private/frozen-transcript.json
```

Use the evaluator revision committed by the manifest. The command first verifies report links, evaluator source and pilot calibration, then reads the committed observations and references and replays the saved main captures. It compares the entire recomputed score in canonical JSON. The receipt records both the original pinned score file digest and the reproduced content digest. For a declared provider export it also records how many held-out cases it read. A mismatch stops receipt creation. Replay runs offline and does not certify provider origin or human review.

To also reproduce the acquisition, failure and prospective budget reports, append the acquisition files and one raw capture per replay arm in the same order.

```bash
--replay-acquisition private/schedule.json private/requests.json private/journal.json private/budget-assumptions.json \
--replay-raw-capture private/frozen-provider-capture.json
```

The verifier reconstructs the schedule and request bodies from the same observations, checks the journal against the saved arms, and rechecks the prospective budget with the supplied assumptions. It also recomputes failure categories from the raw captures and verifies their agreement with the transcripts. The receipt records canonical content digests for all three reproduced reports. This replay establishes the link between the saved inputs and the reports. Provider identity, journal timestamp authenticity and actual billing are separate checks.

For a declared provider export, add `--usage private/frozen-usage.json USAGE_SHA256` to check the [usage reconciliation](accounting.md) against the exact score file, provider, funded program and expected arm counts. The receipt preserves partial coverage and carries no expense amounts. A run with synthetic fixtures uses the prospective budget check by itself.

To also reproduce the complete usage audit, supply the read-only local ledger and every original calibration and study capture. Repeat the capture options for each model and condition.

```bash
--replay-usage-ledger private/usage.sqlite \
--replay-calibration private/calibration-plan.json private/calibration-transcript.json private/calibration-fit.json \
--replay-arm private/frozen-plan.json private/frozen-transcript.json
```

The verifier uses the pinned score bytes, the committed calibration inputs and the program in the pinned usage report. It compares all reconstructed outcome counts and estimates, then adds `usage_report_content_sha256` to the coverage section. This option works without `--replay-custody` so the accounting coordinator can verify a ledger without obtaining observation or answer files. Use the same ledger snapshot as the original audit. A change to a matched row can invalidate replay even when the gross estimate is unchanged. The receipt exposes a content digest and coverage counts. Provider IDs, receipt line items, expenses and invoice review remain private.

When a [frozen semantic review comparison](claim-review.md) exists, add `--review private/claim-agreement.json REVIEW_SHA256` and `--review-plan private/semantic-review-plan.json REVIEW_PLAN_SHA256`. The verifier checks the exact plan bytes against the manifest and checks the report's trial and family count against that plan. This verification is required for a report with family-cluster agreement intervals. Older comparison reports can also be linked with only `--review`. In that case the receipt records `sampling_plan_bytes_verified: false`.

All comparisons must match the manifest and ordered capture plan and transcript digests. The receipt records the ratings source, sample size and claim count. When the comparison checked both recorded rating digests, the receipt carries that result. Item aliases, ratings and rationales stay in the private review files. To verify that the issued packet came from the frozen families and saved claims, run the separate [semantic review source check](claim-review.md#blinded-review-for-a-frozen-study) and retain its receipt with the comparison.

An authorized custodian can also recompute that comparison from the original issued packet and two returned rating files. Supply the separately recorded digest of the [original issue receipt](claim-review.md#blinded-review-for-a-frozen-study), in addition to the review and its committed plan.

```bash
--review-issue private/issue-receipt.json ISSUE_RECEIPT_SHA256 \
--replay-review private/packet.json private/custodian.json private/first.json private/second.json
```

The command checks that the issue receipt and comparison commit to the same packet, custodian and sampling plan. It then recomputes the agreement, family intervals and disagreement record and compares the complete canonical report. The study receipt records the resulting content digest and the successful issue link. The comparison retains the declared ratings source. Reviewer independence requires separate evidence.

To also reconstruct the issued packet and custody mapping within this verification, supply the exact observations from the manifest and all registered calibration and study arms. The private custodian file must contain the key from the original issuance.

```bash
--replay-review-source private/observations.json \
--replay-calibration private/calibration-plan.json private/calibration-transcript.json private/calibration-fit.json \
--replay-arm private/frozen-plan.json private/frozen-transcript.json
```

This option verifies the sample, observations and saved claims before replaying the ratings. It needs only the observations for this step. The receipt records a canonical source-check digest and the number of observations loaded in `semantic_review.source_replay`. For a declared provider export, `held_out_cases_loaded` covers observation access in either source or score replay. Compare older packets with the original agreement workflow and retain the applicable evaluator revision.

## Link a third blinded assessment

If the coordinator sealed a [third blinded assessment](claim-review.md#third-blinded-assessment), add its recorded report digest and private files to the original agreement replay.

```bash
--adjudication private/adjudication.json ADJUDICATION_SHA256 \
--replay-adjudication private/third-review private/reviewer-c.json
```

Keep `--review`, `--review-plan`, `--review-issue` and `--replay-review` in the command. The verifier replays the original two-reviewer comparison first. It then uses those same packet and rating digests to rebuild the disputed subset and check the third assessment. It records a separate content digest, counts and declared source in `semantic_review.adjudication`. The original agreement and the registered score stay as recorded. Reviewer identity and independence require separate evidence. The third replay uses no observation export, answer key or provider access. Supply `--replay-review-source` separately when the custodian also wants source replay.

The receipt records file digests, planned slots and the reported budget or coverage status. Without replay it reads the manifest, supplied report files and optional sampling plan. Keep the original observations, references, captures and ledger under their existing custody controls. Separate verification is required for source authenticity, billing, human review and execution authorization. A consistent receipt can still report incomplete receipt coverage or a budget estimate above the supplied amount.
