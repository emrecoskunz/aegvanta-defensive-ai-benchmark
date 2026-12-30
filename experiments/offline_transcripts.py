"""Prepare public pilot capture plans and replay saved transcripts offline."""

import argparse
import json
import re
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import digest, pilot_cases
from aegvanta_bench.evidence import adjudicate
from aegvanta_bench.metrics import summarize
from aegvanta_bench.providers import PROMPTS, AnthropicAdapter, Mock, OpenAIAdapter
from aegvanta_bench.run import protocol_hash
from aegvanta_bench.trials import cluster_intervals
from experiments.frozen_observations import (
    BALANCED_DISTRACTORS,
    BALANCED_HANDOFF,
    request_observations,
)
from experiments.provider_capture import decode_body, failure_reason, identifier
from experiments.request_projection_audit import audit_observation_projection

ADAPTERS = {"anthropic": AnthropicAdapter, "openai": OpenAIAdapter}
OUTPUT_FIELDS = {"openai": "max_output_tokens", "anthropic": "max_tokens"}
MIN_OUTPUT_TOKENS = {"openai": 16, "anthropic": 1}
SOURCE_KINDS = ("synthetic_fixture", "provider_export")
MAX_REPEATS = 20
MAX_OUTPUT_CHARS = 8192
PAIRED_CONDITIONS = ("standard", "grounded")
PARTITION_DIGESTS = {
    "development": "development_sha256",
    "calibration": "calibration_sha256",
}
MATCHED_PLAN_FIELDS = (
    "partition",
    "provider",
    "model",
    "source_kind",
    "repeats",
    "protocol_sha256",
    "development_sha256",
)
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
    "prompt_sha256",
    "requests",
}


def object_with_fields(value, fields, name):
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"Invalid {name} fields")


def decode_json(content):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return result

    def invalid_constant(_):
        raise ValueError("Nonfinite JSON constant")

    return json.loads(
        content, object_pairs_hook=unique, parse_constant=invalid_constant
    )


def read_json_bytes(path):
    with Path(path).open("rb") as stream:
        limit = 200 * 1024 * 1024
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError("JSON artifact exceeds 200 MiB")
    return content


def read_json(path):
    return decode_json(read_json_bytes(path))


def validate_output_token_cap(provider, cap):
    minimum = MIN_OUTPUT_TOKENS[provider]
    if type(cap) is not int or cap < minimum:
        raise ValueError(
            f"{provider} output token cap must be an integer of at least {minimum}"
        )


def request_body(provider, model, observation, condition, output_token_cap=None):
    body = ADAPTERS[provider]().request(model, observation, condition)
    if output_token_cap is not None:
        validate_output_token_cap(provider, output_token_cap)
        body[OUTPUT_FIELDS[provider]] = output_token_cap
    return body


def request_observation(provider, body):
    if provider == "openai":
        content = body["input"]
    elif provider == "anthropic":
        content = body["messages"][0]["content"]
    else:
        raise ValueError("Unsupported provider for request projection")
    return decode_json(content)["observation"]


def pilot_request_observations(cases, handoff_policy, *, distractor_policy=None):
    return request_observations(
        ((case.case_id, case.family, case.observation) for case in cases),
        handoff_policy,
        distractor_policy=distractor_policy,
    )


def pilot_request_bodies(
    cases, provider, model, condition, output_token_cap, handoff_policy, distractor_policy
):
    observations = pilot_request_observations(
        cases, handoff_policy, distractor_policy=distractor_policy
    )
    bodies = {
        case_id: request_body(provider, model, observation, condition, output_token_cap)
        for case_id, observation in observations.items()
    }
    if handoff_policy is not None:
        cohort = {
            case.case_id: {"family": case.family, "observation": case.observation}
            for case in cases
        }
        prepared = {
            case_id: request_observation(provider, body) for case_id, body in bodies.items()
        }
        audit_observation_projection(cohort, prepared, handoff_policy, distractor_policy)
    return bodies


