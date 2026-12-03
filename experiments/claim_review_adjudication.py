"""Issue and verify a third blinded rating of disputed claims."""

import argparse
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import (
    REVIEW_SOURCES,
    SUPPORT_RATINGS,
    categorical_agreement,
    staged_review_directory,
)
from aegvanta_bench.dataset import digest
from experiments.case_review_receipt import read_locked_json
from experiments.claim_review import (
    ADJUDICATION_RATINGS,
    assigned_items,
    blank_ratings_bytes,
    ratings_for,
    write_packet_files,
)
from experiments.offline_transcripts import decode_json, read_json_bytes
from experiments.pilot_review_form import claim_payload, render

ORIGINALS = ("packet", "first", "second")
ISSUED_FILES = ("packet.json", "blank.json", "review.html")


def locked_review(inputs):
    if Path(inputs["first"][0]).samefile(inputs["second"][0]):
        raise ValueError("Supply two separate initial rating files")
    packet, first, second = (
        read_locked_json(*inputs[name], name) for name in ORIGINALS
    )
    claim_payload(packet)
    assigned = assigned_items(packet)
    first, second = ratings_for(first, assigned), ratings_for(second, assigned)
    items = [row for row in packet["items"] if first[row["item"]] != second[row["item"]]]
    return {
        "version": 1,
        "items": items,
        "observations": {
            alias: packet["observations"][alias]
            for alias in sorted({row["observation"] for row in items})
        },
    }, first, second


def issue_receipt(inputs, packet, issued):
    return {
        "version": 1,
        "original_sha256": {name: inputs[name][1] for name in ORIGINALS},
        "reviewer_file_sha256": {
            name: sha256(issued[name]).hexdigest() for name in ISSUED_FILES
        },
        "disputed_claims": len(packet["items"]),
    }


def issue(inputs, dest):
    packet, _, _ = locked_review(inputs)
    with staged_review_directory(dest) as root:
        reviewer = root / "reviewer"
        custody = root / "custody"
        reviewer.mkdir()
        custody.mkdir()
        packet_sha256 = write_packet_files(reviewer, packet)
        (reviewer / "review.html").write_bytes(
            render(packet, packet_sha256, adjudication=True)
        )
        issued = {name: (reviewer / name).read_bytes() for name in ISSUED_FILES}
        receipt = custody / "issue-receipt.json"
        write_json(receipt, issue_receipt(inputs, packet, issued))
        return sha256(receipt.read_bytes()).hexdigest()


def seal(inputs, folder, receipt_sha256, rating_file, source):
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown adjudication source")
    path, rating_sha256 = rating_file
    if any(Path(path).samefile(inputs[name][0]) for name in ("first", "second")):
        raise ValueError("Supply a separate file for the adjudicator return")
    packet, first, second = locked_review(inputs)
    original = read_locked_json(
        folder / "custody" / "issue-receipt.json", receipt_sha256, "issue receipt"
    )
    issued = {
        name: read_json_bytes(folder / "reviewer" / name) for name in ISSUED_FILES
    }
    packet_sha256 = sha256(issued["packet.json"]).hexdigest()
    if digest(original) != digest(issue_receipt(inputs, packet, issued)):
        raise ValueError("Issued reviewer files differ from the locked receipt")
    if (
        digest(decode_json(issued["packet.json"])) != digest(packet)
        or issued["blank.json"] != blank_ratings_bytes(packet)
        or issued["review.html"] != render(packet, packet_sha256, adjudication=True)
    ):
        raise ValueError("Adjudication files differ from the rebuilt disputed subset")
    third = ratings_for(
        read_locked_json(path, rating_sha256, "adjudicator return"),
        assigned_items(packet),
        allowed=ADJUDICATION_RATINGS,
    )
    outcomes = dict.fromkeys(
        ("matches_first", "matches_second", "matches_neither", "unresolved"), 0
    )
    for item, judgment in third.items():
        if judgment == "unresolved":
            outcomes["unresolved"] += 1
        elif judgment == first[item]:
            outcomes["matches_first"] += 1
        elif judgment == second[item]:
            outcomes["matches_second"] += 1
        else:
            outcomes["matches_neither"] += 1
    return {
        "version": 1,
        "purpose": "blinded_semantic_adjudication",
        "adjudication_source": source,
        "human_independence_verified": False,
        "issue_receipt_sha256": receipt_sha256,
        "adjudicator_ratings_sha256": rating_sha256,
        "original_sha256": original["original_sha256"],
        "initial_agreement": (
            categorical_agreement(
                [(first[item], second[item]) for item in first], SUPPORT_RATINGS
            )
            if first
            else None
        ),
        "disputed_claims": len(third),
        "outcomes": outcomes,
        "dispositions": [
            {"item": item, "judgment": third[item]}
            for item in (row["item"] for row in packet["items"])
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("issue")
    finish = commands.add_parser("seal")
    for command in (prepare, finish):
        for name in ORIGINALS:
            command.add_argument(
                f"--{name}", nargs=2, required=True, metavar=("FILE", "SHA256")
            )
        command.add_argument("--private-directory", required=True, type=Path)
    finish.add_argument("--issue-sha256", required=True)
    finish.add_argument(
        "--ratings", nargs=2, required=True, metavar=("FILE", "SHA256")
    )
    finish.add_argument("--source", required=True, choices=REVIEW_SOURCES)
    finish.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    inputs = {name: getattr(args, name) for name in ORIGINALS}
    try:
        if args.command == "issue":
            print(issue(inputs, args.private_directory))
        else:
            write_json(
                args.out,
                seal(
                    inputs,
                    args.private_directory,
                    args.issue_sha256,
                    args.ratings,
                    args.source,
                ),
            )
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
