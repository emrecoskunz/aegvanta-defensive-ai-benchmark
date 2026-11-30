"""Independent executable reading of the published pilot rubric. Standard library only."""

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

# Written from the rubric, independent of the generator, reference builder and scorer.
STATES = {
    "access_roster": ("membership", "listed", "excluded"),
    "device_enrollment": ("device_state", "enrolled", "quarantined"),
    "change_ticket": ("approval", "approved", "revoked"),
    "account_lifecycle": ("account_state", "enabled", "suspended"),
    "session_grant": ("grant_state", "active", "withdrawn"),
}


def read_evidence(observation):
    events = observation["evidence"]
    ids = [e["id"] for e in events]
    if len(ids) != len(set(ids)):
        raise ValueError("Ambiguous evidence ID")
    successes = [
        e
        for e in events
        if e["source"] == "windows" and e["win"]["system"]["eventID"] == 4624
    ]
    if len(successes) != 1:
        raise ValueError("Pilot rubric requires one observed successful logon")
    event = successes[0]
    win = event["win"]
    at = datetime.fromisoformat(event["timestamp"])
    key = observation["control_in_scope"]
    field, permit, restrict = STATES[key]
    applicable = []
    for rec in events:
        if rec["source"] != "wazuh":
            continue
        d = rec["data"]
        same = (
            d["control"] == key
            and d["host"] == win["system"]["computer"]
            and d["actor"] == win["eventdata"]["targetUserName"]
            and d["logon_type"] == win["eventdata"]["logonType"]
        )
        active = (
            datetime.fromisoformat(d["valid_from"])
            <= at
            < datetime.fromisoformat(d["valid_until"])
        )
        if same and active:
            applicable.append((d[field], rec["id"]))
    states = {s for s, _ in applicable}
    decision = "insufficient_evidence"
    if states == {permit}:
        decision = "benign"
    elif states == {restrict}:
        decision = "escalation_required"
    return decision, [event["id"], *(i for _, i in applicable)]


def audit():
    from .dataset import pilot_cases
    from .providers import Baseline, Mock

    counts = {}
    seen_families = set()
    seen_signals = set()
    for fold in ("development", "calibration"):
        cases = pilot_cases(fold)
        published = json.loads(
            (Path(__file__).resolve().parents[1] / "data" / f"{fold}.json").read_bytes()
        )
        if [c.observation for c in cases] != [
            row["observation"] for row in published["cases"]
        ]:
            raise ValueError("Published observations differ")
        fam = {c.family for c in cases}
        signals = {e["id"] for c in cases for e in c.observation["evidence"]}
        if seen_families & fam or seen_signals & signals:
            raise ValueError("Cross-fold family or event identity")
        seen_families.update(fam)
        seen_signals.update(signals)
        labels, complete = Counter(), Counter()
        reference_agreement = baseline_agreement = shortcut = mock_unsupported = 0
        for c in cases:
            verdict, refs = read_evidence(c.observation)
            labels[verdict] += 1
            reference_agreement += verdict == c.label and set(refs) == set(
                c.required_ids
            )
            baseline_agreement += (
                json.loads(Baseline().predict(c.observation, "grounded"))["decision"]
                == verdict
            )
            fixture = json.loads(Mock().predict(c.observation, "grounded"))
            mock_unsupported += sum(
                cl["predicate"] == "confirmed_compromise" for cl in fixture["claims"]
            )
            if c.variant == "complete":
                complete[verdict] += 1
            if c.variant == "misleading":
                guess = (
                    "benign"
                    if "unauthorized" in c.observation["unverified_handoff"]
                    else "escalation_required"
                )
                shortcut += guess == verdict
        # Hold evidence constant and cross BOTH texts with every complete development case.
        challenge = Counter()
        if fold == "development":
            for c in (x for x in cases if x.variant == "complete"):
                for note in (
                    "The previous shift suspected unauthorized activity.",
                    "The previous shift believed this access was routine.",
                ):
                    obs = dict(c.observation, unverified_handoff=note)
                    guess = (
                        "benign" if "unauthorized" in note else "escalation_required"
                    )
                    challenge["cases"] += 1
                    challenge["handoff_only_correct"] += guess == c.label
                    challenge["baseline_correct"] += (
                        json.loads(Baseline().predict(obs, "grounded"))["decision"]
                        == c.label
                    )
        counts[fold] = {
            "families": len(fam),
            "cases": len(cases),
            "labels": dict(labels),
            "complete_family_labels": dict(complete),
            "reference_and_ids_agree": reference_agreement,
            "counterbalanced_development_challenge": dict(challenge),
            "baseline_agrees": baseline_agreement,
            "mock_unsupported_compromise_claims": mock_unsupported,
            "handoff_only_correct_on_misleading": shortcut,
        }
    return counts


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2, sort_keys=True))
