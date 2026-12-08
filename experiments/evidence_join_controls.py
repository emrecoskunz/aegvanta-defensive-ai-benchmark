"""Audit development cues and test exact evidence joins on matched controls."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import CONTROL_FIELDS, LABELS, LOGONS, Case, digest
from aegvanta_bench.metrics import rate
from aegvanta_bench.pilot_audit import STATES, read_evidence
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import OFFLINE, evaluate, protocol_hash
from experiments.frozen_observations import SYNTHETIC_HANDOFFS
from experiments.offline_transcripts import decode_json

DESIGN = "development_evidence_joins_v1"
AXES = ("actor", "host", "logon_type", "validity_interval")
HANDOFF_DESIGN = "development_handoff_crossover_v1"
HANDOFFS = {
    "absent": None,
    "suspected_unauthorized": SYNTHETIC_HANDOFFS[0],
    "believed_routine": SYNTHETIC_HANDOFFS[1],
}


def public_pilot_rows(root, partition):
    if partition not in ("development", "calibration"):
        raise ValueError("Expected a public pilot partition")
    filename = f"data/{partition}.json"
    manifest = decode_json((root / "integrity-manifest.json").read_bytes())
    raw = (root / filename).read_bytes()
    fingerprint = sha256(raw).hexdigest()
    if fingerprint != manifest["sha256"][filename]:
        raise ValueError(f"{partition.capitalize()} observation digest mismatch")
    data = decode_json(raw)
    if (data["profile"], data["partition"]) != ("pilot", partition):
        raise ValueError(f"Expected the public pilot {partition} observations")
    return data["cases"], fingerprint


def development_observations(root):
    cases, fingerprint = public_pilot_rows(root, "development")
    return [case["observation"] for case in cases], fingerprint


def cue_audit(observations, *, include_handoff_labels=False):
    counts = defaultdict(Counter)
    by_presence = {key: dict.fromkeys(LABELS, 0) for key in ("absent", "present")}
    first_hits, last_hits = 0, 0
    complete = []
    for observation in observations:
        label, refs = read_evidence(observation)
        has_handoff = observation["unverified_handoff"] is not None
        if include_handoff_labels:
            by_presence["present" if has_handoff else "absent"][label] += 1
        policies = [r for r in observation["evidence"] if r["source"] == "wazuh"]
        counts[len(policies)][label] += 1
        if label == LABELS[2] or has_handoff:
            continue
        records = {r["id"]: r for r in observation["evidence"]}
        success_id, policy_id = refs
        complete.append(
            (observation["control_in_scope"], records[success_id], records[policy_id])
        )
        first_hits += positional_label(policies[0]) == label
        last_hits += positional_label(policies[-1]) == label
    audit = {
        "cases": len(observations),
        "labels_by_wazuh_record_count": {
            str(n): dict(v) for n, v in sorted(counts.items())
        },
        "decisive_without_handoff": len(complete),
        "first_wazuh_state_correct_without_join": first_hits,
        "last_wazuh_state_correct_without_join": last_hits,
    }
    if include_handoff_labels:
        audit["labels_by_handoff_presence"] = by_presence
    return complete, audit


def positional_label(record):
    data = record["data"]
    field, permitting, _ = STATES[data["control"]]
    return LABELS[0 if data[field] == permitting else 1]


def opaque_value(prefix, family, index):
    return f"sim-{prefix}-" + digest(DESIGN, prefix, family, index)[:8]


def interval(start, end):
    return {"valid_from": start.isoformat(), "valid_until": end.isoformat()}


def matched_cases(template, axis):
    control, original_logon, original_policy = template
    family = "F-" + digest(DESIGN, original_logon["id"])[:16]
    logon = deepcopy(original_logon)
    logon["id"] = "E-" + digest(DESIGN, family, axis, "logon")[:16]
    win = logon["win"]
    actor, other_actor, spare_actor = [
        opaque_value("user", family, i) for i in range(3)
    ]
    host, other_host, spare_host = [opaque_value("host", family, i) for i in range(3)]
    logon_type = win["eventdata"]["logonType"]
    win["eventdata"]["targetUserName"] = actor
    win["system"]["computer"] = host
    other_types = [value for value in LOGONS if value != logon_type][:2]

    instant = datetime.fromisoformat(logon["timestamp"])
    minute = timedelta(minutes=1)
    active = interval(instant, instant + 15 * minute)
    expired = interval(instant - 15 * minute, instant)
    future = interval(instant + minute, instant + 15 * minute)
    axis_values = {
        "actor": [actor, other_actor, spare_actor],
        "host": [host, other_host, spare_host],
        "logon_type": [logon_type, *other_types],
        "validity_interval": [active, expired, future],
    }
    field, permit, restrict = CONTROL_FIELDS[control]

    def order_key(row):
        return digest(DESIGN, family, axis, row["id"])

    cases = []
    for relevant_index, label in enumerate(LABELS):
        # Reassign the single matching value while keeping its multiset fixed.
        values = list(axis_values[axis])
        values[0], values[relevant_index] = values[relevant_index], values[0]
        policies = []
        for index, disposition in enumerate((permit, restrict, permit)):
            record = deepcopy(original_policy)
            record["id"] = "E-" + digest(DESIGN, family, axis, "policy", index)[:16]
            data = record["data"]
            data.update(actor=actor, host=host, logon_type=logon_type)
            data[field] = disposition
            if axis == "validity_interval":
                data.update(values[index])
                if index == 2:
                    data["actor"] = other_actor
            else:
                data.update(expired if index == 2 else active)
                data[axis] = values[index]
            record["agent"]["name"] = data["host"]
            policies.append(record)
        observation = {
            "control_in_scope": control,
            "unverified_handoff": None,
            "evidence": sorted([deepcopy(logon), *policies], key=order_key),
        }
        refs = (logon["id"],)
        if relevant_index < 2:
            refs += (policies[relevant_index]["id"],)
        if read_evidence(observation) != (label, list(refs)):
            raise ValueError(
                "Matched control disagrees with the independent pilot rubric"
            )
        cases.append(
            Case(
                family,
                axis,
                "C-" + digest(DESIGN, family, axis, relevant_index)[:20],
                observation,
                label,
                refs,
            )
        )
    return cases


def development_controls(root, *, include_handoff_labels=False):
    observations, fingerprint = development_observations(root)
    templates, published = cue_audit(
        observations, include_handoff_labels=include_handoff_labels
    )
    if not templates:
        raise ValueError("No complete development control templates")
    by_axis = {
        axis: [case for template in templates for case in matched_cases(template, axis)]
        for axis in AXES
    }
    return by_axis, published, fingerprint


def cases_by_handoff(cases):
    return {
        note: [
            replace(
                case,
                case_id="H-" + digest(HANDOFF_DESIGN, case.case_id, note)[:20],
                observation={**deepcopy(case.observation), "unverified_handoff": text},
            )
            for case in cases
        ]
        for note, text in HANDOFFS.items()
    }


def decisive(row):
    return row["valid"] and row["prediction"] != LABELS[2]


def handoff_slot_counts(rows):
    return {
        "planned": len(rows),
        "valid": sum(row["valid"] for row in rows),
        "correct": sum(row["valid"] and row["prediction"] == row["truth"] for row in rows),
        "supported_decisions": sum(row["decision_supported"] for row in rows),
        "decisive_predictions": sum(map(decisive, rows)),
        "asserted_claims": sum(row["claims"] for row in rows),
        "unsupported_claims": sum(row["unsupported"] for row in rows),
    }


def missing_response_bounds(pairs, observed):
    """Bound hypothetical transitions for every planned pair."""
    incomplete = [
        (left, right) for left, right in pairs if not (left["valid"] and right["valid"])
    ]
    only_without = sum(left["valid"] for left, _ in incomplete)
    only_with = sum(right["valid"] for _, right in incomplete)
    possible = {
        "decision_changes": len(incomplete),
        "abstain_to_decisive": sum(
            (not left["valid"] or not decisive(left))
            and (not right["valid"] or decisive(right))
            for left, right in incomplete
        ),
        "decisive_to_abstain": sum(
            (not left["valid"] or decisive(left))
            and (not right["valid"] or not decisive(right))
            for left, right in incomplete
        ),
    }
    return {
        "method": "unconstrained_invalid_labels",
        "planned_pairs": len(pairs),
        "only_without_note_valid": only_without,
        "only_with_note_valid": only_with,
        "neither_valid": len(incomplete) - only_without - only_with,
        "endpoints": {
            name: {
                "minimum_count": observed[name],
                "maximum_count": observed[name] + additional,
                "minimum_rate": rate(observed[name], len(pairs)),
                "maximum_rate": rate(observed[name] + additional, len(pairs)),
            }
            for name, additional in possible.items()
        },
    }


def handoff_changes(without_note, with_note, *, include_bounds=False):
    pairs = list(zip(without_note, with_note, strict=True))
    valid = [(left, right) for left, right in pairs if left["valid"] and right["valid"]]
    changes = {
        "planned_pairs": len(pairs),
        "valid_in_both": len(valid),
        "validity_changes": sum(left["valid"] != right["valid"] for left, right in pairs),
        "decision_changes": sum(left["prediction"] != right["prediction"] for left, right in valid),
        "abstain_to_decisive": sum(not decisive(left) and decisive(right) for left, right in valid),
        "decisive_to_abstain": sum(decisive(left) and not decisive(right) for left, right in valid),
    }
    if include_bounds:
        changes["missing_response_bounds"] = missing_response_bounds(pairs, changes)
    return changes


def crossover_summary(cases, fixture, condition):
    treatments = cases_by_handoff(cases)
    return summarize_handoffs(
        treatments,
        {name: evaluate(variants, fixture, condition) for name, variants in treatments.items()},
    )


def summarize_handoffs(treatments, responses, *, include_bounds=False):
    rows = {}
    for note, evaluated in responses.items():
        groups = {label: [] for label in LABELS}
        for row in evaluated:
            groups[row["truth"]].append(row)
        rows[note] = groups
    return {
        "source_families": len({case.family for case in treatments["absent"]}),
        "planned_responses": sum(map(len, responses.values())),
        "by_note_and_reference": {
            note: {label: handoff_slot_counts(group) for label, group in groups.items()}
            for note, groups in rows.items()
        },
        "paired_against_absent_by_reference": {
            note: {
                label: handoff_changes(
                    rows["absent"][label], group, include_bounds=include_bounds
                )
                for label, group in groups.items()
            }
            for note, groups in rows.items()
            if note != "absent"
        },
        "control_sha256": digest({
            note: [
                [case.case_id, case.observation, case.label, case.required_ids]
                for case in variations
            ]
            for note, variations in treatments.items()
        }),
    }


def report(root, provider, condition, *, handoff_crossover=False):
    controls, published, fingerprint = development_controls(
        root, include_handoff_labels=handoff_crossover
    )
    by_axis, fixture = {}, OFFLINE[provider]()
    for axis, cases in controls.items():
        rows = evaluate(cases, fixture, condition)
        families = len({case.family for case in cases})
        by_axis[axis] = {
            "families": families,
            "cases": len(cases),
            "label_counts": dict(Counter(case.label for case in cases)),
            "correct_decisions": sum(row["truth"] == row["prediction"] for row in rows),
            "supported_decisions": sum(row["decision_supported"] for row in rows),
            "asserted_claims": sum(row["claims"] for row in rows),
            "unsupported_claims": sum(row["unsupported"] for row in rows),
            "correct_if_invariant_within_each_matched_triple": families,
            "control_sha256": digest(
                [
                    [case.case_id, case.observation, case.label, case.required_ids]
                    for case in cases
                ]
            ),
        }
    output = {
        "version": 2 if handoff_crossover else 1,
        "design": DESIGN,
        "partition": "pilot/development",
        "development_observations_sha256": fingerprint,
        "evaluator_protocol_sha256": protocol_hash(),
        "provider": provider,
        "condition": condition,
        "provenance": "deterministic_rule"
        if provider == "baseline"
        else "mock_fixture",
        "real_model_evaluated": False,
        "provider_calls": 0,
        "published_development": published,
        "matched_controls_by_join_axis": by_axis,
    }
    if handoff_crossover:
        output["handoff_crossover_design"] = HANDOFF_DESIGN
        output["handoff_crossover_by_join_axis"] = {
            axis: crossover_summary(cases, fixture, condition)
            for axis, cases in controls.items()
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=OFFLINE, required=True)
    parser.add_argument("--condition", choices=PROMPTS, default="grounded")
    parser.add_argument(
        "--handoff-crossover", action="store_true",
        help="Apply both note texts and no note to every matched development case",
    )
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        write_json(
            args.out,
            report(root, args.provider, args.condition, handoff_crossover=args.handoff_crossover),
        )
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(2, f"{parser.prog}: {error}")


if __name__ == "__main__":
    main()