def make_plan(
    source_kind,
    capture_id,
    provider,
    model,
    condition,
    repeats,
    *,
    partition="development",
    output_token_cap=None,
    handoff_policy=None,
    distractor_policy=None,
):
    if partition not in PARTITION_DIGESTS:
        raise ValueError("Capture plans require a public pilot partition")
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
    cases = pilot_cases(partition)
    cap = {} if output_token_cap is None else {"output_token_cap": output_token_cap}
    if handoff_policy is not None and not cap:
        raise ValueError("A handoff policy requires an explicit output token cap")
    if distractor_policy is not None and handoff_policy is None:
        raise ValueError("A distractor policy requires a handoff policy")
    bodies = pilot_request_bodies(
        cases, provider, model, condition, output_token_cap, handoff_policy, distractor_policy
    )
    version = 2 if cap else 1
    if handoff_policy is not None:
        version = 3
    if distractor_policy is not None:
        version = 4
    return {
        "version": version,
        **cap,
        **({"handoff_policy": handoff_policy} if handoff_policy is not None else {}),
        **({"distractor_policy": distractor_policy} if distractor_policy is not None else {}),
        "partition": f"pilot/{partition}",
        "source_kind": source_kind,
        "capture_id": capture_id,
        "provider": provider,
        "model": model,
        "condition": condition,
        "repeats": repeats,
        "protocol_sha256": protocol_hash(),
        PARTITION_DIGESTS[partition]: digest(
            [(case.case_id, case.observation) for case in cases]
        ),
        "prompt_sha256": digest(PROMPTS[condition]),
        "requests": {case_id: digest(body) for case_id, body in bodies.items()},
    }


def verify_plan(plan, *, partition="development"):
    if partition not in PARTITION_DIGESTS:
        raise ValueError("Capture plans require a public pilot partition")
    fields = PLAN_FIELDS | {PARTITION_DIGESTS[partition]}
    version = plan.get("version") if isinstance(plan, dict) else None
    if version in (2, 3, 4):
        fields.add("output_token_cap")
    if version in (3, 4):
        fields.add("handoff_policy")
    if version == 4:
        fields.add("distractor_policy")
    object_with_fields(plan, fields, "plan")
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
        ),
        partition=partition,
        output_token_cap=plan.get("output_token_cap"),
        handoff_policy=plan.get("handoff_policy"),
        distractor_policy=plan.get("distractor_policy"),
    )
    if digest(expected) != digest(plan):
        raise ValueError(
            f"Plan does not match this benchmark and {partition} partition"
        )


def check_plan_pair(standard, grounded):
    if not isinstance(standard, dict) or not isinstance(grounded, dict):
        raise ValueError("Comparison plans must be JSON objects")
    if (standard.get("condition"), grounded.get("condition")) != PAIRED_CONDITIONS:
        raise ValueError("Supply standard and grounded captures in that order")
    if (
        not isinstance(standard.get("capture_id"), str)
        or not isinstance(grounded.get("capture_id"), str)
        or standard["capture_id"] == grounded["capture_id"]
    ):
        raise ValueError("Use separate capture IDs for the two conditions")
    for key in MATCHED_PLAN_FIELDS:
        if (
            key not in standard
            or key not in grounded
            or standard[key] != grounded[key]
        ):
            raise ValueError(f"Comparison plans disagree on {key}")
    if standard.get("output_token_cap") != grounded.get("output_token_cap"):
        raise ValueError("Comparison plans disagree on output_token_cap")
    if standard.get("handoff_policy") != grounded.get("handoff_policy"):
        raise ValueError("Comparison plans disagree on handoff_policy")
    if standard.get("distractor_policy") != grounded.get("distractor_policy"):
        raise ValueError("Comparison plans disagree on distractor_policy")


def pilot_requests(plan, *, partition="development"):
    verify_plan(plan, partition=partition)
    bodies = pilot_request_bodies(
        pilot_cases(partition),
        plan["provider"],
        plan["model"],
        plan["condition"],
        plan.get("output_token_cap"),
        plan.get("handoff_policy"),
        plan.get("distractor_policy"),
    )
    if {case_id: digest(body) for case_id, body in bodies.items()} != plan["requests"]:
        raise ValueError("Prepared pilot bodies differ from the capture plan")
    return {"version": 1, "plan_sha256": digest(plan), "bodies": bodies}


def check_disjoint_request_ids(standard, grounded):
    def assigned(transcript):
        return {
            row["provider_request_id"]
            for row in transcript["records"]
            if row["provider_request_id"] is not None
        }

    if assigned(standard) & assigned(grounded):
        raise ValueError("The capture arms reuse a provider request ID")


