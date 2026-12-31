"""Generate an offline form for an issued blinded case or claim packet."""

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
from aegvanta_bench.evidence import PREDICATES
from experiments.claim_review import ADJUDICATION_RATINGS
from experiments.frozen_observations import evidence_for_review, matches
from experiments.offline_transcripts import object_with_fields


def projected_observation(observation, *, claim=False):
    object_with_fields(
        observation, {"control_in_scope", "evidence"}, "blind observation"
    )
    control = observation["control_in_scope"]
    events = observation["evidence"]
    if not isinstance(control, str) or control not in CONTROL_FIELDS:
        raise ValueError("Unrecognized control in blind observation")
    if not isinstance(events, list) or not events:
        raise ValueError("A blinded observation requires evidence")
    projected = []
    for event in events:
        if (
            claim
            and isinstance(event, dict)
            and event.get("source") == "wazuh"
            and set(event) == {"id", "source", "timestamp", "data"}
        ):
            # Frozen claim packets already omit these two envelope fields.
            if not isinstance(event["data"], dict) or "host" not in event["data"]:
                raise ValueError("Invalid Wazuh evidence data fields")
            event = {
                **event,
                "decoder": {"name": "synthetic-policy"},
                "agent": {"name": event["data"]["host"]},
            }
        projected.append(
            evidence_for_review(
                event, exact=True, blinded=True, alias_width=24 if claim else 16
            )
        )
    if len({event["id"] for event in projected}) != len(projected):
        raise ValueError("Duplicate event IDs in blinded observation")
    return {"control": control, "evidence": projected}


def case_payload(packet):
    packet_citations(packet)
    cases = []
    for row in packet:
        object_with_fields(row, {"item", "observation"}, "blind packet item")
        if not matches(r"[0-9a-f]{16}", row["item"]):
            raise ValueError("Expected a blinded case alias")
        cases.append(
            {"item": row["item"], **projected_observation(row["observation"])}
        )
    return {"cases": cases, "decisions": LABELS, "compromise_ratings": SUPPORT_RATINGS}


def claim_payload(packet):
    object_with_fields(
        packet, {"version", "observations", "items"}, "claim review packet"
    )
    if (
        type(packet["version"]) is not int
        or packet["version"] != 1
        or not isinstance(packet["observations"], dict)
        or not isinstance(packet["items"], list)
    ):
        raise ValueError("Expected a version 1 claim review packet")
    observations = {}
    for alias, observation in packet["observations"].items():
        if not matches(r"[0-9a-f]{24}", alias):
            raise ValueError("Expected a blinded claim observation alias")
        observations[alias] = projected_observation(observation, claim=True)
    item_aliases = set()
    referenced = set()
    for row in packet["items"]:
        object_with_fields(
            row, {"item", "observation", "predicate", "citations"}, "claim item"
        )
        item, observation, predicate, citations = (
            row[name] for name in ("item", "observation", "predicate", "citations")
        )
        if (
            not matches(r"[0-9a-f]{24}", item)
            or item in item_aliases
            or not matches(r"[0-9a-f]{24}", observation)
            or observation not in observations
            or predicate not in PREDICATES
            or not isinstance(citations, list)
            or not 1 <= len(citations) <= 4
            or not all(matches(r"E-[0-9a-f]{24}", alias) for alias in citations)
            or len(citations) != len(set(citations))
        ):
            raise ValueError("Invalid blinded claim item or citation alias")
        item_aliases.add(item)
        referenced.add(observation)
    if referenced != observations.keys():
        raise ValueError("Claim observations must be referenced by the issued claims")
    return {
        "observations": observations,
        "items": packet["items"],
        "claim_ratings": SUPPORT_RATINGS,
    }


def render(packet, packet_sha256, *, adjudication=False):
    if not matches(r"[0-9a-f]{64}", packet_sha256):
        raise ValueError("Expected the issued packet SHA-256")
    content = claim_payload(packet) if isinstance(packet, dict) else case_payload(packet)
    if adjudication:
        if "claim_ratings" not in content:
            raise ValueError("An adjudication form requires a claim packet")
        content["claim_ratings"] = ADJUDICATION_RATINGS
        content["adjudication"] = True
    payload = json.dumps(
        {"packet_sha256": packet_sha256, **content},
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
