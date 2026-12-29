"""Create separate observation and reference artifacts under private custody."""

import argparse
import re
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from itertools import product
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import (
    CONFIG,
    VARIANTS,
    Case,
    allocation,
    canonical,
    digest,
    pilot_cases,
    render,
)
from aegvanta_bench.run import protocol_hash, read_seed
from experiments.frozen_study import join_references, load_observations
from experiments.offline_transcripts import decode_json, read_json_bytes

SCOPES = ("study", "rehearsal")


def byte_digest(raw):
    return sha256(raw).hexdigest()


def generation_lock(profile, scope, study_id, recorded_at_utc, seed_commitment=None):
    if profile not in CONFIG["experiments"] or scope not in SCOPES:
        raise ValueError("Unknown profile or export scope")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", study_id):
        raise ValueError("Invalid study ID")
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", recorded_at_utc):
        raise ValueError("Use a declared UTC timestamp in YYYY-MM-DDTHH:MM:SSZ form")
    datetime.fromisoformat(recorded_at_utc.removesuffix("Z") + "+00:00")
    if scope == "study":
        if not isinstance(seed_commitment, str) or not re.fullmatch(
            r"[0-9a-f]{64}", seed_commitment
        ):
            raise ValueError(
                "A study lock requires a lowercase SHA-256 seed commitment"
            )
    else:
        if seed_commitment is not None:
            raise ValueError("Rehearsals use a public fixture commitment")
        seed_commitment = digest("custodian-rehearsal-v1", profile)
    return {
        "version": 1,
        "profile": profile,
        "scope": scope,
        "study_id": study_id,
        "recorded_at_utc": recorded_at_utc,
        "seed_commitment_sha256": seed_commitment,
        "families": CONFIG["experiments"][profile]["held_out"],
        "variants": VARIANTS,
        "evaluator_protocol_sha256": protocol_hash(),
        "exporter_source_sha256": digest(Path(__file__).read_text(encoding="utf-8")),
    }


def load_lock(raw, expected_sha256):
    if byte_digest(raw) != expected_sha256:
        raise ValueError(
            "Generation lock bytes differ from the separately recorded SHA-256"
        )
    lock = decode_json(raw.decode("utf-8"))
    if not isinstance(lock, dict):
        raise ValueError("Generation lock must be a JSON object")
    required = {"profile", "scope", "study_id", "recorded_at_utc"}
    if not required <= lock.keys():
        raise ValueError("Generation lock is missing required fields")
    expected = generation_lock(
        lock["profile"],
        lock["scope"],
        lock["study_id"],
        lock["recorded_at_utc"],
        lock.get("seed_commitment_sha256") if lock["scope"] == "study" else None,
    )
    if digest(lock) != digest(expected):
        raise ValueError("Generation lock differs from the current evaluator or design")
    return lock


def rehearsal_cases(profile, count):
    groups = defaultdict(list)
    for case in pilot_cases("development"):
        groups[case.family].append(case)
    templates = tuple(groups.values())
    for index in range(count):
        family = "F-" + digest("custodian-rehearsal-v1", profile, index)[:16]
        for case in templates[index % len(templates)]:
            mapping = {
                row["id"]: "E-" + digest(family, row["id"])[:16]
                for row in case.observation["evidence"]
            }
            observation = {
                **case.observation,
                "evidence": [
                    {**row, "id": mapping[row["id"]]}
                    for row in case.observation["evidence"]
                ],
            }
            yield Case(
                family,
                case.variant,
                "C-" + digest(family, case.variant)[:20],
                observation,
                case.label,
                tuple(mapping[ref] for ref in case.required_ids),
            )


def export_cases(lock, seed_file):
    profile = lock["profile"]
    if lock["scope"] == "rehearsal":
        if seed_file is not None:
            raise ValueError("Rehearsal export accepts no seed file")
        return list(rehearsal_cases(profile, lock["families"]))
    if seed_file is None:
        raise ValueError("Study export requires the custodian's private seed file")
    seed = read_seed(seed_file)
    if digest(seed) != lock["seed_commitment_sha256"]:
        raise ValueError("Private seed does not match the generation lock")
    return [
        render(family, variant, seed)
        for family, variant in product(allocation()[profile], VARIANTS)
    ]


def encode_cases(profile, cases):
    ordered = sorted(cases, key=lambda case: case.case_id)
    observations = [
        {
            "case_id": c.case_id,
            "family": c.family,
            "variant": c.variant,
            "observation": c.observation,
        }
        for c in ordered
    ]
    references = [
        {"case_id": c.case_id, "label": c.label, "required_ids": c.required_ids}
        for c in ordered
    ]
    return tuple(
        canonical({"version": 1, "profile": profile, "cases": items}) + b"\n"
        for items in (observations, references)
    )


