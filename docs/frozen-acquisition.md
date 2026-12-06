# Prepare and audit frozen study acquisition

Build request bodies from the committed observations and one verified [capture plan](frozen-scoring.md#plan-normalize-and-score) for every registered model and condition. The tool runs offline and accepts observations without the reference answer artifact. It supplies bodies with no transport, credentials or spending authorization.

## Prepare before observing responses

Use the `study` arguments from the frozen scoring guide, including the manifest, settings, observations and calibration triplets. This example uses both conditions of one model. Supply both plans for each other registered model.

```bash
python -m experiments.frozen_acquisition prepare "${study[@]}" \
  --plan private/standard-plan.json --plan private/grounded-plan.json \
  --order-seed 604 --private-directory private/prepared-requests
```

Keep the preparation directory private. The command writes `schedule.json`, `requests.json` and then `receipt.json`. Record the schedule digest and the exact request-file SHA-256 from the receipt before acquisition. This ordering seed controls only the schedule and is separate from the dataset seed.

The schedule stores ordered case and trial slots with model, condition and request digest. Fetch each exact adapter body from the `bodies` object in `requests.json` using the slot's `request_sha256`. Repeated slots reuse a stored body. Condition order is counterbalanced by family and trial. For multiple models the first model rotates by family and trial using a separate ranking. The two conditions of a model remain adjacent within a matched case. Changing a body or the planned ordering requires a new recorded preparation.

Starting with version 2, the schedule records the per-model output caps used for calibration. Each request digest covers the corresponding provider field. Use the [prepared request budget audit](study-budget.md#check-prepared-main-request-limits) to compare those exact bodies against the prospective limits.

Versions 3 and 4 record `balanced_handoff_v1` in the schedule. Within each cohort, the evaluator ranks families with a SHA-256 digest of the policy name and family ID, then alternates the two standard handoff texts in that order. It applies the same wording across models, conditions and repeats for each case. The registered `misleading` variant is a handoff-present condition under this policy, so a note can agree with or conflict with the evidence.

For versions 3 and 4, the verifier independently derives each family’s exact handoff assignment from the source records and checks it in the serialized OpenAI and Anthropic request bodies. It checks public pilot planning and export, frozen study preparation, and replay of the archived request file. Preserving the overall wording counts cannot compensate for a family receiving the other wording. Version 3 also checks that the rest of each observation is preserved byte for byte in canonical JSON. Valid request bodies and receipt formats are unchanged.

Version 4 also records `balanced_distractor_states_v1`. The request builder finds nonapplicable Wazuh controls with the observation rubric. Within each of two strata, families with an in-scope distractor and families with only out-of-scope distractors, it ranks the family IDs and alternates between permitting and restricting states. It applies each family's assigned state to its nonapplicable controls across all variants, repeats, prompt conditions and models. Event order, join fields, applicable control states, reference decisions and citations are preserved. Ranking uses family IDs and the recorded policy without reading the answer files. The state balance removes the generator's direct assignment of the opposite state to every distractor. Finite-cohort associations can remain. The original custody bytes stay in their committed artifacts.

For version 4, preparation and replay also check the observations embedded in both provider request formats. The checker compares each sent record with its committed counterpart and uses the runtime evidence matcher to identify applicable controls. It checks exact preservation of protected records, the permitted distractor state edit and the state assigned to each family. The `distractor_projection` section counts checked cases, changed cases and changed record occurrences once across repeats and study arms. It also gives the family state balance in each stratum. The receipt contains aggregate counts without copying event IDs, family IDs or reference decisions.

## Audit after collecting and normalizing responses

Keep a private version 1 JSON journal with `version`, `schedule_sha256` and `records`. Copy every field from each schedule slot into its corresponding journal record. Add `started_at`, `finished_at`, `status` and `provider_request_id`. Use UTC timestamps ending in `Z`. Record missing or failed outcomes and follow the normalized transcript's request identifier rules. This audit expects nonoverlapping planned slots. Keep earlier retries and outside-plan usage in the applicable private records.

```bash
python -m experiments.frozen_acquisition audit "${study[@]}" \
  --arm private/standard-plan.json private/standard-transcript.json \
  --arm private/grounded-plan.json private/grounded-transcript.json \
  --schedule private/prepared-requests/schedule.json --schedule-sha256 RECORDED_SCHEDULE_SHA256 \
  --requests private/prepared-requests/requests.json --requests-sha256 RECORDED_REQUESTS_SHA256 \
  --journal private/study-journal.json --out private/study-acquisition-audit.json
```

The audit rebuilds the order and exact adapter bodies, checks the journal against the complete normalized captures, and preserves failures. It reports count balance and digests without copying bodies, case IDs or provider request IDs. Authenticate timestamps, provider origin and authorization separately. Synthetic rehearsal remains a separate source kind.
