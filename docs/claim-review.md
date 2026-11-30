# Blinded review of individual assertions

Use this companion to check whether reviewers and the deterministic validator agree that the citations establish each structured assertion. It runs offline against a validated development transcript. It complements the case-level [decision review](annotation.md), where reviewers decide how to triage a case.

## Coordinator

Record the analysis question and preselect the trial index before viewing outcomes. The tool includes every schema-valid assertion from that trial. It records failed acquisitions and invalid predictions for every planned slot, including trials that yield zero reviewable claims. Choose a different capture or trial in a separate packet. Variants from the same family and multiple claims from one response are related observations.

```sh
python -m experiments.claim_review issue --plan runs/replay-plan.json --transcript runs/replay-transcript.json --trial 1 --private-directory private/claims-01
```

Record the SHA-256 of the exact bytes of `packet.json` and `custodian.json` when you issue them. Distribute just the packet, blank template and this guide privately. The packet has remapped case, event and actor identifiers, shifted timestamps and shuffled items. It excludes the model identity, decision, confidence, unverified handoff and automated judgments. Keep the custody file, captures and original identities of reviewers private. Reviewers work independently on separate copies of the same packet and must avoid looking up the generator, reference decisions or each other's ratings. Public pilot observations permit retrospective linkage. Record any prior exposure privately.

## Reviewer

For each entry in `items`, open its corresponding entry in `observations`. Use the surrounding records to interpret identifiers and the control in scope, then assess only whether the listed citations establish the predicate.

- `successful_logon` and `failed_logon` assert one Windows event with event ID 4624 and 4625 respectively.
- `control_permits_logon` and `control_restricts_logon` assert that a successful logon and the named control apply to the same actor, host, logon type and time. The start of the control's validity interval is inclusive and its end is exclusive. Read the [control-state rubric](annotation.md) for permitting and restricting states.
- `confirmed_compromise` asserts confirmed account compromise. Decide whether the cited records establish that specific claim. A policy restriction or a successful login by itself does not confirm compromise.

Enter `supported` if the cited records jointly establish the predicate, `contradicted` if they directly establish an incompatible fact, and `unestablished` when the cited records leave a necessary link unresolved. If a citation is missing, it cannot support the proposition. An unrelated record or a gap in context is insufficient to treat the proposition as contradicted. Record a brief rationale for every claim. Return the completed template privately without changing item identifiers.

## Compare privately after both reviews close

```sh
python -m experiments.claim_review compare --packet private/claims-01/packet.json --custodian private/claims-01/custodian.json --first private/claims-01/reviewer-a.json --second private/claims-01/reviewer-b.json --packet-sha256 RECORDED_PACKET_SHA256 --custodian-sha256 RECORDED_CUSTODIAN_SHA256 --source declared_human --out private/claims-01/agreement.json
```

Use `--source synthetic_fixture` for scripted tests, regardless of transcript provenance. The report preserves transcript and rating provenance separately. Declared human provenance still requires verification through the private study record. The report provides the three-way reviewer cross-tabulation and binary cross-tabulations of the validator against each reviewer, with raw agreement and kappa. For the binary tables, contradicted and unestablished both mean unsupported; rows are the validator and columns are the reviewer. The three-way table uses the first reviewer for rows. Inspect disagreements using the original files, document the adjudication separately and preserve both original judgments.

Resolved citation IDs, semantic support and model decision correctness answer distinct questions. Report valid, invalid and failed response counts together with assertion counts. The assertion-level tables are descriptive and weight claims equally. Claims in the same response or family are correlated, so these counts cannot be read as independent sample sizes. This tool handles the finite schema vocabulary. It supplies no evidence about free-form claims or real-model performance until such responses are collected under an authorized protocol.
