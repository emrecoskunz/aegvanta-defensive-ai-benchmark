"""Bind a provider study to its public protocol and saved pilot calibration."""

import argparse
import json
import re
from datetime import datetime
from importlib.resources import files
from itertools import product
from pathlib import Path

from aegvanta_bench.__main__ import write_json
from aegvanta_bench.dataset import CONFIG, canonical, digest, pilot_cases
from aegvanta_bench.providers import PROMPTS
from aegvanta_bench.run import protocol_hash
from experiments.capture_calibration import fit_capture
from experiments.frozen_observations import (
    BALANCED_DISTRACTORS,
    BALANCED_HANDOFF,
    normalized_time,
)
from experiments.offline_transcripts import (
    SOURCE_KINDS,
    object_with_fields,
    read_json,
    read_json_bytes,
    validate_output_token_cap,
)
from experiments.study_budget import plan_study

SETTINGS_FIELDS = {
    "version",
    "study_id",
    "profile",
    "source_kind",
    "recorded_at_utc",
    "evaluator_revision",
    "calibration_repeats",
    "custody",
    "semantic_review_plan_sha256",
}
CUSTODY_FIELDS = {
    "custodian_record_sha256",
    "seed_commitment_sha256",
    "observations_sha256",
    "references_sha256",
}
PREREG_FIELDS = ("primary", "companion_endpoint", "secondary", "unit", "interval")
DESIGN_FIELDS = (
    "models",
    "conditions",
    "variants",
    "held_out_family_count",
    "repeats",
    "main_calls",
    "calibration",
    "calls_before_retry_reserve",
    "public_design_sha256",
    "planning_scope_sha256",
)
GUIDES = ("docs/annotation.md", "docs/claim-review.md")
COMPANION_SOURCES = (
    "acquisition_order.py",
    "calibration_family_risk.py",
    "calibration_sensitivity.py",
    "case_review_receipt.py",
    "capture_calibration.py",
    "claim_review.py",
    "claim_review_adjudication.py",
    "custodian_export.py",
    "frozen_acquisition.py",
    "frozen_families.py",
    "frozen_failure_comparison.py",
    "frozen_claim_review.py",
    "frozen_observations.py",
    "frozen_study.py",
    "frozen_usage.py",
    "ledger_integrity.py",
    "offline_transcripts.py",
    "paired_comparison.py",
    "pilot_review_form.html",
    "pilot_review_form.py",
    "provider_capture.py",
    "request_budget.py",
    "request_projection_audit.py",
    "review_intervals.py",
    "study_budget.py",
    "study_evidence.py",
    "study_manifest.py",
    "usage_reconciliation.py",
)


def check_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError("Invalid study settings fields")
    version = settings.get("version")
    if type(version) is not int or version not in (1, 2, 3, 4):
        raise ValueError("Unsupported study settings version")
    fields = set(SETTINGS_FIELDS)
    if version >= 2:
        fields.add("output_token_caps")
    if version >= 3:
        fields.add("handoff_policy")
    if version == 4:
        fields.add("distractor_policy")
    object_with_fields(settings, fields, "study settings")
    if version >= 3 and settings["handoff_policy"] != BALANCED_HANDOFF:
        raise ValueError("Unsupported study handoff policy")
    if version == 4 and settings["distractor_policy"] != BALANCED_DISTRACTORS:
        raise ValueError("Unsupported study distractor policy")
    if not isinstance(settings["profile"], str) or settings["profile"] not in CONFIG["experiments"]:
        raise ValueError("Unknown study profile")
    if not isinstance(settings["source_kind"], str) or settings["source_kind"] not in SOURCE_KINDS:
        raise ValueError("Unknown study capture source")
    if not isinstance(settings["study_id"], str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}", settings["study_id"]
    ):
        raise ValueError("Invalid study ID")
    if not isinstance(settings["evaluator_revision"], str) or not re.fullmatch(
        r"[0-9a-f]{40}", settings["evaluator_revision"]
    ):
        raise ValueError("An exact evaluator Git revision is required")
    stamp = settings["recorded_at_utc"]
    if not isinstance(stamp, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp
    ):
        raise ValueError("Declared study timestamp must use UTC YYYY-MM-DDTHH:MM:SSZ")
    datetime.fromisoformat(stamp.removesuffix("Z") + "+00:00")
    custody = settings["custody"]
    object_with_fields(custody, CUSTODY_FIELDS, "dataset custody")
    for value in (*custody.values(), settings["semantic_review_plan_sha256"]):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Declared commitments must be lowercase SHA-256 digests")
    if custody["observations_sha256"] == custody["references_sha256"]:
        raise ValueError("Observation and reference commitments must be distinct")
    if version >= 2:
        provider = settings["profile"]
        caps = settings["output_token_caps"]
        models = plan_study(provider)["models"]
        object_with_fields(caps, set(models), "model output token caps")
        for cap in caps.values():
            validate_output_token_cap(provider, cap)


