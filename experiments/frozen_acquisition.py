"""Materialize offline study requests and audit their declared acquisition order."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest
from experiments.acquisition_order import audit_journal, paired_slots
from experiments.frozen_study import (
    check_captures,
    check_plan,
    load_observations,
    study_request_observations,
)
from experiments.offline_transcripts import (
    decode_json,
    read_json,
    read_json_bytes,
    request_body,
    request_observation,
)
from experiments.request_projection_audit import audit_observation_projection
from experiments.study_manifest import verify_manifest

METHOD = "paired_family_and_model_counterbalance_v1"


def check_plans(manifest, cohort, plans, calibration):
    expected = set(
        product(manifest["design"]["models"], manifest["design"]["conditions"])
    )
    seen_ids = {plan["capture_id"] for plan, _, _ in calibration}
    checked = {}
    for plan in plans:
        check_plan(manifest, cohort, plan)
        arm = plan["model"], plan["condition"]
        if arm in checked or plan["capture_id"] in seen_ids:
            raise ValueError("Duplicate study arm or reused capture ID")
        seen_ids.add(plan["capture_id"])
        checked[arm] = plan
    if set(checked) != expected:
        raise ValueError("Supply a plan for every registered acquisition arm")
    return checked


def make_schedule(manifest, cohort, plans, calibration, order_seed):
    checked = check_plans(manifest, cohort, plans, calibration)
    design = manifest["design"]
    settings = manifest["settings"]
    models = design["models"]
    families = defaultdict(list)
    for case_id, row in cohort.items():
        families[row["family"]].append(case_id)
    first_model = {
        family: i % len(models)
        for i, family in enumerate(
            sorted(families, key=lambda key: digest(METHOD, order_seed, "model", key))
        )
    }
    template_plans = {
        condition: checked[models[0], condition] for condition in design["conditions"]
    }
    paired = paired_slots(families, template_plans, design["repeats"], order_seed)
    slots = []
    for left, right in zip(paired[::2], paired[1::2], strict=True):
        family = cohort[left["case_id"]]["family"]
        start = (first_model[family] + left["trial"] - 1) % len(models)
        for model in models[start:] + models[:start]:
            for slot in (left, right):
                slots.append(
                    {
                        **slot,
                        "sequence": len(slots) + 1,
                        "model": model,
                        "request_sha256": checked[model, slot["condition"]]["requests"][
                            slot["case_id"]
                        ],
                    }
                )
    schedule = {
        "version": 1,
        "method": METHOD,
        "order_seed": order_seed,
        "study_manifest_sha256": manifest["manifest_sha256"],
        "provider": settings["profile"],
        "source_kind": settings["source_kind"],
        "plan_sha256": {
            model: {
                condition: digest(checked[model, condition])
                for condition in design["conditions"]
            }
            for model in models
        },
        "slots": slots,
    }
    if "output_token_caps" in settings:
        schedule["output_token_caps"] = dict(settings["output_token_caps"])
    if "handoff_policy" in settings:
        schedule["handoff_policy"] = settings["handoff_policy"]
    if "distractor_policy" in settings:
        schedule["distractor_policy"] = settings["distractor_policy"]
    return schedule


def requests_for(schedule, cohort):
    caps = schedule.get("output_token_caps", {})
    observations = study_request_observations(
        cohort, schedule.get("handoff_policy"),
        distractor_policy=schedule.get("distractor_policy"),
    )
    bodies = {}
    for slot in schedule["slots"]:
        key = slot["request_sha256"]
        if key not in bodies:
            body = request_body(
                schedule["provider"],
                slot["model"],
                observations[slot["case_id"]],
                slot["condition"],
                caps.get(slot["model"]),
            )
            if digest(body) != key:
                raise ValueError("Materialized body differs from its scheduled request")
            bodies[key] = body
    return {"version": 1, "schedule_sha256": digest(schedule), "bodies": bodies}


def audit_prepared_requests(schedule, cohort, payload):
    handoff_policy = schedule.get("handoff_policy")
    if handoff_policy is None:
        return {}
    bodies = payload["bodies"]
    prepared, decoded, expected = {}, {}, {}
    for slot in schedule["slots"]:
        request = slot["request_sha256"]
        if request not in decoded:
            observation = request_observation(schedule["provider"], bodies[request])
            decoded[request] = observation, digest(observation)
        case_id = slot["case_id"]
        observation, fingerprint = decoded[request]
        if expected.setdefault(case_id, fingerprint) != fingerprint:
            raise ValueError("Prepared observations differ across attempts for one case")
        prepared.setdefault(case_id, observation)
    if decoded.keys() != bodies.keys():
        raise ValueError("Request payload includes unscheduled bodies")
    return audit_observation_projection(
        cohort, prepared, handoff_policy, schedule.get("distractor_policy")
    )


def prepare(manifest, cohort, plans, calibration, order_seed, destination):
    schedule = make_schedule(manifest, cohort, plans, calibration, order_seed)
    payload = requests_for(schedule, cohort)
    projection = audit_prepared_requests(schedule, cohort, payload)
    output = Path(destination)
    output.mkdir(mode=0o700, exist_ok=False)
    requests_path = output / "requests.json"
    write_json(output / "schedule.json", schedule)
    write_json(requests_path, payload)
    receipt = {
        "version": 1,
        "study_manifest_sha256": manifest["manifest_sha256"],
        "schedule_sha256": digest(schedule),
        "requests_sha256": sha256(requests_path.read_bytes()).hexdigest(),
        "scheduled_slots": len(schedule["slots"]),
        "distinct_bodies": len(payload["bodies"]),
        **projection,
        "execution_authorized": False,
        "api_calls_this_command": 0,
    }
    write_json(output / "receipt.json", receipt)
    return receipt


def summarize_order(schedule, model_count):
    conditions, models = defaultdict(Counter), defaultdict(Counter)
    slots = schedule["slots"]
    for slot in slots[::2]:
        conditions[slot["trial"]][slot["condition"]] += 1
    for slot in slots[:: (model_count * 2)]:
        models[slot["trial"]][slot["model"]] += 1
    return {
        "condition_first_counts_by_trial": {
            str(trial): dict(count) for trial, count in conditions.items()
        },
        "model_first_counts_by_trial": {
            str(trial): dict(count) for trial, count in models.items()
        },
    }


def audit(
    manifest,
    cohort,
    captures,
    calibration,
    schedule,
    schedule_sha256,
    requests_raw,
    requests_sha256,
    journal,
):
    if digest(schedule) != schedule_sha256:
        raise ValueError("Schedule differs from its recorded digest")
    if not isinstance(schedule, dict) or "order_seed" not in schedule:
        raise ValueError("Schedule must be a JSON object with order_seed")
    checked = check_captures(manifest, cohort, captures, calibration)
    plans = [plan for plan, _, _ in checked.values()]
    rebuilt = make_schedule(
        manifest, cohort, plans, calibration, schedule["order_seed"]
    )
    if digest(rebuilt) != schedule_sha256:
        raise ValueError("Schedule differs from the frozen plans and order seed")
    if sha256(requests_raw).hexdigest() != requests_sha256:
        raise ValueError("Request file differs from its recorded SHA-256")
    payload = requests_for(rebuilt, cohort)
    recorded = decode_json(requests_raw)
    if digest(recorded) != digest(payload):
        raise ValueError("Request file differs from the scheduled adapter bodies")
    projection = audit_prepared_requests(rebuilt, cohort, recorded)

    attempts = {}
    failed = 0
    for (model, condition), (_, transcript, validated) in checked.items():
        failed += validated[2]
        for row in transcript["records"]:
            attempts[model, condition, row["trial"], row["case_id"]] = row
    audit_journal(rebuilt, journal, attempts)
    model_count = len(manifest["design"]["models"])
    return {
        "version": 1,
        "method": METHOD,
        "provider": rebuilt["provider"],
        "source_kind": rebuilt["source_kind"],
        "study_manifest_sha256": manifest["manifest_sha256"],
        "schedule_sha256": schedule_sha256,
        "requests_sha256": requests_sha256,
        "journal_sha256": digest(journal),
        "plan_sha256": rebuilt["plan_sha256"],
        "transcript_sha256": {
            model: {
                condition: digest(checked[model, condition][1])
                for condition in manifest["design"]["conditions"]
            }
            for model in manifest["design"]["models"]
        },
        "verified_slots": len(rebuilt["slots"]),
        "failed_attempts": failed,
        "distinct_bodies": len(payload["bodies"]),
        **projection,
        **summarize_order(rebuilt, model_count),
        "provider_origin_verified": False,
        "journal_timestamps_authenticated": False,
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build, verify = commands.add_parser("prepare"), commands.add_parser("audit")
    for command in (build, verify):
        for field in ("manifest", "settings", "observations"):
            command.add_argument(f"--{field}", required=True)
        command.add_argument(
            "--calibration",
            nargs=3,
            action="append",
            required=True,
            metavar=("PLAN", "TRANSCRIPT", "FIT"),
        )
    build.add_argument("--plan", action="append", required=True)
    build.add_argument("--order-seed", type=int, required=True)
    build.add_argument("--private-directory", required=True)
    verify.add_argument(
        "--arm", nargs=2, action="append", required=True, metavar=("PLAN", "TRANSCRIPT")
    )
    for field in (
        "schedule",
        "schedule-sha256",
        "requests",
        "requests-sha256",
        "journal",
        "out",
    ):
        verify.add_argument(f"--{field}", required=True)
    args = parser.parse_args()
    try:
        manifest, settings = read_json(args.manifest), read_json(args.settings)
        calibration = [
            tuple(read_json(path) for path in arm) for arm in args.calibration
        ]
        verify_manifest(manifest, settings, calibration)
        cohort = load_observations(read_json_bytes(args.observations), manifest)
        if args.command == "prepare":
            receipt = prepare(
                manifest,
                cohort,
                (read_json(path) for path in args.plan),
                calibration,
                args.order_seed,
                args.private_directory,
            )
            print(receipt["schedule_sha256"])
        else:
            write_json(
                args.out,
                audit(
                    manifest,
                    cohort,
                    (tuple(read_json(path) for path in arm) for arm in args.arm),
                    calibration,
                    read_json(args.schedule),
                    args.schedule_sha256,
                    read_json_bytes(args.requests),
                    args.requests_sha256,
                    read_json(args.journal),
                ),
            )
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
