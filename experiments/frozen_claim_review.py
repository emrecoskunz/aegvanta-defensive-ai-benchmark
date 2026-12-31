"""Issue a pooled, blinded claim review from verified frozen study captures."""

import argparse
import hmac
import re
import secrets
from hashlib import sha256

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import REVIEW_SOURCES, staged_review_directory
from aegvanta_bench.dataset import canonical, digest
from experiments.claim_review import (
    blank_ratings_bytes,
    build_claim_packet,
    comparison,
    write_packet_files,
)
from experiments.frozen_observations import evidence_for_review
from experiments.frozen_study import (
    check_captures,
    load_observations,
    study_request_observations,
)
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


def prepare_review(
    manifest, cohort, review_plan, captures, calibration, *, blinding_key=None
):
    trial, families = select_review(manifest, cohort, review_plan)
    arms = check_captures(manifest, cohort, captures, calibration)
    if blinding_key is None:
        blinding_key = secrets.token_bytes(32)
    settings = manifest["settings"]
    observations = study_request_observations(
        cohort, settings.get("handoff_policy"),
        distractor_policy=settings.get("distractor_policy"),
    )
    pool = [
        (key, row["family"], observations[key])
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
        arm_key = hmac.digest(
            blinding_key,
            canonical(("semantic-review-arm-v1", model, condition)),
            "sha256",
        )
        arm_packet, arm_counts, claims = build_claim_packet(
            pool, transcript, validated[0], trial, visible_evidence, secret=arm_key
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
    packet["items"].sort(key=lambda row: row["item"])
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
        "blinding_key": blinding_key.hex(),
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


def verify_issued_source(
    manifest,
    cohort,
    review_plan,
    captures,
    calibration,
    *,
    issued,
    issue_sha256,
    packet,
    custodian,
    blank=None,
):
    """Rebuild the source projection using the issued packet's private blinding key."""
    if sha256(issued).hexdigest() != issue_sha256:
        raise ValueError("Issue receipt differs from its recorded SHA-256")
    issue = decode_json(issued)
    object_with_fields(
        issue,
        set(BINDINGS)
        | {
            "version",
            "packet_sha256",
            "custodian_sha256",
            "blank_sha256",
            "human_independence_verified",
        },
        "review issue receipt",
    )
    packet_sha256 = sha256(packet).hexdigest()
    custodian_sha256 = sha256(custodian).hexdigest()
    if (
        type(issue["version"]) is not int
        or issue["version"] != 1
        or issue["human_independence_verified"] is not False
        or issue["packet_sha256"] != packet_sha256
        or issue["custodian_sha256"] != custodian_sha256
    ):
        raise ValueError("Packet and custody files differ from the issued review")
    custody = decode_json(custodian)
    if not isinstance(custody, dict):
        raise ValueError("Custodian file must be a JSON object")
    key = custody.get("blinding_key")
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("Custodian file lacks the issued study blinding key")
    rebuilt_packet, rebuilt_custody = prepare_review(
        manifest,
        cohort,
        review_plan,
        captures,
        calibration,
        blinding_key=bytes.fromhex(key),
    )
    if canonical(decode_json(packet)) != canonical(rebuilt_packet):
        raise ValueError("Issued packet differs from the frozen sample and captures")
    expected_blank = blank_ratings_bytes(rebuilt_packet)
    blank_sha256 = sha256(expected_blank).hexdigest()
    if issue["blank_sha256"] != blank_sha256:
        raise ValueError("Blank rating template commitment differs from the rebuilt packet")
    if blank is not None and blank != expected_blank:
        raise ValueError("Blank rating template bytes differ from the rebuilt template")
    rebuilt_custody["packet_file_sha256"] = packet_sha256
    if canonical(custody) != canonical(rebuilt_custody):
        raise ValueError("Issued custody differs from the frozen sample and captures")
    bindings = {field: custody[field] for field in BINDINGS}
    if canonical({field: issue[field] for field in BINDINGS}) != canonical(bindings):
        raise ValueError("Issue receipt does not match the frozen study and sample")
    return {
        "version": 1,
        "purpose": "verified_semantic_review_source",
        **bindings,
        "issue_receipt_sha256": issue_sha256,
        "packet_sha256": packet_sha256,
        "custodian_sha256": custodian_sha256,
        "blank_sha256": blank_sha256,
        "blank_file_checked": blank is not None,
        "trial": custody["trial"],
        "response_counts": custody["counts"],
        "claim_count": len(rebuilt_packet["items"]),
        "transcript_source": custody["transcript_source"],
        "provider_origin_verified": False,
        "human_independence_verified": False,
        "reference_files_read": False,
        "api_calls_this_command": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    issue = subcommands.add_parser("issue")
    verify = subcommands.add_parser("verify-source")
    compare = subcommands.add_parser("compare")
    for command in (issue, verify):
        for field in ("manifest", "settings", "observations", "review-plan"):
            command.add_argument(f"--{field}", required=True)
        command.add_argument(
            "--calibration",
            nargs=3,
            action="append",
            required=True,
            metavar=("PLAN", "TRANSCRIPT", "FIT"),
        )
        command.add_argument(
            "--arm",
            nargs=2,
            action="append",
            required=True,
            metavar=("PLAN", "TRANSCRIPT"),
        )
    issue.add_argument("--private-directory", required=True)
    for field in ("packet", "custodian", "out"):
        verify.add_argument(f"--{field}", required=True)
    verify.add_argument("--blank", help="Verify the exact file supplied to reviewers")
    verify.add_argument(
        "--issue-receipt", nargs=2, required=True, metavar=("FILE", "RECORDED_SHA256")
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
        if args.command in ("issue", "verify-source"):
            manifest, settings = read_json(args.manifest), read_json(args.settings)
            calibration = [
                tuple(read_json(path) for path in arm) for arm in args.calibration
            ]
            verify_manifest(manifest, settings, calibration)
            cohort = load_observations(read_json_bytes(args.observations), manifest)
            sources = (
                manifest,
                cohort,
                read_json_bytes(args.review_plan),
                (tuple(read_json(path) for path in arm) for arm in args.arm),
                calibration,
            )
            if args.command == "issue":
                issue_review(*sources, args.private_directory)
            else:
                issue_path, issue_sha256 = args.issue_receipt
                result = verify_issued_source(
                    *sources,
                    issued=read_json_bytes(issue_path),
                    issue_sha256=issue_sha256,
                    packet=read_json_bytes(args.packet),
                    custodian=read_json_bytes(args.custodian),
                    blank=read_json_bytes(args.blank) if args.blank is not None else None,
                )
                write_json(args.out, result)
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
