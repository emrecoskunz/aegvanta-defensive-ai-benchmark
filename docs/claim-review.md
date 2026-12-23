# Blinded review of individual assertions

Use this companion to check whether reviewers and the deterministic validator agree that the citations establish each structured assertion. Both the development and frozen study paths run offline. Claim review complements the case-level [decision review](annotation.md), where reviewers decide how to triage a case.

## Coordinator

Record the analysis question and preselect the trial index before viewing outcomes. The tool includes every schema-valid assertion from that trial. It records failed acquisitions and invalid predictions for every planned slot, including trials that yield zero reviewable claims. Choose a different capture or trial in a separate packet. Variants from the same family and multiple claims from one response are related observations.

```sh
python -m experiments.claim_review issue --plan runs/replay-plan.json --transcript runs/replay-transcript.json --trial 1 --private-directory private/claims-01
```

Record the SHA-256 of the exact bytes of `packet.json` and `custodian.json` when you issue them. Distribute the packet, blank template, review guide and applicable licenses privately. The packet has remapped case, event and actor identifiers, shifted timestamps and shuffled items. It excludes the model identity, decision, confidence, unverified handoff and automated judgments. Keep the custody file, captures and original identities of reviewers private. Reviewers work independently on separate copies of the same packet and must avoid looking up the generator, reference decisions or each other's ratings. Public pilot observations permit retrospective linkage. Record any prior exposure privately.

For development and frozen study issuance, use the completed directory after the [bundle publication step](annotation.md). The frozen study command prepares the issuance receipt before its reviewer directory becomes available.

The authored development controls ZIP includes an offline `review.html` form. To prepare the form for another issued semantic packet, use its separately recorded packet digest from the source checkout.

```sh
python -m experiments.pilot_review_form --packet private/claims-01/packet.json \
  --packet-sha256 RECORDED_PACKET_SHA256 --private-directory private/claim-form-01
```

Open `review.html` in a browser. The form marks the cited records, shows uncited records as context and lists any absent citation aliases. Enter a judgment and rationale for each claim. Save a draft privately if you need to resume. Download the completed `ratings.json` for private return. Claims and citations are fixed by the issued packet. The blank JSON template remains available for manual review.

## Reviewer

For each entry in `items`, open its corresponding entry in `observations`. Use the surrounding records to interpret identifiers and the control in scope, then assess only whether the listed citations establish the predicate.

- `successful_logon` and `failed_logon` assert one Windows event with event ID 4624 and 4625 respectively.
- `control_permits_logon` and `control_restricts_logon` assert that a successful logon and the named control apply to the same actor, host, logon type and time. The start of the control's validity interval is inclusive and its end is exclusive. Read the [control-state rubric](annotation.md) for permitting and restricting states.
- `confirmed_compromise` asserts confirmed account compromise. Decide whether the cited records establish that specific claim. A policy restriction or a successful login by itself does not confirm compromise.

Enter `supported` if the cited records jointly establish the predicate, `contradicted` if they directly establish an incompatible fact, and `unestablished` when the cited records leave a necessary link unresolved. If a citation is missing, it cannot support the proposition. An unrelated record or a gap in context is insufficient to treat the proposition as contradicted. Record a brief rationale for every claim. Return the completed template privately without changing item identifiers.

## Compare privately after both reviews close

When a completed rating file arrives, check it against the issued packet and record its exact byte digest. Run intake separately for each return without opening the other review or the custodian file. The same intake command accepts a frozen study packet.

```sh
python -m experiments.claim_review intake --packet private/claims-01/packet.json \
  --ratings private/claims-01/reviewer-a.json --packet-sha256 RECORDED_PACKET_SHA256 \
  --source declared_human --out private/claims-01/reviewer-a-intake.json
```

When comparing, use each intake receipt's `ratings_sha256` as the corresponding recorded digest. The two optional digest flags are supplied together. Intake checks assignments, judgments and rationales. Independent evidence establishes who provided the files.