def calibration_index(settings, design, sources):
    arms = tuple(product(design["models"], design["conditions"]))
    indexed = {}
    capture_ids = set()
    request_ids = set()
    caps = settings.get("output_token_caps", {})
    for plan, transcript, supplied_fit in sources:
        fit = fit_capture(plan, transcript)
        arm = (fit["model"], fit["condition"])
        if arm not in arms or arm in indexed:
            raise ValueError(
                "Supply one calibration capture for each registered model and condition"
            )
        if (
            fit["provider"] != settings["profile"]
            or fit["source_kind"] != settings["source_kind"]
            or fit["trial_count"] != settings["calibration_repeats"]
        ):
            raise ValueError(
                "Calibration provider, source or repeat count differs from the study"
            )
        if plan.get("output_token_cap") != caps.get(fit["model"]):
            raise ValueError("Calibration output token cap differs from the study")
        if plan.get("handoff_policy") != settings.get("handoff_policy"):
            raise ValueError("Calibration handoff policy differs from the study")
        if plan.get("distractor_policy") != settings.get("distractor_policy"):
            raise ValueError("Calibration distractor policy differs from the study")
        if digest(fit) != digest(supplied_fit):
            raise ValueError(
                "Fit receipt differs from its validated calibration artifacts"
            )
        if fit["capture_id"] in capture_ids:
            raise ValueError("Study arms reuse a calibration capture ID")
        capture_ids.add(fit["capture_id"])
        assigned = {
            row["provider_request_id"]
            for row in transcript["records"]
            if row["provider_request_id"] is not None
        }
        if assigned & request_ids:
            raise ValueError("Study arms reuse a provider request ID")
        request_ids.update(assigned)
        indexed[arm] = {
            "model": fit["model"],
            "condition": fit["condition"],
            "threshold": fit["in_sample"]["threshold"],
            "fit_sha256": digest(fit),
            "calibration_sha256": fit["calibration_sha256"],
            "plan_sha256": fit["plan_sha256"],
            "transcript_sha256": fit["transcript_sha256"],
        }
    if set(indexed) != set(arms):
        raise ValueError("Study calibration coverage is incomplete")
    return [indexed[arm] for arm in arms]


def build_manifest(settings, sources):
    check_settings(settings)
    repeats = settings["calibration_repeats"]
    design = plan_study(settings["profile"], calibration_repeats=repeats)
    if repeats == 0:
        raise ValueError(
            "A study manifest requires a positive calibration repeat count"
        )
    calibrations = calibration_index(settings, design, sources)
    raw_prereg = (
        files("aegvanta_bench").joinpath("prereg-v1.json").read_text(encoding="utf-8")
    )
    prereg = json.loads(raw_prereg)
    directory = Path(__file__).resolve().parent
    manifest = {
        "version": 1,
        "purpose": "provider_study_preflight",
        "settings": {**settings, "custody": dict(settings["custody"])},
        "design": {key: design[key] for key in DESIGN_FIELDS},
        "evaluator_protocol_sha256": protocol_hash(),
        "companion_source_sha256": digest(
            {
                name: (directory / name).read_text(encoding="utf-8")
                for name in COMPANION_SOURCES
            }
        ),
        "preregistration_sha256": digest(prereg),
        "metrics": {key: prereg[key] for key in PREREG_FIELDS},
        "prompts_sha256": {name: digest(text) for name, text in PROMPTS.items()},
        "review_guides_sha256": {
            name: digest((directory.parent / name).read_text(encoding="utf-8"))
            for name in GUIDES
        },
        "calibration": calibrations,
        "verification": {
            "provider_origin_verified": False,
            "independent_review_verified": False,
            "custody_verified": False,
            "execution_authorized": False,
            "api_calls_this_command": 0,
            "held_out_cases_loaded": 0,
        },
    }
    if "output_token_caps" in settings:
        manifest["settings"]["output_token_caps"] = dict(settings["output_token_caps"])
    return {**manifest, "manifest_sha256": digest(manifest)}


