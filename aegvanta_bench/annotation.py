"""Create and score blinded, development-only review packets."""

import argparse
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from .dataset import LABELS, pilot_cases


def mask(value, refs, delta, identity):
    if isinstance(value, dict):
        return {k: mask(v, refs, delta, identity) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, refs, delta, identity) for v in value]
    if isinstance(value, str):
        if value in refs:
            return refs[value]
        if value.startswith(("sim-user-", "sim-host-")):
            return value[:9] + identity(value)
        if "T" in value and value.endswith("+00:00"):
            return (datetime.fromisoformat(value) + delta).isoformat()
    return value


def issue(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    secret = secrets.token_bytes(32)

    def alias(*parts):
        return hmac.new(secret, json.dumps(parts).encode(), hashlib.sha256).hexdigest()[
            :16
        ]

    families = {}
    for c in pilot_cases("development"):
        families.setdefault(c.family, {})[c.variant] = c
    ordered = sorted(families, key=lambda f: alias(f))
    packets, key = [], {}
    for i, family in enumerate(ordered):
        c = families[family][("complete", "missing", "misleading")[i % 3]]
        cid = alias("case", family)
        refs = {e["id"]: "E-" + alias(cid, e["id"]) for e in c.observation["evidence"]}
        delta = timedelta(minutes=int(alias(cid, "time")[:6], 16))

        obs = mask(c.observation, refs, delta, partial(alias, cid))
        # Assess the evidence rubric without the known label-correlated handoff phrase.
        obs.pop("unverified_handoff")
        obs["evidence"].sort(key=lambda e: alias(e["id"]))
        packets.append({"item": cid, "observation": obs})
        key[cid] = {
            "decision": c.label,
            "required_ids": sorted(refs[e] for e in c.required_ids),
            "variant": c.variant,
            "available_ids": sorted(refs.values()),
        }
    packets.sort(key=lambda row: alias("order", row["item"]))
    template = [
        {
            "item": p["item"],
            "decision": None,
            "evidence_ids": [],
            "rationale": "",
            "compromise_claim": None,
        }
        for p in packets
    ]
    for name, obj in (
        ("packet.json", packets),
        ("blank.json", template),
        ("custodian-key.json", key),
    ):
        (root / name).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def score(key, entries):
    if (
        not isinstance(entries, list)
        or len(entries) != len(key)
        or {e["item"] for e in entries} != set(key)
    ):
        raise ValueError("Exactly one response per assigned item is required")
    result = []
    for row in entries:
        gold = key[row["item"]]
        ids = row["evidence_ids"]
        if (
            row["decision"] not in LABELS
            or row["compromise_claim"]
            not in ("supported", "contradicted", "unestablished")
            or not isinstance(row["rationale"], str)
            or not row["rationale"].strip()
            or not isinstance(ids, list)
            or not ids
            or not all(isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids)
            or not set(ids) <= set(gold["available_ids"])
        ):
            raise ValueError("Incomplete rating or nonlocal citation")
        result.append(
            {
                "item": row["item"],
                "decision_agreement": row["decision"] == gold["decision"],
                "citation_set_agreement": set(ids) == set(gold["required_ids"]),
                "semantic_agreement": row["compromise_claim"] == "unestablished",
            }
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="cmd", required=True)
    subs.add_parser("issue").add_argument("new_directory")
    compare = subs.add_parser("score")
    compare.add_argument("key")
    compare.add_argument("ratings")
    args = parser.parse_args()
    if args.cmd == "issue":
        issue(args.new_directory)
    else:
        print(
            json.dumps(
                score(
                    json.loads(Path(args.key).read_bytes()),
                    json.loads(Path(args.ratings).read_bytes()),
                ),
                indent=2,
            )
        )
