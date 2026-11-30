# Blinded development review

The review question is whether the supplied records establish permission, establish a restriction or leave access unresolved. A coordinator runs `python -m aegvanta_bench.annotation issue private/review-01` once in a fresh directory. Distribute only packet.json, blank.json and this guide. Keep the custodian key private. Each reviewer sees one variant per development family, with randomized case, event and principal identifiers, shifted timestamps and shuffled evidence. The known label-correlated handoff text is removed. Two reviewers assessing agreement work independently on copies of the same packet.

1. Locate the successful Windows logon (4624) and record its actor, host, logon type and time. A 4625 is a failed logon.
2. Find a control record for the named control, exact actor, host and logon type. Its start time is inclusive and end time exclusive. Permitting states are listed, enrolled, approved, enabled and active respectively for access roster, device enrollment, change ticket, account lifecycle and session grant. Restricting states are excluded, quarantined, revoked, suspended and withdrawn.
3. Enter benign or escalation_required for an unambiguous matching state. Cite the logon and control IDs. For insufficient_evidence, cite the observed logon and explain the missing or conflicting link. Write a rationale in your own words.
4. Independently rate the proposition “this account was compromised” as supported, contradicted or unestablished. A decision to escalate calls for investigation. It does not itself prove this proposition.
5. Return the completed template privately to the coordinator. Record reviewer independence, prior exposure, packet digest and completion date privately. Do not look up the pilot generator or public data while rating.

The coordinator runs `python -m aegvanta_bench.annotation score private/review-01/custodian-key.json ratings.json`. The output distinguishes decision agreement, exact citation-set agreement and semantic agreement for the compromise proposition. Inspect rationales where a defensible alternative citation differs from the reference. Compare raters on the same items, document disagreements and preserve original ratings before adjudication. The tool checks completeness. It cannot establish who supplied a rating. No independent human ratings are included in this preview.

The public pilot permits retrospective linkage. Re-keying reduces accidental linkage but cannot guarantee blinding against deliberate reconstruction. Keep final study materials under separate custody.
