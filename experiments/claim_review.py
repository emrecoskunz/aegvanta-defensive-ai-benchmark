"""Prepare, receive and compare blinded semantic ratings of saved claims."""

import argparse
import hmac
import json
import secrets
from datetime import timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import (
    REVIEW_SOURCES,
    SUPPORT_RATINGS,
    categorical_agreement,
    mask,
    staged_review_directory,
)
from aegvanta_bench.dataset import canonical, digest, pilot_cases
from aegvanta_bench.evidence import parse_prediction, supports
from experiments.offline_transcripts import (
    decode_json,
    object_with_fields,
    pilot_request_observations,
    read_json,
    read_json_bytes,
    validate_transcript,
    verify_plan,
)
from experiments.review_intervals import family_cluster_agreement

BINARY = ("supported", "unsupported")
ADJUDICATION_RATINGS = (*SUPPORT_RATINGS, "unresolved")


def build_claim_packet(
    cases, transcript, outcomes, trial, project=None, *, secret=None
):
    """Blind selected observations and claims from an already validated transcript."""
    if secret is None:
        secret = secrets.token_bytes(32)

    def alias(*parts):
        return hmac.new(secret, canonical(parts), sha256).hexdigest()[:24]

    observations, items, references = {}, [], {}
    counts = dict(planned=0, failed=0, invalid_prediction=0, valid_prediction=0)
    states = {
        (row["trial"], row["case_id"]): row["status"] for row in transcript["records"]
    }
    for case_id, family, observation in cases:
        counts["planned"] += 1
        slot = trial, case_id
        if states[slot] == "failed":
            counts["failed"] += 1
            continue
        try:
            prediction = parse_prediction(outcomes[slot])
        except (ValueError, TypeError, RecursionError):
            counts["invalid_prediction"] += 1
            continue
        counts["valid_prediction"] += 1
        cid = alias("case", case_id)
        refs = {
            event["id"]: "E-" + alias(cid, "evidence", event["id"])
            for event in observation["evidence"]
        }
        delta = timedelta(minutes=int(alias(cid, "time")[:6], 16))
        visible = observation if project is None else project(observation)
        blinded = mask(visible, refs, delta, partial(alias, cid))
        blinded.pop("unverified_handoff", None)
        blinded["evidence"].sort(key=lambda event: alias("order", event["id"]))
        observations[cid] = blinded
        for index, claim in enumerate(prediction["claims"]):
            item = alias("claim", cid, index)
            cited = claim["evidence_ids"]
            items.append(
                {
                    "item": item,
                    "observation": cid,
                    "predicate": claim["predicate"],
                    "citations": [
                        refs[ref] if ref in refs else "E-" + alias(cid, "missing", ref)
                        for ref in cited
                    ],
                }
            )
            references[item] = {
                "case_id": case_id,
                "family": family,
                "claim_index": index,
                "citations_resolved": all(ref in refs for ref in cited),
                "machine_supported": supports(claim, observation),
            }
    items.sort(key=lambda row: alias("order", row["item"]))
    packet = {"version": 1, "observations": observations, "items": items}
    return packet, counts, references


def prepare(plan, transcript, trial):
    verify_plan(plan)
    outcomes, _, _ = validate_transcript(plan, transcript)
    if type(trial) is not int or not 1 <= trial <= plan["repeats"]:
        raise ValueError("Trial must be in the saved plan")
    pilot = pilot_cases("development")
    observations = pilot_request_observations(
        pilot, plan.get("handoff_policy"), distractor_policy=plan.get("distractor_policy")
    )
    cases = ((case.case_id, case.family, observations[case.case_id]) for case in pilot)
    packet, counts, references = build_claim_packet(cases, transcript, outcomes, trial)
    custody = {
        "version": 1,
        "partition": plan["partition"],
        "transcript_source": plan["source_kind"],
        "provider_origin_verified": False,
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "trial": trial,
        "counts": counts,
        "references": references,
    }
    return packet, custody


def blank_ratings(packet):
    return [
        {"item": row["item"], "judgment": None, "rationale": ""}
        for row in packet["items"]
    ]