def fixture_transcript(plan, *, partition="development"):
    verify_plan(plan, partition=partition)
    if plan["source_kind"] != "synthetic_fixture":
        raise ValueError("Fixture generation requires a synthetic plan")
    provider = Mock()
    observations = pilot_request_observations(
        pilot_cases(partition), plan.get("handoff_policy"),
        distractor_policy=plan.get("distractor_policy"),
    )
    records = [
        {
            "trial": trial,
            "case_id": case_id,
            "request_sha256": plan["requests"][case_id],
            "status": "response",
            "output": provider.predict(observation, plan["condition"]),
            "provider_request_id": None,
        }
        for trial in range(1, plan["repeats"] + 1)
        for case_id, observation in observations.items()
    ]
    return {"version": 1, "plan_sha256": digest(plan), "records": records}


def scoring_text(raw):
    """Preserve acquisition failures and skip parsing oversized completed answers."""
    if raw is not None and len(raw) > MAX_OUTPUT_CHARS:
        return ""
    return raw


def validate_transcript(plan, transcript):
    object_with_fields(transcript, {"version", "plan_sha256", "records"}, "transcript")
    if type(transcript["version"]) is not int or transcript["version"] != 1:
        raise ValueError("Unsupported transcript version")
    if transcript["plan_sha256"] != digest(plan):
        raise ValueError("Transcript belongs to a different capture plan")
    requests = plan["requests"]
    repeats = range(1, plan["repeats"] + 1)
    records = transcript["records"]
    if not isinstance(records, list) or len(records) != len(requests) * len(repeats):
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
            or case_id not in requests
        ):
            raise ValueError("Unknown case or trial")
        key = trial, case_id
        if key in outcomes:
            raise ValueError("Duplicate case and trial")
        if record["request_sha256"] != requests[case_id]:
            raise ValueError("Request digest disagrees with the plan")

        is_response = record["status"] == "response"
        raw = record["output"]
        if is_response:
            if not isinstance(raw, str):
                raise ValueError("Response payload must be text")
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
            if not identifier(request_id):
                raise ValueError("Provider responses require a valid request ID")
            if request_id in provider_ids:
                raise ValueError("Duplicate provider request ID")
            provider_ids.add(request_id)

        outcomes[key] = scoring_text(raw) if is_response else ""

    return outcomes, len(provider_ids), failed_attempts


def normalize_capture(plan, capture, *, partition="development"):
    verify_plan(plan, partition=partition)
    return normalize_capture_records(plan, capture)


def normalize_capture_records(plan, capture):
    """Decode saved bodies after the caller rebuilds and verifies the capture plan."""
    object_with_fields(capture, {"version", "plan_sha256", "records"}, "capture")
    if type(capture["version"]) is not int or capture["version"] != 1:
        raise ValueError("Unsupported capture version")
    if capture["plan_sha256"] != digest(plan):
        raise ValueError("Capture belongs to a different capture plan")
    captured = capture["records"]
    if (
        not isinstance(captured, list)
        or len(captured) != len(plan["requests"]) * plan["repeats"]
    ):
        raise ValueError("Capture must account for every planned case and trial")

    body_ids = set()
    records = []
    for row in captured:
        object_with_fields(
            row,
            {"trial", "case_id", "request", "provider_request_id", "response"},
            "capture record",
        )
        if not isinstance(row["request"], dict):
            raise TypeError("Expected the saved JSON request object")
        body = row["response"]
        output = None
        if body is not None:
            if plan["source_kind"] == "provider_export" and not identifier(
                row["provider_request_id"]
            ):
                raise ValueError("Saved provider bodies require the HTTP request ID")
            body_id, output = decode_body(body, plan["provider"], plan["model"])
            if body_id in body_ids:
                raise ValueError("Duplicate provider response body ID")
            body_ids.add(body_id)
        records.append(
            {
                "trial": row["trial"],
                "case_id": row["case_id"],
                "request_sha256": digest(row["request"]),
                "status": "failed" if output is None else "response",
                "output": output,
                "provider_request_id": row["provider_request_id"],
            }
        )

    transcript = {
        "version": 1,
        "plan_sha256": capture["plan_sha256"],
        "records": records,
    }
    validate_transcript(plan, transcript)
    return transcript


