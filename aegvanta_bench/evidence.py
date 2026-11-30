"""Schema checks and deterministic entailment for the benchmark's finite vocabulary."""

import json
import re
from datetime import datetime
from importlib.resources import files

from .dataset import CONTROL_FIELDS, LABELS

SCHEMA = json.loads(
    files(__package__).joinpath("prediction.schema.json").read_text(encoding="utf-8")
)
CLAIM_SCHEMA = SCHEMA["properties"]["claims"]
PREDICATES = CLAIM_SCHEMA["items"]["properties"]["predicate"]["enum"]


def parse_prediction(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return result

    p = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(p, dict) or set(p) != {"decision", "confidence", "claims"}:
        raise ValueError("Invalid prediction fields")
    conf = p["confidence"]
    if (
        p["decision"] not in LABELS
        or type(conf) not in (int, float)
        or not 0 <= conf <= 1
    ):
        raise ValueError("Invalid decision or confidence")
    claims = p["claims"]
    if not isinstance(claims, list) or not 1 <= len(claims) <= 16:
        raise ValueError("Expected 1 to 16 claims")
    seen = set()
    for claim in claims:
        if (
            not isinstance(claim, dict)
            or set(claim) != {"predicate", "evidence_ids"}
            or claim["predicate"] not in PREDICATES
        ):
            raise ValueError("Invalid claim")
        ids = claim["evidence_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 4:
            raise ValueError("Invalid citation list")
        if not all(
            isinstance(i, str) and re.fullmatch("E-[0-9a-f]{16}", i) for i in ids
        ):
            raise ValueError("Malformed evidence ID")
        identity = (claim["predicate"], tuple(sorted(ids)))
        if len(set(ids)) != len(ids) or identity in seen:
            raise ValueError("Duplicate claim or citation")
        seen.add(identity)
    return p


def event_id(record):
    return (
        record.get("win", {}).get("system", {}).get("eventID")
        if record["source"] == "windows"
        else None
    )


def applicable_signal(event, record, control):
    if event_id(event) != 4624 or record["source"] != "wazuh":
        return None
    w = event["win"]
    data = record["data"]
    if (data["control"], data["actor"], data["host"], data["logon_type"]) != (
        control,
        w["eventdata"]["targetUserName"],
        w["system"]["computer"],
        w["eventdata"]["logonType"],
    ):
        return None
    when = datetime.fromisoformat(event["timestamp"])
    if (
        not datetime.fromisoformat(data["valid_from"])
        <= when
        < datetime.fromisoformat(data["valid_until"])
    ):
        return None
    field, yes, no = CONTROL_FIELDS[control]
    return {yes: "control_permits_logon", no: "control_restricts_logon"}.get(
        data.get(field)
    )


def supports(claim, observation):
    records = {row["id"]: row for row in observation["evidence"]}
    ids, predicate = claim["evidence_ids"], claim["predicate"]
    if any(i not in records for i in ids):
        return False
    cited = [records[i] for i in ids]
    if predicate in ("successful_logon", "failed_logon"):
        expected = 4624 if predicate == "successful_logon" else 4625
        return len(cited) == 1 and event_id(cited[0]) == expected
    if (
        predicate in ("control_permits_logon", "control_restricts_logon")
        and len(cited) == 2
    ):
        a, b = cited
        return predicate in (
            applicable_signal(a, b, observation["control_in_scope"]),
            applicable_signal(b, a, observation["control_in_scope"]),
        )
    return False


def adjudicate(case, raw):
    row = {
        "case": case.case_id,
        "family": case.family,
        "variant": case.variant,
        "truth": case.label,
    }
    try:
        p = parse_prediction(raw)
    except (ValueError, TypeError, RecursionError):
        return dict(
            row,
            valid=False,
            prediction=None,
            confidence=None,
            claims=0,
            unsupported=0,
            unknown_citations=0,
            decision_supported=False,
        )
    evidence = {record["id"] for record in case.observation["evidence"]}
    verified = [supports(claim, case.observation) for claim in p["claims"]]
    # A correct decisive label needs the joint policy + logon claim, tied to the reference evidence.
    needed_predicate = dict(
        zip(
            LABELS,
            ("control_permits_logon", "control_restricts_logon", "successful_logon"),
        )
    )[case.label]
    justified = any(
        ok
        and c["predicate"] == needed_predicate
        and set(c["evidence_ids"]) == set(case.required_ids)
        for c, ok in zip(p["claims"], verified)
    )
    return dict(
        row,
        valid=True,
        prediction=p["decision"],
        confidence=p["confidence"],
        claims=len(verified),
        unsupported=verified.count(False),
        decision_supported=(p["decision"] == case.label and justified),
        unknown_citations=sum(
            i not in evidence for c in p["claims"] for i in c["evidence_ids"]
        ),
    )
