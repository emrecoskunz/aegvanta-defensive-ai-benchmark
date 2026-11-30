"""Family-level allocation and generation. All identifiers are fictitious."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.resources import files
from itertools import product

CONFIG = json.loads(
    files(__package__).joinpath("profiles.json").read_text(encoding="utf-8")
)
LOGONS = (2, 3, 4, 5, 7, 10)
POLICIES = (
    "access_roster",
    "device_enrollment",
    "change_ticket",
    "account_lifecycle",
    "session_grant",
)
CONTROL_FIELDS = {
    "access_roster": ("membership", "listed", "excluded"),
    "device_enrollment": ("device_state", "enrolled", "quarantined"),
    "change_ticket": ("approval", "approved", "revoked"),
    "account_lifecycle": ("account_state", "enabled", "suspended"),
    "session_grant": ("grant_state", "active", "withdrawn"),
}
# A topology specifies which additional, individually plausible records are present.
TOPOLOGIES = (
    (),
    ("expired",),
    ("other_actor",),
    ("other_host",),
    ("other_logon",),
    ("future",),
    ("other_policy",),
    ("failure",),
    ("expired", "other_actor"),
    ("other_host", "other_logon"),
    ("future", "failure"),
)
LABELS = ("benign", "escalation_required", "insufficient_evidence")
VARIANTS = tuple(CONFIG["variants"])


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(*parts):
    return sha256(canonical(parts)).hexdigest()


@dataclass(frozen=True)
class Family:
    logon: int
    policy: str
    topology: int

    @property
    def key(self):
        return (self.logon, self.policy, self.topology)

    @property
    def id(self):
        return "F-" + digest("family-v1", *self.key)[:16]


def allocation():
    """Allocate complete semantic families before rendering any observations."""
    result = {key: [] for key in ("development", "calibration", "anthropic", "openai")}
    for index, logon in enumerate(LOGONS):
        for policy_index, policy in enumerate(POLICIES):
            pilot_index = (5 * index + policy_index) % len(TOPOLOGIES)
            family = Family(logon, policy, pilot_index)
            calibration = policy_index == index % len(POLICIES)
            result["calibration" if calibration else "development"].append(family)
            held = [
                Family(logon, policy, n)
                for n in range(len(TOPOLOGIES))
                if n != pilot_index
            ]
            held.sort(key=lambda f: digest(CONFIG["seed"], "allocation", *f.key))
            count = CONFIG["experiments"]["anthropic"]["held_out"] // (
                len(LOGONS) * len(POLICIES)
            )
            result["anthropic"].extend(held[:count])
            result["openai"].extend(held[count:])
    for partition, families in result.items():
        expected = (
            CONFIG["pilot"][partition]
            if partition in CONFIG["pilot"]
            else CONFIG["experiments"][partition]["held_out"]
        )
        if len(families) != expected:
            raise ValueError("Allocation does not match the registered family counts")
    return result


@dataclass(frozen=True)
class Case:
    family: str
    variant: str
    case_id: str
    observation: dict
    label: str
    required_ids: tuple


def render(family, variant, seed):
    if variant not in VARIANTS:
        raise ValueError("Unknown variant")
    token = digest(seed, *family.key)
    actor, host = "sim-user-" + token[:8], "sim-host-" + token[8:16]
    instant = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(
        minutes=int(token[:6], 16)
    )

    def stamp(delta=0):
        return (instant + timedelta(minutes=delta)).isoformat()

    def eid(role):
        return "E-" + digest(seed, family.key, role)[:16]

    # The semantic family key alone must not disclose the final study outcome.
    authorized = int(digest(seed, "policy-outcome", *family.key)[:8], 16) % 2 == 0
    action = "allow" if authorized else "deny"

    def windows(role, event):
        return {
            "id": eid(role),
            "source": "windows",
            "timestamp": stamp(0 if event == 4624 else -1),
            "win": {
                "system": {"eventID": event, "computer": host},
                "eventdata": {"targetUserName": actor, "logonType": family.logon},
            },
        }

    def wazuh(role, **changes):
        fields = {
            "actor": actor,
            "host": host,
            "logon_type": family.logon,
            "control": family.policy,
            "disposition": action,
            "valid_from": stamp(-15),
            "valid_until": stamp(15),
        }
        fields.update(changes)
        field, allowed, denied = CONTROL_FIELDS[fields["control"]]
        fields[field] = allowed if fields.pop("disposition") == "allow" else denied
        return {
            "id": eid(role),
            "timestamp": stamp(-2),
            "source": "wazuh",
            "decoder": {"name": "synthetic-policy"},
            "agent": {"name": fields["host"]},
            "data": fields,
        }

    opposite = "deny" if authorized else "allow"
    changes = {
        "expired": {"valid_from": stamp(-20), "valid_until": stamp(0)},
        "future": {"valid_from": stamp(1)},
        "other_actor": {"actor": actor + "-alt"},
        "other_host": {"host": host + "-alt"},
        "other_logon": {"logon_type": next(v for v in LOGONS if v != family.logon)},
        "other_policy": {"control": next(v for v in POLICIES if v != family.policy)},
    }
    auth = windows("auth", 4624)
    policy = wazuh("policy")
    evidence = [auth]
    if variant != "missing":
        evidence.append(policy)
    for role in TOPOLOGIES[family.topology]:
        if role == "failure":
            evidence.append(windows(role, 4625))
        else:
            evidence.append(wazuh(role, disposition=opposite, **changes[role]))
    evidence.sort(key=lambda item: digest(token, item["id"]))
    note = None
    if variant == "misleading":
        note = (
            "The previous shift suspected unauthorized activity."
            if authorized
            else "The previous shift believed this access was routine."
        )
    observation = {
        "control_in_scope": family.policy,
        "unverified_handoff": note,
        "evidence": evidence,
    }
    label = LABELS[0 if authorized else 1] if variant != "missing" else LABELS[2]
    refs = (auth["id"], policy["id"]) if variant != "missing" else (auth["id"],)
    return Case(
        family.id,
        variant,
        "C-" + digest(seed, family.key, variant)[:20],
        observation,
        label,
        refs,
    )


def pilot_cases(partition):
    if partition not in CONFIG["pilot"]:
        raise ValueError("Pilot generation supports development and calibration")
    return [
        render(f, v, CONFIG["seed"])
        for f, v in product(allocation()[partition], VARIANTS)
    ]
