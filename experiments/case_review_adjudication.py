"""Issue and seal a third blinded assessment of disputed development cases."""

import argparse
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import (
    REVIEW_SOURCES,
    compare,
    packet_citations,
    validate_ratings,
)
from aegvanta_bench.dataset import digest
from experiments.case_review_receipt import read_locked_json
from experiments.offline_transcripts import object_with_fields

FIELDS = ("decision", "evidence_ids", "compromise_claim")
ORIGINALS = ("packet", "first", "second")
RETURN_FIELDS = {*FIELDS, "item", "status", "rationale"}


def locked_review(inputs):
    if Path(inputs["first"][0]).samefile(inputs["second"][0]):
        raise ValueError("Supply two separate rating files")
    return tuple(read_locked_json(*inputs[name], name) for name in ORIGINALS)


def prepare(packet, first, second):
    agreement = compare(packet, first, second)
    for row in packet:
        object_with_fields(row, {"item", "observation"}, "blind packet item")
        object_with_fields(
            row["observation"], {"control_in_scope", "evidence"}, "blind observation"
        )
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


def seal(inputs, source):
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
    return {
        "version": 1,
        "review_source": source,
        "human_independence_verified": False,
        "adjudication_overwrites_original_ratings": False,
        "sha256": {name: inputs[name][1] for name in (*ORIGINALS, "kit", "returns")},
        "initial_agreement": agreement,
        "resolved_items": len(resolved),
        "unresolved_items": len(unresolved),
        "resolved_disputed_fields": comparisons,
        "changed_initially_agreed_fields": reconsiderations,
        "dispositions": dispositions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("prepare")
    finalize = commands.add_parser("seal")
    for command in (issue, finalize):
        for name in ORIGINALS:
            command.add_argument(
                f"--{name}", nargs=2, required=True, metavar=("FILE", "SHA256")
            )
        command.add_argument("--out", required=True, type=Path)
    for name in ("kit", "returns"):
        finalize.add_argument(
            f"--{name}", nargs=2, required=True, metavar=("FILE", "SHA256")
        )
    finalize.add_argument("--source", required=True, choices=REVIEW_SOURCES)
    args = parser.parse_args()
    try:
        inputs = {name: getattr(args, name) for name in ORIGINALS}
        if args.command == "prepare":
            result, _ = prepare(*locked_review(inputs))
        else:
            result = seal(
                {**inputs, "kit": args.kit, "returns": args.returns}, args.source
            )
        write_json(args.out, result)
        print(sha256(args.out.read_bytes()).hexdigest())
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
