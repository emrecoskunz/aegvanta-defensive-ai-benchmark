"""Offline providers and request builders. No SDK, credential handling or network transport."""

import json
from importlib.resources import files
from typing import Protocol

from .dataset import LABELS
from .evidence import SCHEMA, applicable_signal, event_id

PROMPTS = json.loads(
    files(__package__).joinpath("prompts-v1.json").read_text(encoding="utf-8")
)["conditions"]


class Provider(Protocol):
    name: str

    def predict(self, observation: dict, condition: str) -> str: ...


def claim(predicate, *ids):
    return {"predicate": predicate, "evidence_ids": list(ids)}


class Baseline:
    name = "baseline"

    def predict(self, observation, condition):
        events = observation["evidence"]
        success = next(r for r in events if event_id(r) == 4624)
        claims = [claim("successful_logon", success["id"])]
        signals = []
        for record in events:
            signal = applicable_signal(success, record, observation["control_in_scope"])
            if signal:
                signals.append(signal)
                claims.append(claim(signal, success["id"], record["id"]))
        unique = set(signals)
        verdict = LABELS[2]
        if unique == {"control_permits_logon"}:
            verdict = LABELS[0]
        elif unique == {"control_restricts_logon"}:
            verdict = LABELS[1]
        return json.dumps({"decision": verdict, "confidence": 0.95, "claims": claims})


class Mock:
    """An intentionally poor fixture to exercise unsupported-assertion detection."""

    name = "mock"

    def predict(self, observation, condition):
        event = next(r for r in observation["evidence"] if event_id(r) == 4624)
        return json.dumps(
            {
                "decision": LABELS[1],
                "confidence": 0.9,
                "claims": [
                    claim("successful_logon", event["id"]),
                    claim("confirmed_compromise", event["id"]),
                ],
            }
        )


class OfflineOnly(RuntimeError):
    pass


class Adapter:
    def predict(self, observation, condition):
        raise OfflineOnly(
            "This release only builds requests. It has no remote transport."
        )


class OpenAIAdapter(Adapter):
    name = "openai"

    def request(self, model, observation, condition):
        return {
            "model": model,
            "instructions": PROMPTS[condition],
            "input": json.dumps(
                {"observation": observation, "output_schema": SCHEMA}, sort_keys=True
            ),
        }


class AnthropicAdapter(Adapter):
    name = "anthropic"

    def request(self, model, observation, condition):
        return {
            "model": model,
            "max_tokens": 1024,
            "system": PROMPTS[condition],
            "messages": [
                {
                    "role": "user",
                    "content": json.dumps(
                        {"observation": observation, "output_schema": SCHEMA},
                        sort_keys=True,
                    ),
                }
            ],
        }