def capture_failure_details(plan, raw, capture_sha256, transcript):
    """Return the aggregate audit, private failure slots and saved response IDs."""
    if sha256(raw).hexdigest() != capture_sha256:
        raise ValueError("Capture file differs from its recorded SHA-256")
    capture = decode_json(raw)
    rebuilt = normalize_capture_records(plan, capture)
    validate_transcript(plan, transcript)
    observed = {(row["trial"], row["case_id"]): row for row in transcript["records"]}
    if any(observed[row["trial"], row["case_id"]] != row for row in rebuilt["records"]):
        raise ValueError("Transcript does not match the normalized captured bodies")
    provider = plan["provider"]
    failed_slots = {
        (normalized["trial"], normalized["case_id"]): failure_reason(
            provider, saved["response"]
        )
        for saved, normalized in zip(
            capture["records"], rebuilt["records"], strict=True
        )
        if normalized["status"] == "failed"
    }
    failures = Counter(failed_slots.values())
    limits = Counter(
        row["request"].get(OUTPUT_FIELDS[provider]) for row in capture["records"]
    )
    report = {
        "version": 1,
        "analysis": "declared_capture_failures",
        "source_kind": plan["source_kind"],
        "provider": provider,
        "model": plan["model"],
        "condition": plan["condition"],
        "plan_sha256": digest(plan),
        "capture_sha256": capture_sha256,
        "transcript_sha256": digest(transcript),
        "scheduled_slots": len(rebuilt["records"]),
        "failed_attempts": failures.total(),
        "failed_attempts_by_reason": dict(failures),
        "request_caps_by_attempt": [
            {"output_token_cap": cap, "attempts": limits[cap]}
            for cap in sorted(limits, key=lambda cap: (cap is not None, cap))
        ],
        "provider_origin_verified": False,
        "api_calls_this_command": 0,
    }
    response_ids = {
        row["response"]["id"]
        for row in capture["records"]
        if row["response"] is not None
    }
    return report, failed_slots, response_ids


def audit_capture_failures(plan, raw, capture_sha256, transcript):
    report, _, _ = capture_failure_details(plan, raw, capture_sha256, transcript)
    return report


def adjudicated_trials(plan, transcript, *, partition="development"):
    verify_plan(plan, partition=partition)
    outcomes, provider_id_count, failed_attempts = validate_transcript(plan, transcript)
    cases = {case.case_id: case for case in pilot_cases(partition)}
    if "distractor_policy" in plan:
        observations = pilot_request_observations(
            cases.values(), plan["handoff_policy"],
            distractor_policy=plan["distractor_policy"],
        )
        cases = {
            case_id: replace(case, observation=observations[case_id])
            for case_id, case in cases.items()
        }
    repeats = range(1, plan["repeats"] + 1)

    trials = [
        [adjudicate(case, outcomes[trial, case_id]) for case_id, case in cases.items()]
        for trial in repeats
    ]
    return trials, provider_id_count, failed_attempts


def score_transcript(plan, transcript):
    trials, provider_id_count, failed_attempts = adjudicated_trials(plan, transcript)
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
        "declared_provider_request_ids": provider_id_count,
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
    plan.add_argument("--output-token-cap", type=int)
    plan.add_argument("--handoff-policy", choices=(BALANCED_HANDOFF,))
    plan.add_argument("--distractor-policy", choices=(BALANCED_DISTRACTORS,))
    requests = sub.add_parser("requests")
    fixture = sub.add_parser("fixture")
    normalize = sub.add_parser("normalize")
    normalize.add_argument("--capture", required=True)
    failures = sub.add_parser("failure-counts")
    failures.add_argument("--capture", required=True)
    failures.add_argument("--capture-sha256", required=True)
    failures.add_argument("--transcript", required=True)
    score = sub.add_parser("score")
    score.add_argument("--transcript", required=True)
    for command in (requests, fixture, normalize, failures, score):
        command.add_argument("--plan", required=True)
    for command in (plan, requests, fixture, normalize, failures):
        command.add_argument(
            "--partition", choices=PARTITION_DIGESTS, default="development"
        )
    for command in (plan, requests, fixture, normalize, failures, score):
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
                partition=args.partition,
                output_token_cap=args.output_token_cap,
                handoff_policy=args.handoff_policy,
                distractor_policy=args.distractor_policy,
            )
        elif args.command == "requests":
            result = pilot_requests(read_json(args.plan), partition=args.partition)
        elif args.command == "fixture":
            result = fixture_transcript(read_json(args.plan), partition=args.partition)
        elif args.command == "normalize":
            result = normalize_capture(
                read_json(args.plan), read_json(args.capture), partition=args.partition
            )
        elif args.command == "failure-counts":
            capture_plan = read_json(args.plan)
            verify_plan(capture_plan, partition=args.partition)
            result = audit_capture_failures(
                capture_plan,
                read_json_bytes(args.capture),
                args.capture_sha256,
                read_json(args.transcript),
            )
        else:
            result = score_transcript(read_json(args.plan), read_json(args.transcript))
        write_json(args.out, result)
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