```sh
python -m experiments.claim_review compare --packet private/claims-01/packet.json --custodian private/claims-01/custodian.json --first private/claims-01/reviewer-a.json --second private/claims-01/reviewer-b.json --packet-sha256 RECORDED_PACKET_SHA256 --custodian-sha256 RECORDED_CUSTODIAN_SHA256 --first-sha256 RECORDED_FIRST_SHA256 --second-sha256 RECORDED_SECOND_SHA256 --source declared_human --out private/claims-01/agreement.json
```

Use `--source synthetic_fixture` for scripted tests, regardless of transcript provenance. The report preserves transcript and rating provenance separately. Declared human provenance still requires verification through the private study record. The report provides the three-way reviewer cross-tabulation and binary cross-tabulations of the validator against each reviewer, with raw agreement and kappa. For the binary tables, contradicted and unestablished both mean unsupported; rows are the validator and columns are the reviewer. The three-way table uses the first reviewer for rows. Inspect disagreements using the original files, document the adjudication separately and preserve both original judgments.

Resolved citation IDs, semantic support and model decision correctness answer distinct questions. Report valid, invalid and failed response counts together with assertion counts. The assertion-level tables are descriptive and weight claims equally. Claims in the same response or family are correlated, so these counts cannot be read as independent sample sizes. This tool handles the finite schema vocabulary. It supplies no evidence about free-form claims or real-model performance until such responses are collected under an authorized protocol.

## Third blinded assessment

After locking both complete original returns, prepare a follow-up for the claims where the two structured judgments differ. Choose a reviewer without prior access to the initial votes, machine judgments or reference. Give that reviewer only the three files in the generated `reviewer/` directory and the applicable guide and licenses. Keep the issue receipt and the original returns private. The selected items and their evidence retain their issued aliases. Public examples may still be recognizable.

```sh
python -m experiments.claim_review_adjudication issue \
  --packet private/claims-01/packet.json PACKET_SHA256 \
  --first private/claims-01/reviewer-a.json FIRST_SHA256 \
  --second private/claims-01/reviewer-b.json SECOND_SHA256 \
  --private-directory private/claims-01/third
```

Record the issue receipt digest printed by the command. Open the third review's `review.html` offline. Enter a judgment and rationale for each claim. Use `unresolved` when you cannot apply the rubric, for example because its guidance is ambiguous. Use `unestablished` when the relevant citations leave the proposition open and you can give a judgment. An empty packet needs no third reviewer.

Lock the separate third return when it arrives. The seal reconstructs the disputed subset, verifies the three issued files and checks every rating. Use the evaluator revision that issued those files.

```sh
python -m experiments.claim_review_adjudication seal \
  --packet private/claims-01/packet.json PACKET_SHA256 \
  --first private/claims-01/reviewer-a.json FIRST_SHA256 \
  --second private/claims-01/reviewer-b.json SECOND_SHA256 \
  --private-directory private/claims-01/third \
  --issue-sha256 ISSUE_SHA256 \
  --ratings private/claims-01/reviewer-c.json THIRD_SHA256 \
  --source declared_human --out private/claims-01/adjudication.json
```

Use `synthetic_fixture` for rehearsals. For cases with no disputes, record the original agreement and leave adjudication pending or inapplicable. The private receipt preserves initial agreement and separately reports which third judgments match each reviewer, match neither or remain unresolved. Keep the original comparison and ratings as issued. The follow-up measures how disagreements were resolved in a selected subset and leaves the registered endpoints and original agreement intact. Document reviewer identity and exposure separately.

## Blinded review for a frozen study

Before acquisition, record the exact bytes of a version 1 review plan and put their SHA-256 in `semantic_review_plan_sha256` when building the [provider study manifest](study-manifest.md). This example selects 12 families and the first trial.

```json
{"version": 1, "trial": 1, "families": 12, "sampling_seed": 604}
```

The selector ranks family IDs deterministically from this sampling seed, independently of responses and labels. The same selected families, all their variants and one prespecified trial are used in every registered arm. Set `families` to the size of the registered cohort to review all families. The review sampling seed controls only selection and is separate from the data-generation seed.

