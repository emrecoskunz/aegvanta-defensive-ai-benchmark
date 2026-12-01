"""Issue a pooled, blinded claim review from verified frozen study captures."""

import argparse
import re
import secrets
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import REVIEW_SOURCES
from aegvanta_bench.dataset import CONTROL_FIELDS, LOGONS, digest
from experiments.claim_review import build_claim_packet, comparison, write_packet_files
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


def normalized_time(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Review evidence timestamp is invalid") from None
    if moment.utcoffset() is None:
        raise ValueError("Review evidence timestamps must include an offset")
    return moment.astimezone(timezone.utc).isoformat()


def check_principals(actor, host, logon):
    if (
        not re.fullmatch(r"sim-user-[0-9a-f]{8}(?:-alt)?", actor)
        or not re.fullmatch(r"sim-host-[0-9a-f]{8}(?:-alt)?", host)
        or type(logon) is not int
        or logon not in LOGONS
    ):
        raise ValueError(
            "Review evidence must use the benchmark's synthetic principals"
        )


def visible_evidence(observation):
    """Project only the typed fields required by the human rubric before blinding."""
    visible = []
    for event in observation["evidence"]:
        public = {
            "id": event["id"],
            "source": event["source"],
            "timestamp": normalized_time(event["timestamp"]),
        }
        if event["source"] == "windows":
            system, event_data = event["win"]["system"], event["win"]["eventdata"]
            actor, host, logon = (
                event_data["targetUserName"],
                system["computer"],
                event_data["logonType"],
            )
            check_principals(actor, host, logon)
            event_id = system["eventID"]
            if type(event_id) is not int or event_id not in (4624, 4625):
                raise ValueError("Unrecognized Windows evidence event")
            public["win"] = {
                "system": {"eventID": event_id, "computer": host},
                "eventdata": {"targetUserName": actor, "logonType": logon},
            }
        else:
            data = event["data"]
            actor, host, logon = (data[key] for key in ("actor", "host", "logon_type"))
            check_principals(actor, host, logon)
            control = data["control"]
            if not isinstance(control, str) or control not in CONTROL_FIELDS:
                raise ValueError("Unrecognized control evidence type")
            name, yes, no = CONTROL_FIELDS[control]
            state = data[name]
            if state not in (yes, no):
                raise ValueError("Unrecognized control evidence state")
            public["data"] = {
                "actor": actor,
                "host": host,
                "logon_type": logon,
                "control": control,
                "valid_from": normalized_time(data["valid_from"]),
                "valid_until": normalized_time(data["valid_until"]),
                name: state,
            }
        visible.append(public)
    return {"control_in_scope": observation["control_in_scope"], "evidence": visible}


def select_review(manifest, cohort, raw):
    commitment = manifest["settings"]["semantic_review_plan_sha256"]
    if sha256(raw).hexdigest() != commitment:
        raise ValueError("Review plan bytes differ from the frozen commitment")
    plan = decode_json(raw.decode("utf-8"))
    object_with_fields(
        plan, {"version", "trial", "families", "sampling_seed"}, "review plan"
    )
    if any(type(value) is not int for value in plan.values()) or plan["version"] != 1:
        raise ValueError("Review plan requires version 1 and integer selection fields")
    families = {row["family"] for row in cohort.values()}
    if (
        not 1 <= plan["trial"] <= manifest["design"]["repeats"]
        or not 1 <= plan["families"] <= len(families)
        or plan["sampling_seed"] < 0
    ):
        raise ValueError(
            "Review plan trial, family count or sampling seed is out of range"
        )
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
    directory = Path(dest)
    directory.mkdir(parents=True, exist_ok=False)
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
