"""Issue a pooled, blinded claim review from verified frozen study captures."""

import argparse
import secrets
from hashlib import sha256

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import REVIEW_SOURCES, staged_review_directory
from aegvanta_bench.dataset import digest
from experiments.claim_review import build_claim_packet, comparison, write_packet_files
from experiments.frozen_observations import evidence_for_review
from experiments.frozen_study import check_captures, load_observations
from experiments.offline_transcripts import (
    decode_json,
    object_with_fields,
    read_json,
    read_json_bytes,
)
from experiments.study_manifest import verify_manifest

PARTITION = "study/blinded_semantic_review"
BINDINGS = ("study_manifest_sha256", "review_plan_sha256", "sampled_families")


def visible_evidence(observation):
    """Project only the typed fields required by the human rubric before blinding."""
    return {
        "control_in_scope": observation["control_in_scope"],
        "evidence": [evidence_for_review(event) for event in observation["evidence"]],
    }


def validate_review_plan(plan, repeats, family_count):
    object_with_fields(
        plan, {"version", "trial", "families", "sampling_seed"}, "review plan"
    )
    if any(type(value) is not int for value in plan.values()) or plan["version"] != 1:
        raise ValueError("Review plan requires version 1 and integer selection fields")
    if (
        not 1 <= plan["trial"] <= repeats
        or not 1 <= plan["families"] <= family_count
        or plan["sampling_seed"] < 0
    ):
        raise ValueError(
            "Review plan trial, family count or sampling seed is out of range"
        )


def select_review(manifest, cohort, raw):
    commitment = manifest["settings"]["semantic_review_plan_sha256"]
    if sha256(raw).hexdigest() != commitment:
        raise ValueError("Review plan bytes differ from the frozen commitment")
    plan = decode_json(raw.decode("utf-8"))
    families = {row["family"] for row in cohort.values()}
    validate_review_plan(plan, manifest["design"]["repeats"], len(families))
    selected = sorted(
        families,
        key=lambda family: (
            digest("semantic-review-v1", plan["sampling_seed"], family),
            family,
        ),
    )[: plan["families"]]
    return plan["trial"], set(selected)


def prepare_review(manifest, cohort, review_plan, captures, calibration):
    trial, families = select_review(manifest, cohort, review_plan)
    arms = check_captures(manifest, cohort, captures, calibration)
    pool = [
        (key, row["family"], row["observation"])
        for key, row in sorted(cohort.items())
        if row["family"] in families
    ]
    packet = {"version": 1, "observations": {}, "items": []}
    references = {}
    counts = dict(planned=0, failed=0, invalid_prediction=0, valid_prediction=0)
    private_arms = []
    for index, ((model, condition), (plan, transcript, validated)) in enumerate(
        sorted(arms.items())
    ):
        arm_packet, arm_counts, claims = build_claim_packet(
            pool, transcript, validated[0], trial, visible_evidence
        )
        if (
            packet["observations"].keys() & arm_packet["observations"].keys()
            or references.keys() & claims.keys()
        ):
            raise ValueError("Review alias collision")
        packet["observations"].update(arm_packet["observations"])
        packet["items"].extend(arm_packet["items"])
        references.update({key: {**ref, "arm": index} for key, ref in claims.items()})
        for key, value in arm_counts.items():
            counts[key] += value
        private_arms.append(
            {
                "model": model,
                "condition": condition,
                "arm": index,
                "counts": arm_counts,
                "plan_sha256": digest(plan),
                "transcript_sha256": digest(transcript),
            }
        )
    secrets.SystemRandom().shuffle(packet["items"])
    custody = {
        "version": 1,
        "partition": PARTITION,
        "transcript_source": manifest["settings"]["source_kind"],
        "provider_origin_verified": False,
        "study_manifest_sha256": manifest["manifest_sha256"],
        "review_plan_sha256": sha256(review_plan).hexdigest(),
        "sampled_families": len(families),
        "trial": trial,
        "plan_sha256": digest([arm["plan_sha256"] for arm in private_arms]),
        "transcript_sha256": digest([arm["transcript_sha256"] for arm in private_arms]),
        "counts": counts,
        "arms": private_arms,
        "references": references,
    }
    return packet, custody


def issue_review(manifest, cohort, review_plan, captures, calibration, dest):
    packet, custody = prepare_review(
        manifest, cohort, review_plan, captures, calibration
    )
    with staged_review_directory(dest) as directory:
        _write_study_review(directory, packet, custody)


def _write_study_review(directory, packet, custody):
    reviewer = directory / "reviewer"
    private = directory / "custody"
    reviewer.mkdir()
    private.mkdir()
    custody["packet_file_sha256"] = write_packet_files(reviewer, packet)
    key = private / "custodian.json"
    write_json(key, custody)
    write_json(
        private / "issue-receipt.json",
        {
            "version": 1,
            **{field: custody[field] for field in BINDINGS},
            "packet_sha256": custody["packet_file_sha256"],
            "blank_sha256": sha256((reviewer / "blank.json").read_bytes()).hexdigest(),
            "custodian_sha256": sha256(key.read_bytes()).hexdigest(),
            "human_independence_verified": False,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    issue = subcommands.add_parser("issue")
    compare = subcommands.add_parser("compare")
    for field in (
        "manifest",
        "settings",
        "observations",
        "review-plan",
        "private-directory",
    ):
        issue.add_argument(f"--{field}", required=True)
    issue.add_argument(
        "--calibration",
        nargs=3,
        action="append",
        required=True,
        metavar=("PLAN", "TRANSCRIPT", "FIT"),
    )
    issue.add_argument(
        "--arm", nargs=2, action="append", required=True, metavar=("PLAN", "TRANSCRIPT")
    )
    for field in (
        "packet",
        "custodian",
        "first",
        "second",
        "packet-sha256",
        "custodian-sha256",
        "out",
    ):
        compare.add_argument(f"--{field}", required=True)
    compare.add_argument("--source", choices=REVIEW_SOURCES, required=True)
    compare.add_argument("--first-sha256")
    compare.add_argument("--second-sha256")
    args = parser.parse_args()
    try:
        if args.command == "issue":
            manifest, settings = read_json(args.manifest), read_json(args.settings)
            calibration = [
                tuple(read_json(path) for path in arm) for arm in args.calibration
            ]
            verify_manifest(manifest, settings, calibration)
            cohort = load_observations(read_json_bytes(args.observations), manifest)
            issue_review(
                manifest,
                cohort,
                read_json_bytes(args.review_plan),
                (tuple(read_json(path) for path in arm) for arm in args.arm),
                calibration,
                args.private_directory,
            )
        else:
            result = comparison(
                args.packet,
                args.custodian,
                args.first,
                args.second,
                args.packet_sha256,
                args.custodian_sha256,
                args.source,
                partition=PARTITION,
                binding_fields=BINDINGS,
                first_sha256=args.first_sha256,
                second_sha256=args.second_sha256,
                include_family_intervals=True,
            )
            write_json(args.out, result)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        OSError,
        RecursionError,
    ) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
