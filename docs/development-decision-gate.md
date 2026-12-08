# Development diagnostic for typed evidence and confidence

Compare two offline review policies on the same saved public development
predictions. The comparator rebuilds the [pilot calibration fit
receipt](offline-transcripts.md#fit-and-verify-a-saved-calibration-cutoff) and
verifies that the development capture uses the same model, prompt condition
and evaluator protocol. It checks for reused request IDs and families.

```sh
python -m experiments.development_decision_gate \
  --fit-receipt private/fit.json \
  --calibration-plan private/calibration-plan.json \
  --calibration-transcript private/calibration-transcript.json \
  --development-plan private/development-plan.json \
  --development-transcript private/development-transcript.json \
  --out private/development-decision-gate.json
```

The confidence-only policy uses the existing cutoff. The second policy also
requires every typed claim to be supported by its cited records, at least one
supported control claim matching the selected decision, and no pair of
opposing control claims in the same output. It also checks the full observation
for applicable contrary control evidence for each cited successful logon.
The opposing record must match the in-scope control, actor, host, logon type,
and validity interval for that logon. An otherwise supported decisive response
with conflicting evidence is deferred even if it cites only one side.
The development reference decisions and required
evidence IDs enter only when evaluating the selected results. A cutoff that could
accept no decisive case during calibration still defers all development slots.

The report includes raw denominators for coverage, selective label error,
unsupported outputs among accepted cases, supported decisions over all cases,
escalation recall and false benign closure. A failed or malformed response
remains in the planned denominator. The paired intervals resample 24 public
families while keeping all variants and repeats together. Conditional rates
and their paired differences are undefined when the applicable denominator is
zero. The report includes how many draws had defined differences.

This is an exploratory comparison of local review rules. The validation
shares the benchmark's finite predicate ontology. Its conflict check covers
the selected control and the logons cited by matching control claims.
Additional incident context can require human review.
The review policy does not authorize any action. Use the development evidence
to understand coverage and missed escalations. An apparent improvement in
these fixtures cannot establish real-model or production safety. Keep the
registered studies and their endpoints separate.