def blank_ratings_bytes(packet):
    """Reproduce the v1 template bytes written by write_packet_files."""
    return (
        json.dumps(blank_ratings(packet), indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def write_packet_files(root, packet):
    write_json(root / "packet.json", packet)
    write_json(root / "blank.json", blank_ratings(packet))
    return sha256((root / "packet.json").read_bytes()).hexdigest()


def issue(plan, transcript, trial, dest):
    packet, custody = prepare(plan, transcript, trial)
    with staged_review_directory(dest) as root:
        custody["packet_file_sha256"] = write_packet_files(root, packet)
        write_json(root / "custodian.json", custody)


def ratings_for(entries, assigned, *, allowed=SUPPORT_RATINGS):
    if not isinstance(entries, list) or len(entries) != len(assigned):
        raise ValueError("Exactly one semantic rating is required per assigned claim")
    judgments = {}
    for row in entries:
        object_with_fields(row, {"item", "judgment", "rationale"}, "semantic rating")
        item = row["item"]
        if not isinstance(item, str) or item not in assigned or item in judgments:
            raise ValueError("Unknown or duplicate semantic rating item")
        judgment, rationale = row["judgment"], row["rationale"]
        if (
            judgment not in allowed
            or not isinstance(rationale, str)
            or not rationale.strip()
        ):
            raise ValueError("Each rating requires a judgment and a nonempty rationale")
        judgments[item] = judgment
    return judgments


def assigned_items(packet):
    if (
        not isinstance(packet, dict)
        or type(packet.get("version")) is not int
        or packet["version"] != 1
    ):
        raise ValueError("Use a v1 claim review packet")
    items = packet.get("items")
    if not isinstance(items, list):
        raise ValueError("Claim review packet must contain an items list")
    assigned = {}
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("item"), str)
            or not item["item"].strip()
            or not isinstance(item.get("predicate"), str)
            or not item["predicate"].strip()
        ):
            raise ValueError("Each claim review item requires an ID and predicate")
        key = item["item"]
        if key in assigned:
            raise ValueError("Packet contains duplicate semantic review items")
        assigned[key] = item["predicate"]
    return assigned


def intake(packet_path, rating_path, packet_sha256, source):
    """Check one complete return against the issued packet without the answer key."""
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown review source")
    packet = read_json_bytes(packet_path)
    if sha256(packet).hexdigest() != packet_sha256:
        raise ValueError("Packet digest differs from the recorded digest")
    raw = read_json_bytes(rating_path)
    assigned = assigned_items(decode_json(packet))
    ratings_for(decode_json(raw), assigned)
    return {
        "version": 1,
        "purpose": "blinded_rating_intake",
        "packet_sha256": packet_sha256,
        "ratings_sha256": sha256(raw).hexdigest(),
        "ratings_source": source,
        "rated_claims": len(assigned),
        "human_independence_verified": False,
    }


