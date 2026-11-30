"""Read assistant decision text from saved, tool-free API response bodies."""

import re

OPENAI_FAILED = ("cancelled", "failed", "incomplete")
CLAUDE_FAILED = (
    "max_tokens",
    "model_context_window_exceeded",
    "pause_turn",
    "refusal",
    "stop_sequence",
    "tool_use",
)


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value)


def objects(value):
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("Invalid provider output structure")
    return value


def text_from_blocks(blocks, text_type, ignored_types):
    chunks = []
    for block in objects(blocks):
        kind = block.get("type")
        if kind in ignored_types:
            continue
        if kind != text_type:
            # Refusals and tool calls cannot supply a decision in this experiment.
            return None
        text = block.get("text")
        if not isinstance(text, str):
            raise TypeError("Invalid provider text block")
        chunks.append(text)
    return "".join(chunks) if chunks else None


def openai_text(body):
    if body.get("object") != "response":
        raise ValueError("Expected an OpenAI Responses API body")
    status = body.get("status")
    if status in OPENAI_FAILED:
        return None
    if status != "completed":
        raise ValueError("OpenAI response lacks a terminal status")
    parts = []
    for item in objects(body.get("output")):
        if item.get("type") == "reasoning":
            continue
        if item.get("type") != "message":
            return None
        if item.get("role") != "assistant":
            raise ValueError("Expected an assistant output message")
        if item.get("phase") == "commentary":
            continue
        if item.get("status") != "completed":
            return None
        text = text_from_blocks(item.get("content"), "output_text", ())
        if text is None:
            return None
        parts.append(text)
    return "".join(parts) if parts else None


def claude_text(body):
    if body.get("type") != "message" or body.get("role") != "assistant":
        raise ValueError("Expected a Claude Messages API body")
    reason = body.get("stop_reason")
    if reason in CLAUDE_FAILED:
        return None
    if reason != "end_turn":
        raise ValueError("Claude response lacks a supported terminal stop reason")
    return text_from_blocks(
        body.get("content"), "text", ("thinking", "redacted_thinking")
    )


def decode_body(body, provider, model):
    if not isinstance(body, dict) or not identifier(body.get("id")):
        raise ValueError("Provider response must include a valid body ID")
    if body.get("model") != model:
        raise ValueError("Response model differs from the planned model")
    decoder = {"openai": openai_text, "anthropic": claude_text}[provider]
    return body["id"], decoder(body)
