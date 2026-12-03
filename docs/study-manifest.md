# Provider study manifest

Build a separate manifest for each registered provider profile before final collection. The manifest brings together the public study design, exact prompt digests, endpoint definitions, evaluator code, blinded review guides, and the cutoff for each model and condition. The command rebuilds each cutoff from saved [pilot calibration artifacts](offline-transcripts.md#fit-and-verify-a-saved-calibration-cutoff). It receives only the final-data commitments and never opens the final observations, references or seed.

## Study settings

Version 4 settings bind explicit output limits, balanced handoffs and balanced distractor states before collecting responses. Version 3 binds output limits and balanced handoffs. Version 2 binds output limits and retains the original handoff wording. Use private settings and artifacts for a real study.

| Field | Value |
| --- | --- |
| `version` | `4` for the balanced handoff and distractor policies, `3` for balanced handoffs, `2` for original handoffs with output limits |
| `study_id` | Stable identifier for this study record |
| `profile` | `openai` or `anthropic` |
| `source_kind` | `synthetic_fixture` for a rehearsal or `provider_export` for declared saved provider artifacts |
| `recorded_at_utc` | Declared record time in YYYY-MM-DDTHH:MM:SSZ form |
| `evaluator_revision` | The full Git commit of the source checkout used for the preflight |
| `calibration_repeats` | Positive repeat count per model and condition, matching each capture plan |
| `output_token_caps` | One output token limit per exact registered model ID, shared by both prompt conditions and both phases |
| `handoff_policy` | Required in versions 3 and 4. Set to `balanced_handoff_v1` |
| `distractor_policy` | Required in version 4. Set to `balanced_distractor_states_v1` |
| `semantic_review_plan_sha256` | SHA-256 of the exact bytes of the privately retained review plan |
| `custody` | Object with the four lowercase SHA-256 digests described below |

The custody record contains `custodian_record_sha256` for the exact bytes of the custodian's dated record, `observations_sha256` for the exact bytes of the private observations artifact, and `references_sha256` for the exact bytes of the separate private reference artifact. `seed_commitment_sha256` uses the benchmark's `digest(seed.hex())` convention with raw seed bytes. Have the custodian supply these commitments separately for each provider. Keep originals, keys, and their access records under private custody.

The [custodian exporter](custodian-export.md) writes a commitments object with these exact keys.

Set the cap and request policies before collecting public pilot calibration responses. For version 4, generate every calibration plan with `--output-token-cap CAP --handoff-policy balanced_handoff_v1 --distractor-policy balanced_distractor_states_v1`. The manifest checks the planned values and replays each fit receipt. Main requests, scoring and blinded semantic review use the bound evidence projection. Keep earlier captures with the evaluator revision recorded in their manifest.

## Build and verify

The current OpenAI profile needs the two condition captures for its registered model. Anthropic needs both condition captures for each of its two registered models. Provide one `--calibration` triplet per arm, including its plan, normalized transcript and fit receipt. The order of the triplets does not affect the manifest.

```sh
python -m experiments.study_manifest build --settings private/openai-settings.json \
  --calibration private/standard-plan.json private/standard-transcript.json private/standard-fit.json \
  --calibration private/grounded-plan.json private/grounded-transcript.json private/grounded-fit.json \
  --out private/openai-manifest.json

python -m experiments.study_manifest verify --settings private/openai-settings.json \
  --calibration private/standard-plan.json private/standard-transcript.json private/standard-fit.json \
  --calibration private/grounded-plan.json private/grounded-transcript.json private/grounded-fit.json \
  --manifest private/openai-manifest.json
```

Verification rebuilds the manifest and prints its digest only after all fields match. Rebuild from the recorded evaluator revision. The manifest binds the actual protocol and companion source digests, while the revision and date fields are operator declarations. The preflight also detects a missing arm, a changed cutoff, an output limit mismatch or repeated provider request IDs. It stores calibration digests and cutoffs without exposing raw responses or request IDs.

Check the evaluator revision directly against local Git objects as a separate step.

```sh
python -m experiments.study_source_proof --manifest private/openai-manifest.json --out private/openai-source-proof.json
```

Use the matching evaluator tooling for each historical manifest. The command reads committed runtime files, companion sources and review guides from the exact recorded revision. It verifies the protocol, preregistered metrics, prompt and guide commitments and records the commit tree. It neither executes historical code nor fetches missing objects. The receipt complements the calibration replay. Dates, reviewer independence, data custody and execution authorization require their own evidence.

After verifying each manifest, check that the two records declare distinct study IDs and distinct commitments for the custodian record, seed, observations and references.

```sh
python -m experiments.study_manifest check-separation --openai private/openai-manifest.json --anthropic private/anthropic-manifest.json --out private/separation.json
```

The command above compares declared commitments. The designated private evaluator can also append `--observations private/openai-observations.json private/anthropic-observations.json` after independently verifying each manifest at its recorded evaluator revision. Use a different output path for this receipt. This option reads the two exact observation files, verifies their manifest-bound bytes and validates the family variants. It checks case, family and evidence IDs across the two studies and against the public development and calibration sets. Declared study exports must match their registered family allocations.

The same check compares the in-scope control and event contents across the studies and public pilot. Evidence IDs, event order and the unverified handoff are excluded. Event timestamps and validity endpoints are compared by UTC instant. The file digest still binds the original bytes. Counts refer to distinct observation contents, so planned variants with identical telemetry count once. Declared study exports with matching contents are rejected. The public rehearsal deliberately reuses development templates under fresh IDs, and its receipt reports those overlaps while leaving registered study dataset separation unverified. Receipts store file commitments and counts. They contain no per-observation fingerprints or raw evidence. This check cannot detect paraphrases or templates reused with changed telemetry.

Keep both observation files and the resulting audit under custody. This option reads neither references nor seeds. Keep it separate from prompt work and calibration. Independently verify custody, provider origin, reviewer independence, timestamps and funding in the study register. The manifest records execution authorization as false.

The designated private evaluator can use the same verified manifest for [offline scoring of saved study captures](frozen-scoring.md).
