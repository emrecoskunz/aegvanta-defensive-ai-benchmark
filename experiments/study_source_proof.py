"""Verify a study's evaluator commitments against its declared local Git commit."""

import argparse
import os
import re
import subprocess
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from experiments.offline_transcripts import decode_json, read_json_bytes
from experiments.study_manifest import (
    COMPANION_SOURCES,
    GUIDES,
    PREREG_FIELDS,
    check_manifest_digest,
)


def git_object(repository, *arguments):
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository), *arguments],
        env={
            **os.environ,
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_TERMINAL_PROMPT": "0",
        },
        capture_output=True,
        timeout=20,
    )
    if result.returncode:
        raise ValueError("Required Git object is missing from the local repository")
    return result.stdout


def source_text(repository, revision, path):
    raw = git_object(repository, "cat-file", "blob", f"{revision}:{path}")
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def verify_source(repository, manifest):
    check_manifest_digest(manifest)
    if type(manifest.get("version")) is not int or manifest["version"] != 1:
        raise ValueError("Use a version 1 study manifest")
    if manifest.get("purpose") != "provider_study_preflight":
        raise ValueError("Use a provider study preflight manifest")
    revision = manifest["settings"]["evaluator_revision"]
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("An exact evaluator Git revision is required")
    if git_object(repository, "cat-file", "-t", revision).strip() != b"commit":
        raise ValueError("Evaluator revision must identify a Git commit")
    tree = git_object(repository, "rev-parse", f"{revision}^{{tree}}").decode().strip()

    entries = git_object(
        repository, "ls-tree", "-z", "--name-only", f"{revision}:aegvanta_bench"
    ).decode().split("\0")
    runtime = {
        name: source_text(repository, revision, f"aegvanta_bench/{name}")
        for name in entries
        if name.endswith((".py", ".json"))
    }
    prereg = decode_json(runtime["prereg-v1.json"])
    prompts = decode_json(runtime["prompts-v1.json"])["conditions"]
    bindings = {
        "evaluator_protocol_sha256": digest(runtime),
        "companion_source_sha256": digest({
            name: source_text(repository, revision, f"experiments/{name}")
            for name in COMPANION_SOURCES
        }),
        "preregistration_sha256": digest(prereg),
        "metrics": {name: prereg[name] for name in PREREG_FIELDS},
        "prompts_sha256": {name: digest(text) for name, text in prompts.items()},
        "review_guides_sha256": {
            name: digest(source_text(repository, revision, name))
            for name in GUIDES
        },
    }
    for name, value in bindings.items():
        if digest(manifest[name]) != digest(value):
            raise ValueError(f"{name} differs from the declared evaluator commit")

    return {
        "version": 1,
        "purpose": "study_evaluator_source_proof",
        "manifest_sha256": manifest["manifest_sha256"],
        "evaluator_revision": revision,
        "evaluator_tree": tree,
        "verified_bindings": list(bindings),
        "runtime_file_count": len(runtime),
        "companion_file_count": len(COMPANION_SOURCES),
        "review_guide_count": len(GUIDES),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        raw = read_json_bytes(args.manifest)
        result = verify_source(args.repository, decode_json(raw))
        result["manifest_file_sha256"] = sha256(raw).hexdigest()
        write_json(args.out, result)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.TimeoutExpired) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