Use the `study` arguments from [offline scoring](frozen-scoring.md#plan-normalize-and-score) and supply one plan and normalized transcript per registered arm. The reviewer path does not take the answer key. The example shows both arms of one model.

```bash
python -m experiments.frozen_claim_review issue "${study[@]}" \
  --review-plan private/semantic-review-plan.json \
  --arm private/standard-plan.json private/standard-transcript.json \
  --arm private/grounded-plan.json private/grounded-transcript.json \
  --private-directory private/study-review
```

The issuer checks the committed selection and validates every capture before writing files. It pools items across arms, remaps identifiers and timestamps using a fresh private blinding key, and projects evidence to the typed fields used in the rubric. Model identities, conditions, free text, automated judgments and arm mappings remain outside the reviewer packet. Related observations may still have recognizable structures. Remapping reduces accidental linkage without establishing perfect blinding.

Record the issue receipt's exact SHA-256 in the private study register. The designated evaluator can rebuild a newly issued packet and its custody mapping from the manifest, committed sample plan, observations and saved normalized captures. Use the same `study` arguments and all registered arms. The command reads the blinding key from the original custodian file and emits only aggregate counts and file digests. The evaluator can run it before sharing the packet or after a review has closed.

```bash
python -m experiments.frozen_claim_review verify-source "${study[@]}" \
  --review-plan private/semantic-review-plan.json \
  --arm private/standard-plan.json private/standard-transcript.json \
  --arm private/grounded-plan.json private/grounded-transcript.json \
  --issue-receipt private/study-review/custody/issue-receipt.json ISSUE_RECEIPT_SHA256 \
  --packet private/study-review/reviewer/packet.json \
  --blank private/study-review/reviewer/blank.json \
  --custodian private/study-review/custody/custodian.json \
  --out private/study-review-source.json
```

The source check covers the selected trial, observation projection, claim predicates, citation aliases, machine judgments and planned or excluded slots. It also reconstructs the blank ratings template and checks its digest against the issue receipt. Pass `--blank` to verify the exact file intended for reviewers. The output records whether the file was checked. This command needs no reference labels or completed ratings. Older issues without a recorded blinding key still support their original agreement workflow. Use the evaluator revision recorded by the manifest.

After the issuance receipt exists, give each authorized reviewer a separate copy of the two files under `reviewer/` and this guide. Keep the `custody/` directory and blinding key private. Record the two completed rating files separately before either reviewer sees the other's work. Use the receipt's file digests for comparison.

```bash
python -m experiments.frozen_claim_review compare \
  --packet private/study-review/reviewer/packet.json \
  --custodian private/study-review/custody/custodian.json \
  --first private/rater-a.json --second private/rater-b.json \
  --packet-sha256 RECORDED_PACKET_SHA256 --custodian-sha256 RECORDED_CUSTODIAN_SHA256 \
  --first-sha256 RECORDED_FIRST_SHA256 --second-sha256 RECORDED_SECOND_SHA256 \
  --source declared_human --out private/study-agreement.json
```

Use `synthetic_fixture` for scripted ratings. The private report links the pooled agreement to the exact study manifest and review plan. Failed and malformed slots remain in its response counts. Reviewer identity, independence, custody and provider origin need independent evidence.

The frozen comparison also reports exploratory 95% percentile intervals for claim-weighted agreement and Cohen's kappa. A draw resamples selected families with replacement, retaining every variant, study arm and claim in each drawn family. Selected families with no reviewable claim contribute empty blocks. The three comparisons use the same 2,000 draws and seed. Each statistic reports its number of defined draws. A draw without claims cannot define agreement, and constant paired judgments can make kappa undefined. Intervals remain null when fewer than two sampled families supplied claims. Small samples can yield wide or degenerate bounds. Interpret the intervals for the supplied reviewers and the reviewed sample. The registered model performance endpoints use their own evaluation.
