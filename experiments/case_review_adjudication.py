"""Issue, seal and reconcile a third blinded assessment of development cases."""

import argparse
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import (
    REVIEW_SOURCES,
    compare,
    packet_citations,
    score,
    validate_ratings,
)
from aegvanta_bench.dataset import CONTROL_FIELDS, LABELS, VARIANTS, digest
from experiments.case_review_receipt import read_locked_json, validate_key
from experiments.evidence_join_controls import AXES
from experiments.frozen_observations import evidence_for_review
from experiments.offline_transcripts import object_with_fields

FIELDS = ("decision", "evidence_ids", "compromise_claim")
ORIGINALS = ("packet", "first", "second")
SEALED_FILES = (*ORIGINALS, "kit", "returns")
MATCH_FIELDS = {
    "decision": "decision_agreement",
    "exact_citation_set": "citation_set_agreement",
    "compromise_claim": "semantic_agreement",
}
RETURN_FIELDS = {*FIELDS, "item", "status", "rationale"}


def locked_review(inputs):
    if Path(inputs["first"][0]).samefile(inputs["second"][0]):
        raise ValueError("Supply two separate rating files")
    return tuple(read_locked_json(*inputs[name], name) for name in ORIGINALS)


def prepare(packet, first, second):
    agreement = compare(packet, first, second)
    for row in packet:
        object_with_fields(row, {"item", "observation"}, "blind packet item")
        observation = row["observation"]
        object_with_fields(
            observation, {"control_in_scope", "evidence"}, "blind observation"
        )
        control = observation["control_in_scope"]
        if not isinstance(control, str) or control not in CONTROL_FIELDS:
            raise ValueError("Unrecognized control in blind observation")
        for event in observation["evidence"]:
            evidence_for_review(event, exact=True, blinded=True)
    disputed = {row["item"] for row in agreement["disagreements"]}
    items = [row for row in packet if row["item"] in disputed]
    return {
        "version": 1,
        "packet": items,
        "blank": [
            {
                "item": row["item"],
                "status": None,
                "decision": None,
                "evidence_ids": [],
                "rationale": "",
                "compromise_claim": None,
            }
            for row in items
        ],
    }, agreement


def checked_returns(available, entries):
    if not isinstance(entries, list) or len(entries) != len(available):
        raise ValueError("One adjudication per disputed item is required")
    resolved = []
    unresolved = set()
    seen = set()
    for row in entries:
        object_with_fields(row, RETURN_FIELDS, "adjudication")
        item = row["item"]
        if not isinstance(item, str) or item not in available or item in seen:
            raise ValueError("One adjudication per disputed item is required")
        seen.add(item)
        if row["status"] == "resolved":
            resolved.append(row)
        elif (
            row["status"] == "unresolved"
            and row["decision"] is None
            and row["compromise_claim"] is None
            and row["evidence_ids"] == []
            and isinstance(row["rationale"], str)
            and row["rationale"].strip()
        ):
            unresolved.add(item)
        else:
            raise ValueError(
                "Unresolved adjudications require an explanation and no assessment"
            )
    assigned = {row["item"]: available[row["item"]] for row in resolved}
    return validate_ratings(assigned, resolved), unresolved


def value(row, field):
    return set(row[field]) if field == "evidence_ids" else row[field]


def assessed_review(inputs, source):
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown review source")
    third_path = Path(inputs["returns"][0])
    if any(third_path.samefile(inputs[name][0]) for name in ("first", "second")):
        raise ValueError("Supply a separate file for the adjudicator return")
    packet, first, second = locked_review(inputs)
    expected, agreement = prepare(packet, first, second)
    kit = read_locked_json(*inputs["kit"], "adjudicator kit")
    if digest(kit) != digest(expected):
        raise ValueError("Adjudicator kit differs from the locked review disagreements")
    returns = read_locked_json(*inputs["returns"], "adjudicator return")
    available = packet_citations(kit["packet"]) if kit["packet"] else {}
    resolved, unresolved = checked_returns(available, returns)
    original = [{row["item"]: row for row in ratings} for ratings in (first, second)]
    comparisons = {
        field: dict.fromkeys(("matches_first", "matches_second", "matches_neither"), 0)
        for field in FIELDS
    }
    reconsiderations = dict.fromkeys(FIELDS, 0)
    dispositions = []
    for dispute in agreement["disagreements"]:
        item = dispute["item"]
        dispositions.append(
            {**dispute, "status": "unresolved" if item in unresolved else "resolved"}
        )
        if item not in resolved:
            continue
        for field in FIELDS:
            adjudicated = value(resolved[item], field)
            left, right = (value(ratings[item], field) for ratings in original)
            if field not in dispute["fields"]:
                reconsiderations[field] += adjudicated != left
            elif adjudicated == left:
                comparisons[field]["matches_first"] += 1
            elif adjudicated == right:
                comparisons[field]["matches_second"] += 1
            else:
                comparisons[field]["matches_neither"] += 1
    receipt = {
        "version": 1,
        "review_source": source,
        "human_independence_verified": False,
        "adjudication_overwrites_original_ratings": False,
        "sha256": {name: inputs[name][1] for name in SEALED_FILES},
        "initial_agreement": agreement,
        "resolved_items": len(resolved),
        "unresolved_items": len(unresolved),
        "resolved_disputed_fields": comparisons,
        "changed_initially_agreed_fields": reconsiderations,
        "dispositions": dispositions,
    }
    return receipt, (packet, first, second), resolved