def comparison(
    packet_path,
    custodian_path,
    first_path,
    second_path,
    packet_sha256,
    custody_sha256,
    source,
    *,
    partition="pilot/development",
    binding_fields=(),
    first_sha256=None,
    second_sha256=None,
    include_family_intervals=False,
):
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown review source")
    if Path(first_path).samefile(second_path):
        raise ValueError("Supply two separate rating files")
    if (first_sha256 is None) != (second_sha256 is None):
        raise ValueError("Supply both recorded rating digests together")
    contents = {
        "packet": read_json_bytes(packet_path),
        "custodian": read_json_bytes(custodian_path),
        "first": read_json_bytes(first_path),
        "second": read_json_bytes(second_path),
    }
    file_digests = {
        name: sha256(content).hexdigest() for name, content in contents.items()
    }
    if first_sha256 is not None:
        for name, expected in (("first", first_sha256), ("second", second_sha256)):
            if file_digests[name] != expected:
                raise ValueError(
                    f"{name.capitalize()} rating digest differs from intake"
                )
    if file_digests["custodian"] != custody_sha256:
        raise ValueError("Custodian digest differs from the recorded digest")
    custody = decode_json(contents["custodian"])
    if not isinstance(custody, dict):
        raise ValueError("Custodian record must be a JSON object")
    if (
        file_digests["packet"] != packet_sha256
        or packet_sha256 != custody.get("packet_file_sha256")
    ):
        raise ValueError("Packet digest differs from the recorded digest")
    packet = decode_json(contents["packet"])
    references = custody.get("references")
    if (
        type(custody.get("version")) is not int
        or custody["version"] != 1
        or custody.get("partition") != partition
    ):
        raise ValueError("Use a v1 claim review for the expected partition")
    assigned = assigned_items(packet)
    if not isinstance(references, dict) or assigned.keys() != references.keys():
        raise ValueError("Packet and custodian items do not match")
    for ref in references.values():
        if (
            not isinstance(ref, dict)
            or not isinstance(ref.get("family"), str)
            or not ref["family"].strip()
            or type(ref.get("citations_resolved")) is not bool
            or type(ref.get("machine_supported")) is not bool
        ):
            raise ValueError("Invalid custodian reference entry")
    for required in ("transcript_source", "trial", "plan_sha256", "transcript_sha256", "counts"):
        if required not in custody:
            raise ValueError(f"Custodian record missing {required}")
    if any(field not in custody for field in binding_fields):
        raise ValueError("Custodian record missing expected binding field")
    if include_family_intervals and "sampled_families" not in custody:
        raise ValueError("Custodian record missing sampled_families")
    counts = custody["counts"]
    if not isinstance(counts, dict):
        raise ValueError("Custodian counts must be a JSON object")
    first, second = [
        ratings_for(decode_json(contents[name]), assigned)
        for name in ("first", "second")
    ]
    count = len(assigned)
    result = {
        "version": 1,
        "partition": custody["partition"],
        "transcript_source": custody["transcript_source"],
        "provider_origin_verified": False,
        "ratings_source": source,
        **(
            {"rating_file_commitments_checked": True}
            if first_sha256 is not None
            else {}
        ),
        "human_independence_verified": False,
        "trial": custody["trial"],
        "plan_sha256": custody["plan_sha256"],
        "transcript_sha256": custody["transcript_sha256"],
        **{field: custody[field] for field in binding_fields},
        "file_sha256": file_digests,
        "response_counts": counts,
        "claim_count": count,
        "claim_families": len({ref["family"] for ref in references.values()}),
        "all_citations_resolve_count": sum(
            ref["citations_resolved"] for ref in references.values()
        ),
        "reviewer_agreement": None,
        "machine_comparisons": None,
        "disagreements": [],
    }
    if not count and not include_family_intervals:
        return result
    machine = {
        item: "supported" if ref["machine_supported"] else "unsupported"
        for item, ref in references.items()
    }
    human_binary = {
        name: {
            item: "supported" if rating == "supported" else "unsupported"
            for item, rating in ratings.items()
        }
        for name, ratings in (("first", first), ("second", second))
    }
    if include_family_intervals:
        result["family_cluster_agreement"] = family_cluster_agreement(
            references,
            {
                "reviewers": (
                    SUPPORT_RATINGS,
                    {item: (first[item], second[item]) for item in assigned},
                ),
                **{
                    f"machine_{name}": (
                        BINARY,
                        {item: (machine[item], ratings[item]) for item in assigned},
                    )
                    for name, ratings in human_binary.items()
                },
            },
            custody["sampled_families"],
        )
    if not count:
        return result
    result["reviewer_agreement"] = categorical_agreement(
        [(first[item], second[item]) for item in assigned], SUPPORT_RATINGS
    )
    result["machine_comparisons"] = {
        name: categorical_agreement(
            [(machine[item], ratings[item]) for item in assigned], BINARY
        )
        for name, ratings in human_binary.items()
    }
    result["disagreements"] = [
        {"item": item, "predicate": predicate}
        for item, predicate in assigned.items()
        if first[item] != second[item] or machine[item] != human_binary["first"][item]
    ]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    make = subs.add_parser("issue")
    make.add_argument("--plan", required=True)
    make.add_argument("--transcript", required=True)
    make.add_argument("--trial", type=int, required=True)
    make.add_argument("--private-directory", required=True)
    receive = subs.add_parser("intake")
    for field in ("packet", "ratings", "packet-sha256", "out"):
        receive.add_argument("--" + field, required=True)
    receive.add_argument("--source", choices=REVIEW_SOURCES, required=True)
    compare = subs.add_parser("compare")
    for field in (
        "packet",
        "custodian",
        "first",
        "second",
        "packet-sha256",
        "custodian-sha256",
        "out",
    ):
        compare.add_argument("--" + field, required=True)
    compare.add_argument("--source", choices=REVIEW_SOURCES, required=True)
    compare.add_argument("--first-sha256")
    compare.add_argument("--second-sha256")
    args = parser.parse_args()
    try:
        if args.command == "issue":
            issue(
                read_json(args.plan),
                read_json(args.transcript),
                args.trial,
                args.private_directory,
            )
        elif args.command == "intake":
            destination = Path(args.out)
            if destination.exists() and any(
                destination.samefile(path) for path in (args.packet, args.ratings)
            ):
                raise ValueError(
                    "Intake output must be separate from the packet and ratings"
                )
            write_json(
                destination,
                intake(args.packet, args.ratings, args.packet_sha256, args.source),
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
                first_sha256=args.first_sha256,
                second_sha256=args.second_sha256,
            )
            write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
