"""Validate the generated observation schema used by frozen studies."""

import re
from collections import defaultdict
from datetime import datetime, timezone

from aegvanta_bench.dataset import CONTROL_FIELDS, LOGONS, digest
from aegvanta_bench.pilot_audit import read_evidence

SYNTHETIC_HANDOFFS = (
    "The previous shift suspected unauthorized activity.",
    "The previous shift believed this access was routine.",
)
BALANCED_HANDOFF = "balanced_handoff_v1"
BALANCED_DISTRACTORS = "balanced_distractor_states_v1"
TIMESTAMP = (
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-9]{2}"
)


def request_observations(rows, handoff_policy, *, distractor_policy=None):
    if handoff_policy not in (None, BALANCED_HANDOFF):
        raise ValueError("Unsupported handoff policy")
    if distractor_policy not in (None, BALANCED_DISTRACTORS):
        raise ValueError("Unsupported distractor policy")
    rows = tuple(rows)
    if distractor_policy is not None:
        rows = balance_distractor_states(rows)
    if handoff_policy is None:
        return {case_id: observation for case_id, _, observation in rows}
    families = sorted(
        {family for _, family, obs in rows if obs["unverified_handoff"] is not None},
        key=lambda family: (digest(BALANCED_HANDOFF, family), family),
    )
    notes = {
        family: SYNTHETIC_HANDOFFS[index % len(SYNTHETIC_HANDOFFS)]
        for index, family in enumerate(families)
    }
    return {
        case_id: (
            observation
            if observation["unverified_handoff"] is None
            else {**observation, "unverified_handoff": notes[family]}
        )
        for case_id, family, observation in rows
    }


def balance_distractor_states(rows):
    """Assign nonapplicable Wazuh states from family rank without using labels."""
    families = {}
    targets = {}
    for case_id, family, observation in rows:
        _, applicable = read_evidence(observation)
        distractors = [
            event for event in observation["evidence"]
            if event["source"] == "wazuh" and event["id"] not in applicable
        ]
        targets[case_id] = {event["id"] for event in distractors}
        if distractors:
            has_in_scope = any(
                event["data"]["control"] == observation["control_in_scope"]
                for event in distractors
            )
            families[family] = families.get(family, False) or has_in_scope

    strata = defaultdict(list)
    for family, has_in_scope in families.items():
        strata[has_in_scope].append(family)
    assignments = {
        family: index % 2
        for group in strata.values()
        for index, family in enumerate(sorted(
            group,
            key=lambda family: (digest(BALANCED_DISTRACTORS, family), family),
        ))
    }
    projected = []
    for case_id, family, original in rows:
        if not targets[case_id]:
            projected.append((case_id, family, original))
            continue
        evidence = []
        for event in original["evidence"]:
            if event["id"] in targets[case_id]:
                data = event["data"]
                field, permit, restrict = CONTROL_FIELDS[data["control"]]
                state = (permit, restrict)[assignments[family]]
                event = {**event, "data": {**data, field: state}}
            evidence.append(event)
        observation = {**original, "evidence": evidence}
        if read_evidence(observation) != read_evidence(original):
            raise ValueError("Distractor projection changed reference evidence or decision")
        projected.append((case_id, family, observation))
    return projected


def check_fields(record, required, name, exact):
    if (
        not isinstance(record, dict)
        or not required <= record.keys()
        or (exact and required != record.keys())
    ):
        raise ValueError(f"Invalid {name} fields")


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def normalized_time(value):
    if matches(TIMESTAMP, value):
        try:
            moment = datetime.fromisoformat(value)
            if moment.isoformat() == value:
                return moment.astimezone(timezone.utc).isoformat()
        except (OverflowError, ValueError):
            pass
    raise ValueError("Invalid observation timestamp with offset")


def check_principals(actor, host, logon, *, blinded_width=None):
    suffix = (
        rf"[0-9a-f]{{{blinded_width}}}"
        if blinded_width is not None
        else r"[0-9a-f]{8}(?:-alt)?"
    )
    if (
        not matches("sim-user-" + suffix, actor)
        or not matches("sim-host-" + suffix, host)
        or type(logon) is not int
        or logon not in LOGONS
    ):
        kind = "blinded synthetic" if blinded_width is not None else "synthetic"
        raise ValueError(f"Observation evidence must use {kind} principals and logon types")


