# Counterbalanced development capture order

Create the two [development transcript plans](offline-transcripts.md) first. This companion prepares a serial slot order and verifies an existing journal offline. Its output has no HTTP requests or capture transport.

```sh
python -m experiments.acquisition_order plan --standard-plan runs/standard-plan.json --grounded-plan runs/grounded-plan.json --order-seed 604 --out runs/order.json
```

Record the printed canonical schedule digest before acquisition. Choose the order seed before inspecting outputs. The seed only determines ordering for the public development cases. Keep the final study seeds and profile records under separate custody.

Within each trial, both prompt conditions are consecutive for a case. All three matched variants of a family use the same first condition in that trial. Twelve families start with each condition, giving 36 case pairs per first condition per trial. Within a family the first condition alternates across trials, so an even repeat count gives the same exposure to first position. Family and variant order within a trial come from the declared seed and versioned hashing procedure. The two condition plans, their request digests and trial count are bound to the schedule.

## Journal and audit

Maintain a local journal in physical acquisition order. Its outer fields are integer `version` 1, the recorded `schedule_sha256`, and a `records` array. Each record copies the slot fields exactly and adds four fields.

| Field | Value |
| --- | --- |
| `started_at` | UTC start time in ISO 8601 ending in `Z` |
| `finished_at` | UTC terminal time in the same format |
| `status` | `response` or `failed`, as in the normalized transcript |
| `provider_request_id` | Same request ID as the normalized record, or null when none was assigned |

Retain failures in their original slots. The journal describes a serial procedure, so a later slot cannot start before the previous one finishes. Preserve the actual order even if it breaks the plan. Audit reports on-plan records and rejects deviations.

```sh
python -m experiments.acquisition_order audit --standard-plan runs/standard-plan.json --grounded-plan runs/grounded-plan.json --standard-transcript runs/standard.json --grounded-transcript runs/grounded.json --schedule runs/order.json --schedule-sha256 RECORDED_SHA256 --journal runs/order-journal.json --out runs/order-audit.json
```

The audit verifies the canonical digest against the recorded value, regenerates the slot order, checks chronological consistency and links outcomes to the normalized transcripts. Match the two plan and transcript digests with the paired analysis report. The audit records declared timing and source, whose authenticity requires independent records. Keep real capture bodies, request IDs and journal timestamps private. Any synthetic journal checks the software only. Timing, experiment costs and authorization remain separate from the schedule.
