# Custody receipt for blinded development reviews

Follow the [annotation guide](annotation.md#paired-agreement-and-adjudication) when issuing the packet and receiving the two ratings. Record the packet and reference file SHA-256 digests at issuance. Keep the reference digest in the private custody record. Take the exact return digests from the two intake receipts created before either reviewer sees the other reviewer's ratings or the reference. Use distinct files even when the reviewers' answers agree.

After both returns are locked, the custodian runs this command from the source checkout with the four recorded digests.

```text
python -m experiments.case_review_receipt private/review-01/packet.json private/review-01/custodian-key.json private/review-01/reviewer-a.json private/review-01/reviewer-b.json --packet-sha256 PACKET_SHA256 --key-sha256 CUSTODIAN_SHA256 --first-sha256 FIRST_SHA256 --second-sha256 SECOND_SHA256 --source declared_human
```

The command verifies all four files and requires the reference items and available citations to match the issued packet. It outputs agreement between reviewers and reports whether each reviewer matched the reference decision, exact citation set and compromise judgment. Keep the resulting receipt and any subsequent adjudication in the private custody record.

Use `--source synthetic_fixture` for a scripted rehearsal. Real reviewer identity, prior exposure and independence require a separate record. The receipt excludes free-text rationales and the reference answers.

## Third blinded assessment

The coordinator can issue a follow-up assessment for items where the original reviewers differ on the decision, exact citation set or compromise judgment. Select a reviewer without prior access to the original votes or the reference. Record any exposure with the coordinator before issuing the follow-up.

```sh
python -m experiments.case_review_adjudication prepare --packet private/review-01/packet.json PACKET_SHA256 --first private/review-01/reviewer-a.json FIRST_SHA256 --second private/review-01/reviewer-b.json SECOND_SHA256 --out private/review-01/adjudicator-kit.json
```

Record the printed kit digest. Give the third reviewer the kit and the relevant [reviewer guide](evidence-join-reviewer.md). The kit contains the disputed observations and their blank form. It excludes the original votes, the reference and the reason each item was selected. Its scope tells the reviewer that some structured field is disputed. Familiar public examples may still be recognizable. A difference in rationale alone does not trigger a follow-up.

Before preparing or sealing a follow-up, the tool checks the issued Windows and Wazuh record schemas and the remapped synthetic principals. Extra fields in the records cause the command to stop. The kit preserves the validated observations exactly as issued.

The third reviewer copies the kit's `blank` array into a return file and completes one entry per item. For `resolved`, supply the independent decision, case-local citations, compromise judgment and rationale. Use `unresolved` when a conflict, ambiguous guideline or insufficient review context prevents a defensible rating. Explain the difficulty and leave the decision, evidence IDs and compromise judgment empty. A resolved `insufficient_evidence` decision means the reviewer could apply the rubric and concluded that the observation itself leaves the policy outcome open. An empty kit needs no review.

```sh
python -m experiments.case_review_adjudication seal --packet private/review-01/packet.json PACKET_SHA256 --first private/review-01/reviewer-a.json FIRST_SHA256 --second private/review-01/reviewer-b.json SECOND_SHA256 --kit private/review-01/adjudicator-kit.json KIT_SHA256 --returns private/review-01/adjudicator-return.json RETURN_SHA256 --source declared_human --out private/review-01/adjudication-receipt.json
```

Lock the distinct return file when it arrives. An empty kit can be recorded with an empty return array. The tool recreates the disputed subset, checks every recorded file digest and validates the complete return. The receipt preserves initial agreement and counts resolved and unresolved items. It records whether a third decision on a disputed field matches the first rating, the second or neither. It also counts departures from an initial agreement on a different field. Keep the source observations and rationales in the private custody record. The receipt changes no answer key and authenticates no reviewer. Report judgments on this selected subset separately from agreement on the full packet.

## Private reference reconciliation

When the adjudicator return and assessment receipt have been locked, the custodian can compare all three ratings with the key. Use the key digest recorded at original packet issuance and the receipt digest printed by `seal`.

```sh
python -m experiments.case_review_adjudication reconcile --packet private/review-01/packet.json PACKET_SHA256 --first private/review-01/reviewer-a.json FIRST_SHA256 --second private/review-01/reviewer-b.json SECOND_SHA256 --kit private/review-01/adjudicator-kit.json KIT_SHA256 --returns private/review-01/adjudicator-return.json RETURN_SHA256 --receipt private/review-01/adjudication-receipt.json RECEIPT_SHA256 --key private/review-01/custodian-key.json CUSTODIAN_SHA256 --source declared_human --out private/review-01/reference-summary.json
```

The command recomputes the blinded receipt from the locked documents before reading the key. Its private output contains counts per reference decision and per packet variant or join axis. Each original reviewer has a denominator covering the whole group. The third review denominator includes only resolved disputes. The report retains unresolved cases and groups with zero items explicitly. Rubric agreement counts are descriptive and the third review comes from a selected subset. Keep this report private and preserve the original key, even if the third reviewer challenges the rubric. Record any proposed rubric change as a distinct version before final evaluation.