def verify_manifest(manifest, settings, sources):
    expected = build_manifest(settings, sources)
    if digest(manifest) != digest(expected):
        raise ValueError(
            "Manifest differs from the current protocol and supplied pilot artifacts"
        )
    return expected["manifest_sha256"]


def check_manifest_digest(manifest):
    if not isinstance(manifest, dict) or "manifest_sha256" not in manifest:
        raise ValueError("Study manifest must be a JSON object with manifest_sha256")
    content = {
        key: value for key, value in manifest.items() if key != "manifest_sha256"
    }
    if digest(content) != manifest["manifest_sha256"]:
        raise ValueError("Study manifest digest differs from its declared content")


def observation_identities(rows):
    identities = {"family": set(), "case": set(), "evidence": set()}
    for row in rows:
        identities["family"].add(row["family"])
        identities["case"].add(row["case_id"])
        identities["evidence"].update(
            event["id"] for event in row["observation"]["evidence"]
        )
    return identities


def event_content(event):
    content = {key: value for key, value in event.items() if key != "id"}
    content["timestamp"] = normalized_time(content["timestamp"])
    if content["source"] == "wazuh":
        data = content["data"].copy()
        for field in ("valid_from", "valid_until"):
            data[field] = normalized_time(data[field])
        content["data"] = data
    return content


def observation_contents(rows):
    contents = set()
    for row in rows:
        observation = row["observation"]
        events = [event_content(event) for event in observation["evidence"]]
        # An unverified handoff and record order do not change the underlying telemetry.
        contents.add(
            digest(observation["control_in_scope"], sorted(events, key=canonical))
        )
    return contents


def check_observation_separation(manifests, paths):
    # The observation verifier shares manifest validation with frozen scoring.
    from experiments.frozen_study import load_observations

    kinds = {manifest["settings"]["source_kind"] for manifest in manifests.values()}
    if len(kinds) != 1:
        raise ValueError("Observation separation requires matching capture sources")
    source_kind = kinds.pop()
    for profile, manifest in manifests.items():
        design = plan_study(
            profile, calibration_repeats=manifest["settings"]["calibration_repeats"]
        )
        if digest(manifest["design"]) != digest(
            {key: design[key] for key in DESIGN_FIELDS}
        ):
            raise ValueError(
                "Observations require the registered provider study designs"
            )

    pilot_rows = [
        {
            "family": case.family,
            "case_id": case.case_id,
            "observation": case.observation,
        }
        for partition in ("development", "calibration")
        for case in pilot_cases(partition)
    ]
    pilot = observation_identities(pilot_rows)
    pilot_contents = observation_contents(pilot_rows)
    checked = {}
    contents_by_profile = {}
    seen = {kind: set() for kind in pilot}
    for (profile, manifest), path in zip(manifests.items(), paths, strict=True):
        rows = load_observations(read_json_bytes(path), manifest)
        identities = observation_identities(rows.values())
        family_count = len(identities["family"])
        if (
            source_kind == "provider_export"
            and family_count != manifest["design"]["held_out_family_count"]
        ):
            raise ValueError(
                "Observation family count differs from the registered design"
            )
        for kind, values in identities.items():
            if values & pilot[kind]:
                raise ValueError(f"Study observations reuse a public pilot {kind} ID")
            if values & seen[kind]:
                raise ValueError(f"Provider studies reuse an observation {kind} ID")
            seen[kind].update(values)
        contents_by_profile[profile] = observation_contents(rows.values())
        checked[profile] = {
            "observations_sha256": manifest["settings"]["custody"][
                "observations_sha256"
            ],
            "family_count": family_count,
            "case_count": len(identities["case"]),
            "distinct_evidence_ids": len(identities["evidence"]),
            "distinct_observation_contents": len(contents_by_profile[profile]),
        }
    pilot_overlap = {
        f"{profile}_public_pilot": len(contents & pilot_contents)
        for profile, contents in contents_by_profile.items()
    }
    between_studies = len(
        contents_by_profile["openai"] & contents_by_profile["anthropic"]
    )
    if source_kind == "provider_export":
        if any(pilot_overlap.values()):
            raise ValueError("Study observations repeat public pilot content")
        if between_studies:
            raise ValueError("Provider studies repeat observation content")
    return {
        "source_kind": source_kind,
        "registered_family_membership_verified": source_kind == "provider_export",
        "observation_identifiers_disjoint": True,
        "disjoint_from_public_pilot_identifiers": True,
        "observation_content_time_basis": "utc_instant",
        "observation_content_disjoint": not (
            any(pilot_overlap.values()) or between_studies
        ),
        "observation_content_overlap_counts": {
            **pilot_overlap,
            "between_studies": between_studies,
        },
        "provider_origin_verified": False,
        "reference_files_read": False,
        "private_seeds_read": False,
        "api_calls_this_command": 0,
        "profiles": checked,
    }


