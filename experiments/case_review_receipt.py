"""Score locked development case reviews against the originally issued key."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.annotation import REVIEW_SOURCES, compare, packet_citations, score
from aegvanta_bench.dataset import LABELS
from experiments.offline_transcripts import decode_json, read_json_bytes

ARTIFACTS = ("packet", "key", "first", "second")


def read_locked_json(path, expected, name):
    raw = read_json_bytes(path)
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"{name.capitalize()} digest differs from the recorded digest")
    return decode_json(raw)


def citation_set(values):
    if not isinstance(values, list) or not values or not all(
        isinstance(value, str) and value for value in values
    ):
        raise ValueError("Custodian citations must be a nonempty list of evidence IDs")
    citations = set(values)
    if len(citations) != len(values):
        raise ValueError("Duplicate evidence ID in the custodian key")
    return citations


def validate_key(packet, key):
    available = packet_citations(packet)
    if not isinstance(key, dict) or key.keys() != available.keys():
        raise ValueError("Custodian items differ from the issued packet")
    for item, references in available.items():
        row = key[item]
        if not isinstance(row, dict) or row.get("decision") not in LABELS:
            raise ValueError("Invalid custodian decision")
        if citation_set(row.get("available_ids")) != references:
            raise ValueError("Custodian evidence differs from the issued packet")
        if not citation_set(row.get("required_ids")) <= references:
            raise ValueError("Custodian reference cites evidence outside its item")


def review_receipt(paths, locked_digests, source):
    if source not in REVIEW_SOURCES:
        raise ValueError("Unknown review source")
    if Path(paths["first"]).samefile(paths["second"]):
        raise ValueError("Supply two separate rating files")
    documents = {
        name: read_locked_json(paths[name], locked_digests[name], name)
        for name in ARTIFACTS
    }
    packet, key = documents["packet"], documents["key"]
    validate_key(packet, key)
    first, second = documents["first"], documents["second"]
    return {
        "schema_version": 1,
        "review_source": source,
        "human_independence_verified": False,
        "sha256": {name: locked_digests[name] for name in ARTIFACTS},
        "agreement": compare(packet, first, second),
        "reference_comparisons": {
            "first": score(key, first),
            "second": score(key, second),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ARTIFACTS:
        parser.add_argument(name, type=Path)
        parser.add_argument(f"--{name}-sha256", required=True)
    parser.add_argument("--source", choices=REVIEW_SOURCES, required=True)
    args = vars(parser.parse_args())
    paths = {name: args[name] for name in ARTIFACTS}
    digests = {name: args[f"{name}_sha256"] for name in ARTIFACTS}
    try:
        result = review_receipt(paths, digests, args["source"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