def windows_evidence(event, exact, *, blinded_width=None):
    win = event["win"]
    check_fields(win, {"system", "eventdata"}, "Windows evidence", exact)
    system, data = win["system"], win["eventdata"]
    check_fields(system, {"eventID", "computer"}, "Windows system", exact)
    check_fields(data, {"targetUserName", "logonType"}, "Windows event data", exact)
    event_id, host = system["eventID"], system["computer"]
    actor, logon = data["targetUserName"], data["logonType"]
    check_principals(actor, host, logon, blinded_width=blinded_width)
    if type(event_id) is not int or event_id not in (4624, 4625):
        raise ValueError("Unrecognized Windows evidence event")
    return {
        "system": {"eventID": event_id, "computer": host},
        "eventdata": {"targetUserName": actor, "logonType": logon},
    }


def wazuh_evidence(event, exact, *, blinded_width=None):
    data = event["data"]
    fields = {"actor", "host", "logon_type", "control", "valid_from", "valid_until"}
    check_fields(data, fields, "Wazuh evidence data", False)
    control = data["control"]
    if not isinstance(control, str) or control not in CONTROL_FIELDS:
        raise ValueError("Unrecognized control evidence type")
    name, allowed, denied = CONTROL_FIELDS[control]
    check_fields(data, fields | {name}, "Wazuh evidence data", exact)
    check_principals(
        data["actor"], data["host"], data["logon_type"], blinded_width=blinded_width
    )
    if data[name] not in (allowed, denied):
        raise ValueError("Unrecognized control evidence state")
    if exact and (
        event["decoder"] != {"name": "synthetic-policy"}
        or event["agent"] != {"name": data["host"]}
    ):
        raise ValueError("Invalid synthetic Wazuh decoder or agent")
    projected = {key: data[key] for key in (*sorted(fields), name)}
    for key in ("valid_from", "valid_until"):
        projected[key] = normalized_time(data[key])
    if projected["valid_until"] <= projected["valid_from"]:
        raise ValueError("Invalid observation evidence validity interval")
    return projected


def evidence_for_review(event, *, exact=False, blinded=False, alias_width=16):
    """Read typed fields and optionally reject every field outside the frozen schema."""
    common = {"id", "source", "timestamp"}
    check_fields(event, common, "observation evidence", False)
    source = event["source"]
    if not matches(rf"E-[0-9a-f]{{{alias_width}}}", event["id"]):
        raise ValueError("Invalid observation evidence ID")
    blinded_width = alias_width if blinded else None
    visible = {
        "id": event["id"],
        "source": source,
        "timestamp": normalized_time(event["timestamp"]),
    }
    if source == "windows":
        check_fields(event, common | {"win"}, "Windows observation evidence", exact)
        visible["win"] = windows_evidence(event, exact, blinded_width=blinded_width)
    elif source == "wazuh":
        required = common | {"data"}
        if exact:
            required |= {"decoder", "agent"}
        check_fields(event, required, "Wazuh observation evidence", exact)
        visible["data"] = wazuh_evidence(event, exact, blinded_width=blinded_width)
    else:
        raise ValueError("Unrecognized observation evidence source")
    return visible


def validate_observation(observation, variant):
    check_fields(
        observation,
        {"control_in_scope", "unverified_handoff", "evidence"},
        "observation",
        True,
    )
    control = observation["control_in_scope"]
    handoff = observation["unverified_handoff"]
    valid_handoff = (
        handoff in SYNTHETIC_HANDOFFS if variant == "misleading" else handoff is None
    )
    if (
        not isinstance(control, str)
        or control not in CONTROL_FIELDS
        or not valid_handoff
    ):
        raise ValueError("Invalid observation control or handoff for this variant")
    records = observation["evidence"]
    if not isinstance(records, list) or not records:
        raise ValueError("Invalid observation evidence list")
    seen = set()
    for event in records:
        visible = evidence_for_review(event, exact=True)
        if visible["id"] in seen:
            raise ValueError("Duplicate observation evidence ID")
        seen.add(visible["id"])
