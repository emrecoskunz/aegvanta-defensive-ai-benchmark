"""Check the public pilot export contract independently of its file digests."""

import json
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.integrity import verify

PARTITIONS = {"development": 72, "calibration": 18}


def decode_release_json(raw):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return fields

    def reject_constant(_):
        raise ValueError("Nonfinite JSON constant")

    return json.loads(raw, object_pairs_hook=unique_fields, parse_constant=reject_constant)


def case_ids(document, partition):
    if (
        not isinstance(document, dict)
        or set(document) != {"profile", "partition", "cases"}
        or document["profile"] != "pilot"
        or document["partition"] != partition
    ):
        raise ValueError("Unexpected public pilot dataset fields")
    cases = document["cases"]
    if not isinstance(cases, list) or len(cases) != PARTITIONS[partition]:
        raise ValueError("Unexpected public pilot case count")
    seen = set()
    for row in cases:
        if not isinstance(row, dict) or set(row) != {"case_id", "observation"}:
            raise ValueError("Unexpected pilot case fields")
        observation = row["observation"]
        if not isinstance(observation, dict) or set(observation) != {
            "control_in_scope", "evidence", "unverified_handoff"
        }:
            raise ValueError("Unexpected pilot observation fields")
        identifier = row["case_id"]
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Invalid pilot case ID")
        if identifier in seen:
            raise ValueError("Duplicate pilot case ID")
        seen.add(identifier)
    return seen


def verify_public_pilot(root):
    manifest = decode_release_json((root / "integrity-manifest.json").read_bytes())
    if manifest != verify(root):
        raise ValueError("Integrity manifest changed during verification")
    count = manifest.get("study_observations_in_release")
    if type(count) is not int or count != 0:
        raise ValueError("Unexpected release study observation count")
    seen = set()
    for partition in PARTITIONS:
        name = f"data/{partition}.json"
        raw = (root / name).read_bytes()
        if sha256(raw).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"Digest mismatch for {name}")
        identifiers = case_ids(decode_release_json(raw), partition)
        if seen.intersection(identifiers):
            raise ValueError("Duplicate pilot case ID across partitions")
        seen.update(identifiers)
    return manifest


if __name__ == "__main__":
    verify_public_pilot(Path(__file__).resolve().parents[1])
    print("Verified the public pilot export contract")