def custodian_record(lock, lock_sha256, observations, references):
    commitments = {
        "observations_sha256": byte_digest(observations),
        "references_sha256": byte_digest(references),
        "seed_commitment_sha256": lock["seed_commitment_sha256"],
    }
    receipt = {
        "version": 1,
        "scope": lock["scope"],
        "profile": lock["profile"],
        "study_id": lock["study_id"],
        "generation_lock_sha256": lock_sha256,
        "recorded_at_utc": lock["recorded_at_utc"],
        "evaluator_protocol_sha256": lock["evaluator_protocol_sha256"],
        "exporter_source_sha256": lock["exporter_source_sha256"],
        "families": lock["families"],
        "cases": lock["families"] * len(VARIANTS),
        **commitments,
    }
    manifest_context = {
        "settings": {
            "profile": lock["profile"],
            "custody": commitments,
            "source_kind": "provider_export"
            if lock["scope"] == "study"
            else "synthetic_fixture",
        },
        "design": {"variants": VARIANTS},
    }
    cohort = load_observations(observations, manifest_context)
    cases = join_references(cohort, references, manifest_context)
    if len(cases) != receipt["cases"]:
        raise ValueError("Export does not match its registered case count")
    return receipt, commitments


def export(lock, lock_sha256, seed_file, destination):
    observations, references = encode_cases(
        lock["profile"], export_cases(lock, seed_file)
    )
    receipt, commitments = custodian_record(lock, lock_sha256, observations, references)
    root = Path(destination)
    root.mkdir(mode=0o700, exist_ok=False)
    capture, custody = root / "capture", root / "custody"
    capture.mkdir(mode=0o700)
    custody.mkdir(mode=0o700)
    for path, data in (
        (capture / "observations.json", observations),
        (custody / "references.json", references),
    ):
        with path.open("xb") as output:
            output.write(data)
    record_path = custody / "custodian-record.json"
    write_json(record_path, receipt)
    completed = custody / "commitments.json"
    write_json(
        completed,
        {
            **commitments,
            "custodian_record_sha256": byte_digest(record_path.read_bytes()),
        },
    )
    return byte_digest(completed.read_bytes())


def verify_export(lock, lock_sha256, directory, commitments_sha256):
    root = Path(directory)
    supplied = read_json_bytes(root / "custody" / "commitments.json")
    if byte_digest(supplied) != commitments_sha256:
        raise ValueError(
            "Custody commitments differ from the separately recorded SHA-256"
        )
    stored = decode_json(supplied)
    record = read_json_bytes(root / "custody" / "custodian-record.json")
    observations = read_json_bytes(root / "capture" / "observations.json")
    references = read_json_bytes(root / "custody" / "references.json")
    expected, commitments = custodian_record(
        lock, lock_sha256, observations, references
    )
    if {
        **commitments,
        "custodian_record_sha256": byte_digest(record),
    } != stored or digest(decode_json(record)) != digest(expected):
        raise ValueError("Custody artifacts differ from their verified commitments")
    return commitments_sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lock = commands.add_parser("lock")
    lock.add_argument("--profile", choices=CONFIG["experiments"], required=True)
    lock.add_argument("--scope", choices=SCOPES, required=True)
    lock.add_argument("--study-id", required=True)
    lock.add_argument("--recorded-at-utc", required=True)
    lock.add_argument("--seed-commitment")
    lock.add_argument("--out", required=True)
    emit, verify = commands.add_parser("export"), commands.add_parser("verify")
    for command in (emit, verify):
        for field in ("lock", "lock-sha256", "private-directory"):
            command.add_argument(f"--{field}", required=True)
    emit.add_argument("--seed-file")
    verify.add_argument("--commitments-sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "lock":
            write_json(
                args.out,
                generation_lock(
                    args.profile,
                    args.scope,
                    args.study_id,
                    args.recorded_at_utc,
                    args.seed_commitment,
                ),
            )
            print(byte_digest(read_json_bytes(args.out)))
            return
        locked = load_lock(read_json_bytes(args.lock), args.lock_sha256)
        if args.command == "export":
            print(
                export(locked, args.lock_sha256, args.seed_file, args.private_directory)
            )
        else:
            print(
                verify_export(
                    locked,
                    args.lock_sha256,
                    args.private_directory,
                    args.commitments_sha256,
                )
            )
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        RecursionError,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
