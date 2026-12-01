"""Audit matched synthetic families without reading references or generation seeds."""

from datetime import datetime

from aegvanta_bench.dataset import LABELS, TOPOLOGIES
from aegvanta_bench.pilot_audit import read_evidence


def matched_evidence(group):
    complete, missing, misleading = (
        group[variant] for variant in ("complete", "missing", "misleading")
    )
    decision, ids = read_evidence(complete)
    if decision == LABELS[2] or len(ids) != 2:
        raise ValueError(
            "A complete family variant needs one applicable control record"
        )
    success_id, control_id = ids
    full = complete["evidence"]
    if (
        missing["control_in_scope"] != complete["control_in_scope"]
        or misleading["control_in_scope"] != complete["control_in_scope"]
        or misleading["evidence"] != full
        or missing["evidence"] != [event for event in full if event["id"] != control_id]
    ):
        raise ValueError("Matched family variants differ beyond the registered changes")
    return success_id, control_id


def login_context(event):
    system, data = event["win"]["system"], event["win"]["eventdata"]
    return data["targetUserName"], system["computer"], data["logonType"]


def distractor_role(event, actor, host, logon, control, when):
    if event["source"] == "windows":
        if login_context(event) == (actor, host, logon) and (
            datetime.fromisoformat(event["timestamp"]) < when
        ):
            return "failure"
    else:
        data = event["data"]
        roles = [
            role
            for role, differs in (
                ("other_actor", data["actor"] != actor),
                ("other_host", data["host"] != host),
                ("other_logon", data["logon_type"] != logon),
                ("other_policy", data["control"] != control),
                ("future", when < datetime.fromisoformat(data["valid_from"])),
                ("expired", datetime.fromisoformat(data["valid_until"]) <= when),
            )
            if differs
        ]
        if len(roles) == 1:
            return roles[0]
    raise ValueError("Evidence does not match a registered family distractor")


def check_registered_family(observation, success_id, control_id, family):
    evidence = {event["id"]: event for event in observation["evidence"]}
    success = evidence[success_id]
    actor, host, logon = login_context(success)
    control = observation["control_in_scope"]
    if (logon, control) != (family.logon, family.policy):
        raise ValueError(
            "Evidence does not match the registered family logon and control"
        )
    when = datetime.fromisoformat(success["timestamp"])
    roles = [
        distractor_role(event, actor, host, logon, control, when)
        for key, event in evidence.items()
        if key not in (success_id, control_id)
    ]
    if sorted(roles) != sorted(TOPOLOGIES[family.topology]):
        raise ValueError("Evidence does not match the registered family topology")


def validate_families(groups, registered):
    evidence_families = {}
    for family, group in groups.items():
        success_id, control_id = matched_evidence(group)
        complete = group["complete"]
        for event in complete["evidence"]:
            if evidence_families.setdefault(event["id"], family) != family:
                raise ValueError(
                    "Evidence identity is shared across observation families"
                )
        if registered is not None:
            check_registered_family(
                complete, success_id, control_id, registered[family]
            )