def seal(inputs, source):
    receipt, _, _ = assessed_review(inputs, source)
    return receipt


def count_matches(rows):
    return {
        "ratings": len(rows),
        "matches": {
            name: sum(row[field] for row in rows)
            for name, field in MATCH_FIELDS.items()
        },
    }


def reconcile(inputs, source):
    computed, (packet, first, second), resolved = assessed_review(inputs, source)
    receipt = read_locked_json(*inputs["receipt"], "assessment receipt")
    if digest(receipt) != digest(computed):
        raise ValueError("Assessment receipt differs from its locked inputs")
    key = read_locked_json(*inputs["key"], "custodian key")
    validate_key(packet, key)
    variants = [row.get("variant") for row in key.values()]
    if any(not isinstance(variant, str) for variant in variants):
        raise ValueError("Custodian key must use one recognized set of packet groups")
    assigned_groups = set(variants)
    groups = next(
        (scheme for scheme in (VARIANTS, AXES) if assigned_groups <= set(scheme)),
        None,
    )
    if groups is None:
        raise ValueError("Custodian key must use one recognized set of packet groups")
    comparisons = {
        reviewer: {row["item"]: row for row in score(assigned, ratings)}
        for reviewer, assigned, ratings in (
            ("first", key, first),
            ("second", key, second),
            ("third", {item: key[item] for item in resolved}, list(resolved.values())),
        )
    }
    dispositions = {row["item"]: row["status"] for row in computed["dispositions"]}

    def summarize(items):
        third = comparisons["third"]
        return {
            "items": len(items),
            "original": {
                reviewer: count_matches([comparisons[reviewer][item] for item in items])
                for reviewer in ("first", "second")
            },
            "follow_up": {
                "disputed_items": sum(item in dispositions for item in items),
                "unresolved_items": sum(
                    dispositions.get(item) == "unresolved" for item in items
                ),
                "resolved": count_matches(
                    [third[item] for item in items if item in third]
                ),
            },
        }

    return {
        "version": 1,
        "analysis": "private_development_reference_comparison",
        "review_source": source,
        "human_independence_verified": False,
        "reference_updated": False,
        "sha256": {name: inputs[name][1] for name in (*SEALED_FILES, "receipt", "key")},
        "by_reference": {
            label: summarize(
                [item for item, row in key.items() if row["decision"] == label]
            )
            for label in LABELS
        },
        "by_packet_group_and_reference": {
            group: {
                label: summarize(
                    [
                        item
                        for item, row in key.items()
                        if row["decision"] == label and row["variant"] == group
                    ]
                )
                for label in LABELS
            }
            for group in groups
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("prepare")
    finalize = commands.add_parser("seal")
    custody = commands.add_parser("reconcile")
    for command in (issue, finalize, custody):
        for name in ORIGINALS:
            command.add_argument(
                f"--{name}", nargs=2, required=True, metavar=("FILE", "SHA256")
            )
        command.add_argument("--out", required=True, type=Path)
    for command in (finalize, custody):
        for name in ("kit", "returns"):
            command.add_argument(
                f"--{name}", nargs=2, required=True, metavar=("FILE", "SHA256")
            )
        command.add_argument("--source", required=True, choices=REVIEW_SOURCES)
    for name in ("receipt", "key"):
        custody.add_argument(
            f"--{name}", nargs=2, required=True, metavar=("FILE", "SHA256")
        )
    args = parser.parse_args()
    try:
        inputs = {name: getattr(args, name) for name in ORIGINALS}
        if args.command == "prepare":
            result, _ = prepare(*locked_review(inputs))
        elif args.command == "seal":
            result = seal(
                {name: getattr(args, name) for name in SEALED_FILES}, args.source
            )
        else:
            locked = {
                name: getattr(args, name) for name in (*SEALED_FILES, "receipt", "key")
            }
            result = reconcile(locked, args.source)
        write_json(args.out, result)
        print(sha256(args.out.read_bytes()).hexdigest())
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
