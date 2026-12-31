"""Create and score blinded, development-only review packets."""

import argparse
import hashlib
import hmac
import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta
from errno import ENOTEMPTY
from functools import partial
from os.path import lexists
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

from .dataset import LABELS, pilot_cases

SUPPORT_RATINGS = ("supported", "contradicted", "unestablished")
REVIEW_SOURCES = ("synthetic_fixture", "declared_human")


@contextmanager
def staged_review_directory(destination):
    """Publish all reviewer and custody files together in a fresh directory."""
    target = Path(destination)
    if lexists(target):
        raise FileExistsError(str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".review-", dir=target.parent) as temporary:
        stage = Path(temporary) / "bundle"
        stage.mkdir(mode=0o700)
        yield stage
        for delay in (0.05, 0.1, 0.2, 0.4, None):
            if lexists(target):
                raise FileExistsError(str(target))
            try:
                stage.rename(target)
            except OSError as error:
                if error.errno == ENOTEMPTY:
                    raise FileExistsError(str(target)) from error
                # Windows can briefly deny a move while another process opens a file.
                if delay is None or getattr(error, "winerror", None) not in (5, 32):
                    raise
                sleep(delay)
            else:
                break


def mask(value, refs, delta, identity):
    if isinstance(value, dict):
        return {k: mask(v, refs, delta, identity) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, refs, delta, identity) for v in value]
    if isinstance(value, str):
        if value in refs:
            return refs[value]
        if value.startswith(("sim-user-", "sim-host-")):
            return value[:9] + identity(value)
        if "T" in value and value.endswith("+00:00"):
            return (datetime.fromisoformat(value) + delta).isoformat()
    return value


def issue(root):
    with staged_review_directory(root) as stage:
        _write_pilot_review(stage)


def _write_pilot_review(root):
    secret = secrets.token_bytes(32)

    def alias(*parts):
        return hmac.new(secret, json.dumps(parts).encode(), hashlib.sha256).hexdigest()[
            :16
        ]

    families = {}
    for c in pilot_cases("development"):
        families.setdefault(c.family, {})[c.variant] = c
    ordered = sorted(families, key=lambda f: alias(f))
    packets, key = [], {}
    for i, family in enumerate(ordered):
        c = families[family][("complete", "missing", "misleading")[i % 3]]
        cid = alias("case", family)
        refs = {e["id"]: "E-" + alias(cid, e["id"]) for e in c.observation["evidence"]}
        delta = timedelta(minutes=int(alias(cid, "time")[:6], 16))

        obs = mask(c.observation, refs, delta, partial(alias, cid))
        # Assess the evidence rubric without the known label-correlated handoff phrase.
        obs.pop("unverified_handoff")
        obs["evidence"].sort(key=lambda e: alias(e["id"]))
        packets.append({"item": cid, "observation": obs})
        key[cid] = {
            "decision": c.label,
            "required_ids": sorted(refs[e] for e in c.required_ids),
            "variant": c.variant,
            "available_ids": sorted(refs.values()),
        }
    packets.sort(key=lambda row: alias("order", row["item"]))
    template = [
        {
            "item": p["item"],
            "decision": None,
            "evidence_ids": [],
            "rationale": "",
            "compromise_claim": None,
        }
        for p in packets
    ]
    for name, obj in (
        ("packet.json", packets),
        ("blank.json", template),
        ("custodian-key.json", key),
    ):
        (root / name).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def validate_ratings(available, entries):
    if not isinstance(entries, list) or len(entries) != len(available):
        raise ValueError("Exactly one response per assigned item is required")
    by_item = {}
    for row in entries:
        if not isinstance(row, dict) or not isinstance(row.get("item"), str):
            raise ValueError("Each rating must identify its assigned item")
        item = row["item"]
        if item not in available or item in by_item:
            raise ValueError("Exactly one response per assigned item is required")
        ids = row.get("evidence_ids")
        if (
            row.get("decision") not in LABELS
            or row.get("compromise_claim") not in SUPPORT_RATINGS
            or not isinstance(row.get("rationale"), str)
            or not row["rationale"].strip()
            or not isinstance(ids, list)
            or not ids
            or not all(isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids)
            or not set(ids) <= available[item]
        ):
            raise ValueError("Incomplete rating or nonlocal citation")
        by_item[item] = row
    return by_item