def check_separation(openai, anthropic, *, observation_paths=None):
    inputs = {"openai": openai, "anthropic": anthropic}
    for profile, manifest in inputs.items():
        check_manifest_digest(manifest)
        if (
            not isinstance(manifest.get("settings"), dict)
            or not isinstance(manifest.get("design"), dict)
            or "held_out_family_count" not in manifest["design"]
        ):
            raise ValueError("Invalid study manifest structure")
        check_settings(manifest["settings"])
        if (
            manifest.get("purpose") != "provider_study_preflight"
            or manifest["settings"]["profile"] != profile
            or manifest["design"]["held_out_family_count"]
            != CONFIG["experiments"][profile]["held_out"]
        ):
            raise ValueError(
                "Supply the registered OpenAI and Anthropic manifests in order"
            )
    first, second = openai["settings"], anthropic["settings"]
    if first["study_id"] == second["study_id"]:
        raise ValueError("Separate provider studies require distinct study IDs")
    shared = set(first["custody"].values()) & set(second["custody"].values())
    if shared:
        raise ValueError(
            "Provider studies reuse a declared seed, dataset, or custodian record commitment"
        )
    result = {
        "version": 1,
        "purpose": "declared_commitment_separation",
        "manifest_sha256": {
            profile: manifest["manifest_sha256"] for profile, manifest in inputs.items()
        },
        "dataset_disjointness_verified": False,
    }
    if observation_paths is not None:
        observations = check_observation_separation(inputs, observation_paths)
        result["observation_separation"] = observations
        result["dataset_disjointness_verified"] = observations[
            "registered_family_membership_verified"
        ]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    verify = commands.add_parser("verify")
    for command in (build, verify):
        command.add_argument("--settings", required=True)
        command.add_argument(
            "--calibration",
            nargs=3,
            action="append",
            required=True,
            metavar=("PLAN", "TRANSCRIPT", "FIT"),
        )
    build.add_argument("--out", required=True)
    verify.add_argument("--manifest", required=True)
    separation = commands.add_parser("check-separation")
    separation.add_argument("--openai", required=True)
    separation.add_argument("--anthropic", required=True)
    separation.add_argument(
        "--observations", nargs=2, metavar=("OPENAI_FILE", "ANTHROPIC_FILE")
    )
    separation.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        if args.command == "check-separation":
            result = check_separation(
                read_json(args.openai),
                read_json(args.anthropic),
                observation_paths=args.observations,
            )
            write_json(args.out, result)
            return
        settings = read_json(args.settings)
        sources = (tuple(read_json(path) for path in arm) for arm in args.calibration)
        if args.command == "build":
            write_json(args.out, build_manifest(settings, sources))
        else:
            print(verify_manifest(read_json(args.manifest), settings, sources))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
