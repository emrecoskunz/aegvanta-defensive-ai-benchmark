"""Check the public pilot export contract independently of its file digests."""

import json
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.integrity import verify

PARTITIONS = {"development": 72, "calibration": 18}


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
    manifest = verify(root)
    count = manifest.get("study_observations_in_release")
    if type(count) is not int or count != 0:
        raise ValueError("Unexpected release study observation count")
    seen = set()
    for partition in PARTITIONS:
        name = f"data/{partition}.json"
        raw = (root / name).read_bytes()
        if sha256(raw).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"Digest mismatch for {name}")
        identifiers = case_ids(json.loads(raw), partition)
        if seen.intersection(identifiers):
            raise ValueError("Duplicate pilot case ID across partitions")
        seen.update(identifiers)
    return manifest


if __name__ == "__main__":
    verify_public_pilot(Path(__file__).resolve().parents[1])
    print("Verified the public pilot export contract")
