# SOC guard review of saved development predictions

This source-checkout companion connects the benchmark to the separately maintained `soc_triage_guard.py` adapter. Provide the trusted local guard source and the lowercase SHA-256 of the reviewed bytes. The command checks that digest before loading the module.

```sh
python -m experiments.guard_capture_review --plan runs/replay-plan.json --transcript runs/normalized.json --guard-source private/soc_triage_guard.py --guard-sha256 REVIEWED_GUARD_SHA256 --out runs/guard-review.json
```

The benchmark validates the development plan and covers all scheduled response slots. Failed acquisitions and malformed predictions count as unreviewed. For each schema-valid prediction, the command reconstructs the observation serialized in the verified request. Version 3 plans use the recorded handoff policy, which also appears in the report. The command checks that the guard leaves both inputs untouched and reports review-only decisions. The default guard thresholds are recorded as fixed fixture settings.

The report distinguishes the guard's integrity result from the benchmark's semantic support check. A prediction can reference existing records and still make an unsupported assertion. Report the intersection of those outcomes as well as accepted predictions and decisions requiring human review. Coverage divides accepted recommendations by all planned response slots. The report also separates accepted false benign closures from correct accepted escalations. Accepting a recommendation in this diagnostic confers no authority to take action.

The additional typed-claim check counts a structurally accepted recommendation only if every emitted claim is supported by its cited observations. Its selection rule uses the typed evidence validator and the observation records. Reference labels enter only the subsequent escalation and closure counts. The check can defer valid escalation decisions that also contain unsupported claims. It covers the benchmark's finite set of predicates.

The decision-evidence check also requires the control claim for the guard's effective decision. A cited successful logon by itself cannot justify closing or escalating an incident. The same observation-only policy used by the development decision gate defers unsupported claims, missing decision claims and conflicting applicable control evidence. The report gives these reasons and separates accepted decisions, correct escalations and false benign closures after this check. It uses all planned slots for coverage. Reference labels enter only the evaluation counts.

The exploratory comparison reports coverage, escalation recall and false benign closure rates for the two checks on the same saved outcomes. Coverage uses all planned slots. The escalation rates use all escalation-required slots. Failed and invalid responses contribute to these denominators. Differences subtract the typed-claim rate from the decision-evidence rate. The paired 95% percentile intervals use 2,000 draws of whole families, with all variants and repeats together. The report gives the number of families supporting each denominator and the number of draws defining both rates. It withholds an interval when fewer than two families support its denominator. Constant effects can yield a zero-width interval on these authored cases. Interpret these estimates as a development diagnostic on the observed sample.

The bridge emits only aggregate counts, threshold settings and digests. It depends on the trusted guard's local Python implementation and has no provider transport or real action executor. Use synthetic captures for smoke tests and retain the digest of the actual guard revision used for each experiment.
