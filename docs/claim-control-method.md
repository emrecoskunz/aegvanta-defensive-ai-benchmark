# Coordinator protocol for blinded typed-claim controls

Use a fresh private directory from the benchmark source checkout.

```sh
python -m experiments.claim_review_controls --private-directory private/typed-controls-01
```

The command prepares `reviewer-packet.zip` and a separate `custody` directory. Give each reviewer a copy of only the ZIP. The ZIP contains the blinded observations, a blank response template, two guides and the dataset attribution and licenses. Record the archive digest in the private study record before sending. The custody directory retains the plan, synthetic transcript, packet hashes, authored control judgments and alias mapping. Preserve it unchanged until both reviews have been returned. Keep the composition and the custody files private during review.

## Control design

The packet uses exactly one typed assertion from each of the 72 public development observations. All 24 families contribute three related variants. Citations resolve to records in the observation. The 36 controls with intended support and 36 without include policy claims with matching or incompatible dispositions, Windows logon claims with matching or mismatched event records, and unsupported compromise claims attached to genuine logons. Four supported predicate types and one compromise-only negative control exercise the schema. The controls are authored using the synthetic scenario reference and observed event IDs. The deterministic validator does its own evaluation during packet issuance. Agreement between construction and validation is an engineering check within this benchmark.

Reviewers see independently remapped observations, evidence IDs and shuffled claims. They rate the actual cited evidence and explain their judgments. Ask both reviewers to record prior exposure privately before rating. The public pilot can be reconstructed by a familiar reviewer, and claims from one family are correlated. Keep the sample apart from independent held-out experiments. The synthetic plan uses an adapter shape solely to carry the fixture through the existing development tooling.

## Return and review

Use the two original returned templates with the [claim comparison command](claim-review.md). Supply the hashes of `packet.json` and `custodian.json` recorded in `custody/manifest.json`. The comparator's fixture mode is for automated rehearsals. Use declared human provenance only for actual human responses and verify independence separately.

Compare the first and second ratings before exposing the authored controls. After sealing both ratings, compare each one against both the authored judgments and deterministic output and adjudicate any disagreements privately. Retain the original files and denominators. Completion of packet preparation is separate from completion of human review.
