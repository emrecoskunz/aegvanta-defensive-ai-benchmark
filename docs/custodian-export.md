# Private study artifact preparation

The custodian can prepare the two inputs expected by [offline frozen scoring](frozen-scoring.md). The observations file is suitable for the authorized acquisition process. The separate reference file contains answer labels and expected citation IDs. Keep both private and transfer only the observations needed for acquisition under the study's authorization.

## Rehearse without a private seed

The rehearsal uses public development templates with new family, case and event IDs. It exercises the registered artifact sizes without loading a final set. Repeated template structures limit its scientific interpretation.

```sh
python -m experiments.custodian_export lock \
  --profile openai --scope rehearsal --study-id openai-rehearsal \
  --recorded-at-utc RECORDED_UTC --out private/rehearsal-lock.json

python -m experiments.custodian_export export \
  --lock private/rehearsal-lock.json --lock-sha256 RECORDED_LOCK_SHA256 \
  --private-directory private/rehearsal-artifacts

python -m experiments.custodian_export verify \
  --lock private/rehearsal-lock.json --lock-sha256 RECORDED_LOCK_SHA256 \
  --private-directory private/rehearsal-artifacts \
  --commitments-sha256 RECORDED_COMMITMENTS_SHA256
```

Use the SHA-256 printed by each preceding command. Retain the exact lock and commitments digests in the custody record. The lock binds the profile, scope, declared time, evaluator and export code. The destination must be a new directory in a custodian-controlled workspace. `custody/commitments.json` is written last and marks completed export.

## Prepare a registered study under custody

Use distinct, securely generated private seed material for the two provider studies. Each seed must be at least 32 bytes. The custodian calculates the existing benchmark commitment as `aegvanta_bench.dataset.digest(seed_bytes.hex())`, then supplies only that digest as `--seed-commitment` to `lock --scope study`. Use `--seed-file` only when issuing the private study export. The renderer checks the recorded lock and the seed commitment before generating the registered families. It reads neither the public calibration captures nor provider credentials.

The exporter writes `capture/observations.json`, `custody/references.json`, `custody/custodian-record.json` and `custody/commitments.json`. The commitments object is the `custody` value in the [provider study settings](study-manifest.md). The capture directory contains no reference file. Verification checks both exact artifact bytes and their case joins without reading the seed. Independently establish authorization, custody and timestamps. The printed digests authenticate bytes against retained values. They confer no permission to acquire model responses or share study data.
