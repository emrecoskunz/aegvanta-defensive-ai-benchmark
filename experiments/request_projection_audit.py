"""Check prepared distractor states against committed observations."""

from collections import Counter, defaultdict

from aegvanta_bench.dataset import CONTROL_FIELDS, canonical, digest
from aegvanta_bench.evidence import applicable_signal, event_id
from experiments.frozen_observations import BALANCED_DISTRACTORS, SYNTHETIC_HANDOFFS
from experiments.offline_transcripts import decode_json


def scheduled_observations(schedule, payload):
    bodies = payload["bodies"]
    observations = {}
    decoded = {}
    expected = {}
    for slot in schedule["slots"]:
        request = slot["request_sha256"]
        if request not in decoded:
            body = bodies[request]
            if schedule["provider"] == "openai":
                content = body["input"]
            elif schedule["provider"] == "anthropic":
                content = body["messages"][0]["content"]
            else:
                raise ValueError("Unsupported provider for request projection")
            observation = decode_json(content)["observation"]
            decoded[request] = observation, digest(observation)
        case = slot["case_id"]
        observation, fingerprint = decoded[request]
        if expected.setdefault(case, fingerprint) != fingerprint:
            raise ValueError("Prepared observations differ across attempts for one case")
        observations.setdefault(case, observation)
    if decoded.keys() != bodies.keys():
        raise ValueError("Request payload includes unscheduled bodies")
    return observations


def audit_case(original, presented):
    if not isinstance(presented, dict) or presented.keys() != original.keys():
        raise ValueError("Prepared observation fields differ from committed fields")
    control = original["control_in_scope"]
    if control != presented["control_in_scope"]:
        raise ValueError("Prepared observation changes its control scope")
    original_note = original["unverified_handoff"]
    note = presented["unverified_handoff"]
    if (note is None) != (original_note is None) or (
        note is not None and note not in SYNTHETIC_HANDOFFS
    ):
        raise ValueError("Prepared observation changes its handoff presence or vocabulary")
    before, after = original["evidence"], presented["evidence"]
    if not isinstance(after, list) or len(before) != len(after):
        raise ValueError("Prepared observation changes the number of evidence records")
    logon = next(event for event in before if event_id(event) == 4624)
    states = set()
    has_in_scope = False
    changed = 0
    for old, new in zip(before, after, strict=True):
        if old["source"] != "wazuh" or applicable_signal(logon, old, control) is not None:
            if canonical(old) != canonical(new):
                raise ValueError("Prepared observation changes a protected evidence record")
            continue
        if not isinstance(new, dict) or not isinstance(new.get("data"), dict):
            raise ValueError("Invalid prepared distractor record")
        kind = old["data"]["control"]
        field, permit, restrict = CONTROL_FIELDS[kind]
        state = new["data"].get(field)
        if state not in (permit, restrict):
            raise ValueError("Prepared distractor has an invalid state")
        restored = {**new, "data": {**new["data"], field: old["data"][field]}}
        if canonical(restored) != canonical(old):
            raise ValueError("Prepared changes extend beyond a distractor's state")
        states.add("permitting" if state == permit else "restricting")
        has_in_scope |= kind == control
        changed += state != old["data"][field]
    return states, has_in_scope, changed


def audit_distractor_projection(schedule, cohort, payload):
    policy = schedule.get("distractor_policy")
    if policy is None:
        return {}
    if policy != BALANCED_DISTRACTORS:
        raise ValueError("Unsupported audited distractor policy")
    prepared = scheduled_observations(schedule, payload)
    if prepared.keys() != cohort.keys():
        raise ValueError("Prepared observations do not cover the committed cohort")
    family_states = defaultdict(set)
    in_scope = set()
    changed_cases = changed_events = 0
    for case_id, case in cohort.items():
        family = case["family"]
        states, has_in_scope, changed = audit_case(case["observation"], prepared[case_id])
        family_states[family].update(states)
        if has_in_scope:
            in_scope.add(family)
        changed_cases += changed > 0
        changed_events += changed

    strata = {"in_scope_distractor": [], "only_other_scope_distractors": []}
    without_distractors = 0
    for family, states in family_states.items():
        if not states:
            without_distractors += 1
            continue
        if len(states) != 1:
            raise ValueError("Prepared distractor states disagree within a family")
        name = "in_scope_distractor" if family in in_scope else "only_other_scope_distractors"
        strata[name].append(family)
    balance = {}
    for name, families in strata.items():
        ordered = sorted(families, key=lambda family: (digest(policy, family), family))
        counts = Counter()
        for index, family in enumerate(ordered):
            state, = family_states[family]
            if state != ("permitting", "restricting")[index % 2]:
                raise ValueError("Prepared distractor state differs from the frozen family rank")
            counts[state] += 1
        balance[name] = {state: counts[state] for state in ("permitting", "restricting")}

    return {
        "distractor_projection": {
            "policy": policy,
            "verified_cases": len(prepared),
            "changed_cases": changed_cases,
            "changed_record_occurrences": changed_events,
            "families_without_distractors": without_distractors,
            "family_states_by_stratum": balance,
        }
    }