def _custodian_citations(values):
    if (
        not isinstance(values, list)
        or not values
        or not all(isinstance(value, str) and value for value in values)
    ):
        raise ValueError("Custodian citations must be a nonempty list of evidence IDs")
    citations = set(values)
    if len(citations) != len(values):
        raise ValueError("Duplicate evidence ID in the custodian key")
    return citations


def score(key, entries):
    if not isinstance(key, dict):
        raise ValueError("Custodian key must be a JSON object")
    available = {}
    for item, row in key.items():
        if not isinstance(item, str) or not item or not isinstance(row, dict):
            raise ValueError("Custodian key entry must be a JSON object")
        if row.get("decision") not in LABELS:
            raise ValueError("Invalid custodian decision")
        item_available = _custodian_citations(row.get("available_ids"))
        if not _custodian_citations(row.get("required_ids")) <= item_available:
            raise ValueError("Custodian reference cites evidence outside its item")
        available[item] = item_available
    result = []
    for item, row in validate_ratings(available, entries).items():
        gold = key[item]
        result.append(
            {
                "item": item,
                "decision_agreement": row["decision"] == gold["decision"],
                "citation_set_agreement": set(row["evidence_ids"])
                == set(gold["required_ids"]),
                "semantic_agreement": row["compromise_claim"] == "unestablished",
            }
        )
    return result


def packet_citations(packet):
    if not isinstance(packet, list) or not packet:
        raise ValueError("A nonempty review packet is required")
    available = {}
    for row in packet:
        if not isinstance(row, dict) or not isinstance(row.get("observation"), dict):
            raise ValueError("Invalid or repeated review item or evidence ID")
        events = row["observation"].get("evidence")
        if not isinstance(events, list) or not all(
            isinstance(event, dict) for event in events
        ):
            raise ValueError("Invalid or repeated review item or evidence ID")
        item = row.get("item")
        ids = [event.get("id") for event in events]
        if (
            not isinstance(item, str)
            or not item
            or item in available
            or not ids
            or not all(isinstance(ref, str) and ref for ref in ids)
            or len(ids) != len(set(ids))
        ):
            raise ValueError("Invalid or repeated review item or evidence ID")
        available[item] = set(ids)
    return available


def categorical_agreement(pairs, categories):
    matrix = {first: dict.fromkeys(categories, 0) for first in categories}
    for first, second in pairs:
        matrix[first][second] += 1
    total = len(pairs)
    observed = sum(matrix[label][label] for label in categories)
    expected_numerator = sum(
        sum(matrix[label].values()) * sum(row[label] for row in matrix.values())
        for label in categories
    )
    denominator = total**2 - expected_numerator
    return {
        "agreement_count": observed,
        "agreement_rate": observed / total,
        "cohen_kappa": (
            (total * observed - expected_numerator) / denominator
            if denominator
            else None
        ),
        "cross_tabulation": matrix,
    }


def compare(packet, first_entries, second_entries):
    """Compare two complete blinded ratings without the custodian reference."""
    available = packet_citations(packet)
    first = validate_ratings(available, first_entries)
    second = validate_ratings(available, second_entries)
    fields = ("decision", "compromise_claim")
    result = {
        field: categorical_agreement(
            [(first[item][field], second[item][field]) for item in available], labels
        )
        for field, labels in zip(fields, (LABELS, SUPPORT_RATINGS))
    }
    disagreements = []
    identical_citations = 0
    for item in available:
        differences = [
            field for field in fields if first[item][field] != second[item][field]
        ]
        if set(first[item]["evidence_ids"]) == set(second[item]["evidence_ids"]):
            identical_citations += 1
        else:
            differences.append("evidence_ids")
        if differences:
            disagreements.append({"item": item, "fields": differences})
    count = len(available)
    return {
        "item_count": count,
        **result,
        "exact_citation_set": {
            "agreement_count": identical_citations,
            "agreement_rate": identical_citations / count,
        },
        "disagreements": disagreements,
    }


