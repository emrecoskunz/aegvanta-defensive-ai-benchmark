"""Verify the public pilot and protocol resources against the release manifest."""

import json
from hashlib import sha256
from pathlib import Path


def verify(root):
    manifest = json.loads((root / "integrity-manifest.json").read_bytes())
    required = {
        "data/development.json",
        "data/calibration.json",
        "aegvanta_bench/prompts-v1.json",
        "aegvanta_bench/prereg-v1.json",
        "aegvanta_bench/prediction.schema.json",
        "aegvanta_bench/profiles.json",
    }
    if set(manifest["sha256"]) != required:
        raise ValueError("Incomplete manifest")
    for name, expected in manifest["sha256"].items():
        content = (root / name).read_bytes()
        if sha256(content).hexdigest() != expected:
            raise ValueError(f"Digest mismatch for {name}")
    return manifest


if __name__ == "__main__":
    record = verify(Path(__file__).resolve().parents[1])
    print(f"Verified {len(record['sha256'])} files")
