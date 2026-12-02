"""Generate an offline form for an issued, blinded pilot case packet."""

import argparse
import base64
import hashlib
import json
from pathlib import Path

from aegvanta_bench.annotation import (
    SUPPORT_RATINGS,
    packet_citations,
    read_issued_packet,
    staged_review_directory,
)
from aegvanta_bench.dataset import CONTROL_FIELDS, LABELS
from experiments.frozen_observations import evidence_for_review, matches
from experiments.offline_transcripts import object_with_fields


def render(packet, packet_sha256):
    packet_citations(packet)
    if not matches(r"[0-9a-f]{64}", packet_sha256):
        raise ValueError("Expected the issued packet SHA-256")
    cases = []
    for row in packet:
        object_with_fields(row, {"item", "observation"}, "blind packet item")
        if not matches(r"[0-9a-f]{16}", row["item"]):
            raise ValueError("Expected a blinded case alias")
        observation = row["observation"]
        object_with_fields(
            observation, {"control_in_scope", "evidence"}, "blind observation"
        )
        control = observation["control_in_scope"]
        if not isinstance(control, str) or control not in CONTROL_FIELDS:
            raise ValueError("Unrecognized control in blind observation")
        cases.append(
            {
                "item": row["item"],
                "control": control,
                "evidence": [
                    evidence_for_review(event, exact=True, blinded=True)
                    for event in observation["evidence"]
                ],
            }
        )

    payload = json.dumps(
        {
            "packet_sha256": packet_sha256,
            "cases": cases,
            "decisions": LABELS,
            "compromise_ratings": SUPPORT_RATINGS,
        },
        ensure_ascii=True,
        allow_nan=False,
    ).replace("<", "\\u003c")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    client = template.split('<script id="review-client">', 1)[1].split("</script>", 1)[0]
    code_hash = base64.b64encode(hashlib.sha256(client.encode("utf-8")).digest()).decode()
    return (
        template.replace("__REVIEW_SCRIPT_SHA256__", code_hash, 1)
        .replace("__REVIEW_PAYLOAD__", payload, 1)
        .encode("utf-8")
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", required=True, type=Path)
    parser.add_argument("--packet-sha256", required=True)
    parser.add_argument("--private-directory", required=True, type=Path)
    args = parser.parse_args()
    try:
        packet = read_issued_packet(args.packet, args.packet_sha256)
        content = render(packet, args.packet_sha256)
        with staged_review_directory(args.private_directory) as stage:
            (stage / "review.html").write_bytes(content)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