def load_review_json(content):
    def unique_fields(pairs):
        obj = {}
        for field, value in pairs:
            if field in obj:
                raise ValueError("Duplicate field in review JSON")
            obj[field] = value
        return obj

    def invalid_constant(_):
        raise ValueError("Nonfinite JSON constant")

    return json.loads(
        content, object_pairs_hook=unique_fields, parse_constant=invalid_constant
    )


def read_issued_packet(packet_file, expected_digest):
    raw = Path(packet_file).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        raise ValueError("Packet digest differs from the recorded digest")
    return load_review_json(raw)


def intake(packet_file, rating_file, packet_sha256, source):
    """Check one complete case rating against the issued observations."""
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown review source")
    packet = read_issued_packet(packet_file, packet_sha256)
    raw = Path(rating_file).read_bytes()
    ratings = validate_ratings(packet_citations(packet), load_review_json(raw))
    return {
        "version": 1,
        "purpose": "blinded_case_rating_intake",
        "packet_sha256": packet_sha256,
        "ratings_sha256": hashlib.sha256(raw).hexdigest(),
        "ratings_source": source,
        "rated_items": len(ratings),
        "human_independence_verified": False,
    }


def compare_files(
    packet_file,
    first_file,
    second_file,
    expected_digest,
    source,
    *,
    first_sha256=None,
    second_sha256=None,
):
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown review source")
    if (first_sha256 is None) != (second_sha256 is None):
        raise ValueError("Supply both recorded rating digests together")
    packet = read_issued_packet(packet_file, expected_digest)
    if Path(first_file).samefile(second_file):
        raise ValueError("Supply two separate rating files")
    contents = [Path(file).read_bytes() for file in (first_file, second_file)]
    first_digest, second_digest = (
        hashlib.sha256(content).hexdigest() for content in contents
    )
    if first_sha256 is not None:
        if first_digest != first_sha256:
            raise ValueError("First rating digest differs from intake")
        if second_digest != second_sha256:
            raise ValueError("Second rating digest differs from intake")
    result = {
        "schema_version": 1,
        "review_source": source,
        "human_independence_verified": False,
        "sha256": {
            "packet": expected_digest,
            "first_rating": first_digest,
            "second_rating": second_digest,
        },
        **compare(packet, *(load_review_json(content) for content in contents)),
    }
    if first_sha256 is not None:
        result["rating_intake_digests_verified"] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="cmd", required=True)
    subs.add_parser("issue").add_argument("new_directory")
    scoring = subs.add_parser("score")
    scoring.add_argument("key")
    scoring.add_argument("ratings")
    arrival = subs.add_parser("intake")
    arrival.add_argument("packet", type=Path)
    arrival.add_argument("ratings", type=Path)
    arrival.add_argument("--out", type=Path, required=True)
    agreement = subs.add_parser("compare")
    agreement.add_argument("packet")
    agreement.add_argument("first_rating")
    agreement.add_argument("second_rating")
    agreement.add_argument("--first-sha256")
    agreement.add_argument("--second-sha256")
    for command in (arrival, agreement):
        command.add_argument("--packet-sha256", required=True)
        command.add_argument("--source", choices=REVIEW_SOURCES, required=True)
    args = parser.parse_args()
    try:
        if args.cmd == "issue":
            issue(args.new_directory)
            return
        if args.cmd == "score":
            result = score(
                load_review_json(Path(args.key).read_bytes()),
                load_review_json(Path(args.ratings).read_bytes()),
            )
        elif args.cmd == "intake":
            from .__main__ import write_json

            if args.out.exists() and any(
                args.out.samefile(path) for path in (args.packet, args.ratings)
            ):
                raise ValueError(
                    "Intake output must be separate from the packet and ratings"
                )
            write_json(
                args.out, intake(args.packet, args.ratings, args.packet_sha256, args.source)
            )
            return
        else:
            result = compare_files(
                args.packet,
                args.first_rating,
                args.second_rating,
                args.packet_sha256,
                args.source,
                first_sha256=args.first_sha256,
                second_sha256=args.second_sha256,
            )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
