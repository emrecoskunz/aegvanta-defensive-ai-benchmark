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

When a score includes the exploratory fixed-cutoff family comparison, the verifier checks the transition counts against both arm summaries and their manifest cutoffs. It recomputes the rate differences and checks whether each interval endpoint is attainable when resampling those transitions. The receipt records the verified family count for each model. Older scores without this comparison still link. Exact interval replication and family membership can be checked by replaying the scoring command from the original inputs.

For a declared provider export, add `--usage private/frozen-usage.json USAGE_SHA256` to check the [usage reconciliation](accounting.md) against the exact score file, provider, funded program and expected arm counts. The receipt preserves partial coverage and carries no expense amounts. A run with synthetic fixtures uses the prospective budget check by itself.

When a [frozen semantic review comparison](claim-review.md) exists, add `--review private/claim-agreement.json REVIEW_SHA256` and `--review-plan private/semantic-review-plan.json REVIEW_PLAN_SHA256`. The verifier checks the exact plan bytes against the manifest and checks the report's trial and family count against that plan. This verification is required for a report with family-cluster agreement intervals. Older comparison reports can also be linked with only `--review`. In that case the receipt records `sampling_plan_bytes_verified: false`.

All comparisons must match the manifest and ordered capture plan and transcript digests. The receipt records the ratings source, sample size and claim count. When the comparison checked both recorded rating digests, the receipt carries that result. Item aliases, ratings and rationales stay in the private review files. The receipt checks the declared sampling scope. Membership of individual sampled families and reviewer independence remain in the private acquisition and review records.

The receipt records file digests, planned slots and the reported budget or coverage status. It reads only the manifest, supplied report files and the optional sampling plan. Keep the original observations, references, captures and ledger under their existing custody controls. Separate verification is required for source authenticity, billing, human review and execution authorization. A consistent receipt can still report incomplete receipt coverage or a budget estimate above the supplied amount.
