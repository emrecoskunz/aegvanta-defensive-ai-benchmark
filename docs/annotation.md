# Blinded development review

The review question is whether the supplied records establish permission, establish a restriction or leave access unresolved. A coordinator runs `python -m aegvanta_bench.annotation issue private/review-01` once in a fresh directory. Distribute only packet.json, blank.json and this guide. Keep the custodian key private. Each reviewer sees one variant per development family, with randomized case, event and principal identifiers, shifted timestamps and shuffled evidence. The known label-correlated handoff text is removed. Two reviewers assessing agreement work independently on copies of the same packet.

The commands that issue review bundles stage the reviewer and custody files together before making the requested directory available. A write failure during staging leaves no issued bundle and can be retried at the same path. On Windows a short retry handles temporary access and sharing errors during the final move. Choose a coordinator-controlled parent directory and distribute only the designated reviewer files after the command succeeds.

An already issued case packet can be opened in a self-contained offline form. Generate it from the original packet and its separately recorded digest, then give the reviewer the form and the applicable guide and licenses. The form contains the blinded observations. The coordinator keeps the original packet for intake. Reviews and drafts remain local until the reviewer returns the completed file privately.

```sh
python -m experiments.pilot_review_form --packet private/review-01/packet.json --packet-sha256 PACKET_SHA256 --private-directory private/review-form-01
```

1. Locate the successful Windows logon (4624) and record its actor, host, logon type and time. A 4625 is a failed logon.
2. Find a control record for the named control, exact actor, host and logon type. Its start time is inclusive and end time exclusive. Permitting states are listed, enrolled, approved, enabled and active respectively for access roster, device enrollment, change ticket, account lifecycle and session grant. Restricting states are excluded, quarantined, revoked, suspended and withdrawn.
3. Enter benign or escalation_required for an unambiguous matching state. Cite the logon and control IDs. For insufficient_evidence, cite the observed logon and explain the missing or conflicting link. Write a rationale in your own words.
4. Independently rate the proposition “this account was compromised” as supported, contradicted or unestablished. A decision to escalate calls for investigation. It does not itself prove this proposition.
5. Return the completed template privately to the coordinator. Record reviewer independence, prior exposure, packet digest and completion date privately. Do not look up the pilot generator or public data while rating.

## Paired agreement and adjudication

Before distributing the packet, record the SHA-256 of its exact bytes. Validate each return separately when it arrives. Use distinct files even when the reviewers' answers agree. Complete intake before either reviewer sees the other reviewer's answers or the custodian reference.

```sh
python -m aegvanta_bench.annotation intake private/review-01/packet.json \
  private/review-01/reviewer-a.json --packet-sha256 PACKET_SHA256 \
  --source declared_human --out private/review-01/reviewer-a-intake.json
```

Repeat intake for reviewer B with their own return and receipt paths. Each receipt contains the packet and return digests, item count and declared source. Keep the receipts privately with the original files. Use the two recorded `ratings_sha256` values in the comparison.

```sh
python -m aegvanta_bench.annotation compare private/review-01/packet.json \
  private/review-01/reviewer-a.json private/review-01/reviewer-b.json \
  --packet-sha256 PACKET_SHA256 --first-sha256 FIRST_SHA256 --second-sha256 SECOND_SHA256 \
  --source declared_human
```

Use `--source synthetic_fixture` for scripted dry runs. Intake and comparison use the distributed observations and require one complete rating per reviewer per item with case-local citations. The comparison checks both return digests when provided and sets `rating_intake_digests_verified`. Older comparisons without these flags remain supported. The report records decision and compromise-claim cross-tabulations, raw agreement, unweighted Cohen's kappa and exact citation-set agreement. Rows in a cross-tabulation represent the first reviewer. Kappa is null when both raters choose the same category for every item. Report raw counts and category marginals alongside kappa because the development sample is small and label prevalence affects kappa. Citation sets can differ even when both rationales are defensible.

Use the listed item IDs and fields to open disagreements in the original files. Review both rationales privately and preserve the two original ratings and any adjudicated decision with its justification. The comparison output omits free-text rationales. Independently record who reviewed the materials and any prior exposure through the private review process. Declaring a human source does not authenticate reviewer identity or establish independence.

After recording agreement, the custodian can run `python -m aegvanta_bench.annotation score private/review-01/custodian-key.json ratings.json` for each returned file. That step compares the decision, exact citations and compromise proposition to the reference rubric. These checks neither rate the semantics of free-text rationales nor measure agreement for every potential security assertion. No independent human ratings are included in this preview.

The public pilot permits retrospective linkage. Re-keying reduces accidental linkage but cannot guarantee blinding against deliberate reconstruction. Keep final study materials under separate custody.
