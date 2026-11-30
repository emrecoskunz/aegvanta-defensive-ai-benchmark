"""Prepare and score previously captured development transcripts offline."""

import argparse
import json
import re
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest, pilot_cases
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.metrics import summarize
from aegvanta_bench.providers import PROMPTS, AnthropicAdapter, Mock, OpenAIAdapter
from aegvanta_bench.run import protocol_hash
from aegvanta_bench.trials import cluster_intervals

ADAPTERS = {"anthropic": AnthropicAdapter, "openai": OpenAIAdapter}
SOURCE_KINDS = ("synthetic_fixture", "provider_export")
MAX_REPEATS = 20
MAX_OUTPUT_CHARS = 8192
PLAN_FIELDS = {
    "version",
    "partition",
    "source_kind",
    "capture_id",
    "provider",
    "model",
    "condition",
    "repeats",
    "protocol_sha256",
    "development_sha256",
    "prompt_sha256",
    "requests",
}


def object_with_fields(value, fields, name):
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"Invalid {name} fields")


def read_json(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return result

    def invalid_constant(_):
        raise ValueError("Nonfinite JSON constant")

    with Path(path).open("rb") as stream:
        limit = 200 * 1024 * 1024
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("Transcript artifact exceeds 200 MiB")
    return json.loads(
        content, object_pairs_hook=unique, parse_constant=invalid_constant
    )


def make_plan(source_kind, capture_id, provider, model, condition, repeats):
    if (
        source_kind not in SOURCE_KINDS
        or provider not in ADAPTERS
        or condition not in PROMPTS
    ):
        raise ValueError("Unsupported transcript source, provider or condition")
    if type(repeats) is not int or not 1 <= repeats <= MAX_REPEATS:
        raise ValueError(f"Repeats must be an integer from 1 to {MAX_REPEATS}")
    for value in (capture_id, model):
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:/-]{1,160}", value
        ):
            raise ValueError("Invalid capture ID or model")
    cases = pilot_cases("development")
    adapter = ADAPTERS[provider]()
    return {
        "version": 1,
        "partition": "pilot/development",
        "source_kind": source_kind,
        "capture_id": capture_id,
        "provider": provider,
        "model": model,
        "condition": condition,
        "repeats": repeats,
        "protocol_sha256": protocol_hash(),
        "development_sha256": digest(
            [(case.case_id, case.observation) for case in cases]
        ),
        "prompt_sha256": digest(PROMPTS[condition]),
        "requests": {
            case.case_id: digest(adapter.request(model, case.observation, condition))
            for case in cases
        },
    }


def verify_plan(plan):
    object_with_fields(plan, PLAN_FIELDS, "plan")
    expected = make_plan(
        *(
            plan[key]
            for key in (
                "source_kind",
                "capture_id",
                "provider",
                "model",
                "condition",
                "repeats",
            )
        )
    )
    if digest(expected) != digest(plan):
        raise ValueError("Plan does not match this benchmark and development partition")


def fixture_transcript(plan):
    verify_plan(plan)
    if plan["source_kind"] != "synthetic_fixture":
        raise ValueError("Fixture generation requires a synthetic plan")
    provider = Mock()
    records = [
        {
            "trial": trial,
            "case_id": case.case_id,
            "request_sha256": plan["requests"][case.case_id],
            "status": "response",
            "output": provider.predict(case.observation, plan["condition"]),
            "provider_request_id": None,
        }
        for trial in range(1, plan["repeats"] + 1)
        for case in pilot_cases("development")
    ]
    return {"version": 1, "plan_sha256": digest(plan), "records": records}


