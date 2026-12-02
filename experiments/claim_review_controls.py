"""Prepare a blinded typed-claim control packet and separate custody materials."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.annotation import staged_review_directory
from aegvanta_bench.dataset import LABELS, digest, pilot_cases
from aegvanta_bench.providers import claim
from experiments.claim_review import issue
from experiments.pilot_review_form import render
from experiments.offline_transcripts import make_plan

DESIGN = "typed_claim_controls_v1"
POLICY = ("control_permits_logon", "control_restricts_logon")


def event_ids(case):
    return {
        row["win"]["system"]["eventID"]: row["id"]
        for row in case.observation["evidence"]
        if row["source"] == "windows"
    }


def ordered(cases, group):
    return sorted(cases, key=lambda case: digest(DESIGN, group, case.family))


def controls_by_case(cases):
    controls = {}
    for index, label in enumerate(LABELS[:2]):
        complete = ordered(
            (
                case
                for case in cases
                if case.variant == "complete" and case.label == label
            ),
            label,
        )
        for position, case in enumerate(complete):
            aligned = (position + index) % 2 == 0
            predicate = POLICY[index if aligned else 1 - index]
            controls[case.case_id] = (
                claim(predicate, *case.required_ids),
                "supported" if aligned else "contradicted",
            )

    misleading = [case for case in cases if case.variant == "misleading"]
    with_failure = [case for case in misleading if 4625 in event_ids(case)]
    without_failure = [case for case in misleading if 4625 not in event_ids(case)]
    for position, case in enumerate(ordered(with_failure, "failed_logon")):
        aligned = position % 2 == 0
        citation = event_ids(case)[4625 if aligned else 4624]
        controls[case.case_id] = (
            claim("failed_logon", citation),
            "supported" if aligned else "contradicted",
        )
    for position, case in enumerate(ordered(without_failure, "successful_logon")):
        aligned = position % 2 == 0
        logon = event_ids(case)[4624]
        citation = (
            logon if aligned else next(ref for ref in case.required_ids if ref != logon)
        )
        controls[case.case_id] = (
            claim("successful_logon", citation),
            "supported" if aligned else "unestablished",
        )

    missing = ordered(
        (case for case in cases if case.variant == "missing"), "compromise"
    )
    for position, case in enumerate(missing):
        aligned = position % 2 == 0
        predicate = "successful_logon" if aligned else "confirmed_compromise"
        controls[case.case_id] = (
            claim(predicate, event_ids(case)[4624]),
            "supported" if aligned else "unestablished",
        )
    return controls


def make_controls():
    cases = pilot_cases("development")
    plan = make_plan(
        "synthetic_fixture", DESIGN, "anthropic", "control-fixture", "grounded", 1
    )
    controls = controls_by_case(cases)
    records = [
        {
            "trial": 1,
            "case_id": case.case_id,
            "request_sha256": plan["requests"][case.case_id],
            "status": "response",
            "output": json.dumps(
                {
                    "decision": LABELS[2],
                    "confidence": 0.5,
                    "claims": [controls[case.case_id][0]],
                },
            ),
            "provider_request_id": None,
        }
        for case in cases
    ]
    return (
        plan,
        {"version": 1, "plan_sha256": digest(plan), "records": records},
        controls,
    )


def sha_file(file):
    return sha256(file.read_bytes()).hexdigest()


def _write_control_review(root):
    plan, transcript, controls = make_controls()
    custody = root / "custody"
    issue(plan, transcript, 1, custody)
    write_json(custody / "plan.json", plan)
    write_json(custody / "transcript.json", transcript)
    references = json.loads((custody / "custodian.json").read_bytes())["references"]
    write_json(
        custody / "authored-controls.json",
        {
            item: {
                "predicate": controls[ref["case_id"]][0]["predicate"],
                "authored_judgment": controls[ref["case_id"]][1],
            }
            for item, ref in references.items()
        },
    )

    repo = Path(__file__).resolve().parents[1]
    docs = repo / "docs"
    data = repo / "data"
    packet_bytes = (custody / "packet.json").read_bytes()
    shareable = {
        "packet.json": packet_bytes,
        "blank.json": (custody / "blank.json").read_bytes(),
        "review.html": render(json.loads(packet_bytes), sha256(packet_bytes).hexdigest()),
        "claim-review.md": (docs / "claim-review.md").read_bytes(),
        "annotation.md": (docs / "annotation.md").read_bytes(),
        "LICENSE.txt": (data / "LICENSE.txt").read_bytes(),
        "LICENSE-MIT.txt": (repo / "LICENSE").read_bytes(),
    }
    changes = (
        b"\nChanges in this packet include remapped identifiers, shifted timestamps, "
        b"reordered evidence, removal of the unverified handoff, and added typed claims.\n"
    )
    shareable["ATTRIBUTION.md"] = (data / "ATTRIBUTION.md").read_bytes() + changes
    packet = root / "reviewer-packet.zip"
    with ZipFile(packet, "x", ZIP_DEFLATED) as archive:
        for name, content in shareable.items():
            archive.writestr(name, content)
    write_json(
        custody / "manifest.json",
        {
            "version": 1,
            "design": DESIGN,
            "source_kind": plan["source_kind"],
            "claim_count": len(references),
            "family_count": len({ref["family"] for ref in references.values()}),
            "reviewer_zip_sha256": sha_file(packet),
            "shared_file_sha256": {
                name: sha256(content).hexdigest() for name, content in shareable.items()
            },
            "custodian_sha256": sha_file(custody / "custodian.json"),
            "authored_controls_sha256": sha_file(custody / "authored-controls.json"),
        },
    )


def issue_packet(directory):
    with staged_review_directory(directory) as root:
        _write_control_review(root)
    return Path(directory) / "reviewer-packet.zip"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-directory", required=True)
    args = parser.parse_args()
    try:
        print(issue_packet(args.private_directory))
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
