"""Issue a blinded, balanced decision-review packet from development controls."""

import argparse
import hmac
import secrets
from collections import Counter
from datetime import timedelta
from errno import ENOTEMPTY
from functools import partial
from hashlib import sha256
from itertools import product
from os.path import lexists
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import mask
from aegvanta_bench.dataset import LABELS, canonical
from experiments.evidence_join_controls import (
    AXES,
    DESIGN,
    cue_audit,
    development_observations,
    matched_cases,
)


def prepare(root):
    observations, development_hash = development_observations(root)
    templates, _ = cue_audit(observations)
    cells = list(product(AXES, LABELS))
    if not templates or len(templates) % len(cells):
        raise ValueError("The development families cannot form a balanced review")

    secret = secrets.token_bytes(32)

    def alias(*parts):
        return hmac.new(secret, canonical(parts), sha256).hexdigest()[:16]

    ordered = sorted(templates, key=lambda item: alias("sample", item[1]["id"]))
    cases = []
    for index, template in enumerate(ordered):
        axis, label = cells[index % len(cells)]
        cases.append(
            next(case for case in matched_cases(template, axis) if case.label == label)
        )

    if len({case.family for case in cases}) != len(cases):
        raise ValueError("A source family appears more than once in the review")

    packet, key = [], {}
    for case in cases:
        item = alias("item", case.family)
        refs = {
            event["id"]: "E-" + alias(item, "evidence", event["id"])
            for event in case.observation["evidence"]
        }
        offset = timedelta(minutes=int(alias(item, "time")[:6], 16))
        observation = mask(case.observation, refs, offset, partial(alias, item))
        observation.pop("unverified_handoff")
        observation["evidence"].sort(key=lambda row: alias("order", row["id"]))
        packet.append({"item": item, "observation": observation})
        key[item] = {
            "decision": case.label,
            "required_ids": sorted(refs[ref] for ref in case.required_ids),
            "available_ids": sorted(refs.values()),
            "variant": case.variant,
            "source_family": case.family,
        }
    packet.sort(key=lambda row: alias("order", row["item"]))
    blank = [
        {
            "item": row["item"],
            "decision": None,
            "evidence_ids": [],
            "rationale": "",
            "compromise_claim": None,
        }
        for row in packet
    ]
    return packet, blank, key, development_hash


def _write_review_bundle(repo, destination):
    packet, blank, key, development_hash = prepare(repo)
    destination.mkdir(parents=True, exist_ok=False)
    reviewer = destination / "reviewer"
    custody = destination / "custody"
    write_json(reviewer / "packet.json", packet)
    write_json(reviewer / "blank.json", blank)
    write_json(custody / "key.json", key)
    attribution = (repo / "data/ATTRIBUTION.md").read_bytes() + (
        b"\nThis packet contains authored matched controls derived from the public development "
        b"observations. Changed fields include policy joins, identifiers, timestamps and order.\n"
    )
    assets = {
        "packet.json": (reviewer / "packet.json").read_bytes(),
        "blank.json": (reviewer / "blank.json").read_bytes(),
        "REVIEWER-GUIDE.md": (repo / "docs/evidence-join-reviewer.md").read_bytes(),
        "ATTRIBUTION.md": attribution,
        "LICENSE-CC-BY-4.0.txt": (repo / "data/LICENSE.txt").read_bytes(),
        "LICENSE-MIT.txt": (repo / "LICENSE").read_bytes(),
    }
    archive_file = destination / "reviewer-kit.zip"
    with ZipFile(archive_file, "x", ZIP_DEFLATED) as archive:
        for name, content in assets.items():
            archive.writestr(name, content)
    counts = Counter((row["variant"], row["decision"]) for row in key.values())
    write_json(
        custody / "issuance.json",
        {
            "version": 1,
            "design": DESIGN,
            "partition": "pilot/development",
            "development_observations_sha256": development_hash,
            "items": len(packet),
            "source_families": len(key),
            "cells": {
                axis: {label: counts[axis, label] for label in LABELS} for axis in AXES
            },
            "reviewer_files_sha256": {
                name: sha256(content).hexdigest() for name, content in assets.items()
            },
            "reviewer_kit_sha256": sha256(archive_file.read_bytes()).hexdigest(),
            "custody_key_sha256": sha256(
                (custody / "key.json").read_bytes()
            ).hexdigest(),
        },
    )
    return archive_file


def issue(repo, destination):
    destination = Path(destination)
    if lexists(destination):
        raise FileExistsError(str(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".review-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "bundle"
        archive = _write_review_bundle(repo, staged)
        if lexists(destination):
            raise FileExistsError(str(destination))
        try:
            staged.rename(destination)
        except OSError as error:
            if error.errno == ENOTEMPTY:
                raise FileExistsError(str(destination)) from error
            raise
    return destination / archive.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-directory", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(issue(Path(__file__).resolve().parents[1], args.private_directory))
    except (OSError, TypeError, KeyError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