def score_transcript(plan, transcript):
    verify_plan(plan)
    object_with_fields(transcript, {"version", "plan_sha256", "records"}, "transcript")
    if type(transcript["version"]) is not int or transcript["version"] != 1:
        raise ValueError("Unsupported transcript version")
    if transcript["plan_sha256"] != digest(plan):
        raise ValueError("Transcript belongs to a different capture plan")
    cases = {case.case_id: case for case in pilot_cases("development")}
    repeats = range(1, plan["repeats"] + 1)
    records = transcript["records"]
    if not isinstance(records, list) or len(records) != len(cases) * len(repeats):
        raise ValueError("Transcript must account for every planned case and trial")

    outcomes = {}
    provider_ids = set()
    failed_attempts = 0
    for record in records:
        object_with_fields(
            record,
            {
                "trial",
                "case_id",
                "request_sha256",
                "status",
                "output",
                "provider_request_id",
            },
            "transcript record",
        )
        trial, case_id = record["trial"], record["case_id"]
        if (
            type(trial) is not int
            or trial not in repeats
            or not isinstance(case_id, str)
            or case_id not in cases
        ):
            raise ValueError("Unknown case or trial")
        key = trial, case_id
        if key in outcomes:
            raise ValueError("Duplicate case and trial")
        if record["request_sha256"] != plan["requests"][case_id]:
            raise ValueError("Request digest disagrees with the plan")

        is_response = record["status"] == "response"
        raw = record["output"]
        if is_response:
            if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
                raise ValueError("Response payload must be bounded JSON text")
        elif record["status"] != "failed" or raw is not None:
            raise ValueError("Failed attempts must have no response payload")
        else:
            failed_attempts += 1

        request_id = record["provider_request_id"]
        if plan["source_kind"] == "synthetic_fixture":
            if request_id is not None:
                raise ValueError(
                    "Synthetic fixtures cannot contain provider request IDs"
                )
        elif request_id is not None or is_response:
            if not isinstance(request_id, str) or not re.fullmatch(
                r"[A-Za-z0-9_.:-]{1,160}", request_id
            ):
                raise ValueError("Provider responses require a valid request ID")
            if request_id in provider_ids:
                raise ValueError("Duplicate provider request ID")
            provider_ids.add(request_id)

        outcomes[key] = adjudicate(cases[case_id], raw if is_response else "")

    trials = [[outcomes[trial, case_id] for case_id in cases] for trial in repeats]
    rows = [row for trial in trials for row in trial]
    return {
        "version": 1,
        "partition": plan["partition"],
        "source_kind": plan["source_kind"],
        "capture_id": plan["capture_id"],
        "provider": plan["provider"],
        "model": plan["model"],
        "condition": plan["condition"],
        "plan_sha256": digest(plan),
        "transcript_sha256": digest(transcript),
        "provider_origin_verified": False,
        "declared_provider_request_ids": len(provider_ids),
        "api_calls_this_command": 0,
        "funding_receipts_posted": 0,
        "failed_attempts": failed_attempts,
        "metrics": summarize(rows),
        "trials": [
            {"trial": index, "metrics": summarize(trial)}
            for index, trial in enumerate(trials, 1)
        ],
        "cluster_intervals": cluster_intervals(trials),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--source-kind", required=True, choices=SOURCE_KINDS)
    plan.add_argument("--capture-id", required=True)
    plan.add_argument("--provider", required=True, choices=ADAPTERS)
    plan.add_argument("--model", required=True)
    plan.add_argument("--condition", required=True, choices=PROMPTS)
    plan.add_argument("--repeats", default=1, type=int)
    fixture = sub.add_parser("fixture")
    score = sub.add_parser("score")
    score.add_argument("--transcript", required=True)
    for command in (fixture, score):
        command.add_argument("--plan", required=True)
    for command in (plan, fixture, score):
        command.add_argument("--out", required=True)

    args = parser.parse_args()
    try:
        if args.command == "plan":
            result = make_plan(
                args.source_kind,
                args.capture_id,
                args.provider,
                args.model,
                args.condition,
                args.repeats,
            )
        elif args.command == "fixture":
            result = fixture_transcript(read_json(args.plan))
        else:
            result = score_transcript(read_json(args.plan), read_json(args.transcript))
        write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
