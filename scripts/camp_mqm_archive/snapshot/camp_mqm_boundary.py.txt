"""Q01/Q04/MQM06 evidence integration. No mutation or privilege escalation."""

from __future__ import annotations

import datetime as dt
import grp
import hashlib
import os
import pwd
import stat
from pathlib import Path
from typing import Any

import camp_mqm as core
import camp_mqm_evidence as ev

core.register_loaded("camp_mqm_boundary.py", Path(__file__))

STATE = Path("/private/var/db/dutchbay/camp-mqm")
ACCOUNTS = {
    "domain": ("campmqmdomain", 600),
    "assurance": ("campmqmassurance", 601),
    "execution": ("campmqmexec", 602),
}
CHECKPOINT_NAMESPACE = "dutchbay-camp-mqm-checkpoint-v1"
FRESHNESS_NAMESPACE = "dutchbay-camp-mqm-freshness-v1"
ZERO = "0" * 64
MAX_CHAIN = 1024
MAX_FRESHNESS = dt.timedelta(minutes=10)


def verify_checkpoint_chain(
    packet: Any, expected_tip: str, expected_challenge: str, expected_subject: str
) -> dict[str, Any]:
    """Verify owner signatures, full chain and separately supplied fresh tip.

    The caller must independently acquire tip/challenge; passing values from
    the same local packet does not qualify rollback protection. No local clock
    or signature proves current external state without independent custody.
    """
    ev.hex_value(expected_tip, 64, "External tip")
    ev.hex_value(expected_challenge, 64, "Independent challenge")
    ev.hex_value(expected_subject, 64, "Expected release")
    p = ev.closed(packet, {"chain", "freshness"}, "Invalid checkpoint packet")
    chain = core.items(p["chain"], "Invalid chain")
    core.require(0 < len(chain) <= MAX_CHAIN, "Checkpoint count out of bounds")
    prior = ZERO
    prior_time = None
    ledger = ZERO
    for seq, raw in enumerate(chain, 1):
        item = ev.closed(raw, {"payload", "signature"}, "Invalid signed checkpoint")
        c = ev.closed(
            item["payload"],
            {
                "schema",
                "sequence",
                "previous",
                "subject",
                "ledger_sha256",
                "created_at",
            },
            "Invalid checkpoint payload",
        )
        core.require(
            c["schema"] == "camp-mqm.checkpoint.v1"
            and core.exact_int(c["sequence"], "sequence") == seq
            and c["previous"] == prior,
            "Checkpoint chain continuity differs",
        )
        core.require(c["subject"] == expected_subject, "Checkpoint release differs")
        ledger = ev.hex_value(c["ledger_sha256"], 64, "Ledger digest")
        when = core.timestamp(c["created_at"], "Checkpoint time")
        core.require(
            prior_time is None or when > prior_time, "Checkpoint times not increasing"
        )
        core._verify_owner_signature(
            item["signature"],
            ("CAMP-MQM-CHECKPOINT-V1: " + core.digest(c) + "\n").encode("ascii"),
            CHECKPOINT_NAMESPACE,
        )
        prior, prior_time = core.digest(c), when
    core.require(prior == expected_tip, "Independent tip differs; possible rollback")
    f = ev.closed(p["freshness"], {"payload", "signature"}, "Invalid freshness receipt")
    x = ev.closed(
        f["payload"],
        {
            "schema",
            "tip",
            "challenge",
            "subject",
            "sequence",
            "issued_at",
            "expires_at",
        },
        "Invalid freshness payload",
    )
    core.require(
        x["schema"] == "camp-mqm.freshness.v1"
        and x["tip"] == expected_tip
        and x["challenge"] == expected_challenge
        and x["subject"] == expected_subject
        and core.exact_int(x["sequence"], "Freshness sequence") == len(chain),
        "Freshness subject/challenge differs",
    )
    issued = core.timestamp(x["issued_at"], "Freshness issued")
    expires = core.timestamp(x["expires_at"], "Freshness expires")
    now = dt.datetime.now(dt.timezone.utc)
    core.require(
        prior_time is not None
        and prior_time <= issued <= now < expires <= issued + MAX_FRESHNESS,
        "Freshness window invalid",
    )
    core._verify_owner_signature(
        f["signature"],
        ("CAMP-MQM-FRESHNESS-V1: " + core.digest(x) + "\n").encode("ascii"),
        FRESHNESS_NAMESPACE,
    )
    return {
        "status": "SIGNED_CHAIN_AND_SUPPLIED_TIP_VERIFIED",
        "tip": prior,
        "sequence": len(chain),
        "ledger_sha256": ledger,
        "subject": expected_subject,
        "independent_tip_custody_proven": False,
        "ledger_contents_verified": False,
        "action_permitted": False,
    }


def _metadata(
    path: Path, owner: int, group: int, mode: int, *, directory: bool = True
) -> bool:
    try:
        s = path.lstat()
    except OSError:
        return False
    return (
        (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode))
        and s.st_uid == owner
        and s.st_gid == group
        and stat.S_IMODE(s.st_mode) == mode
        and (directory or s.st_nlink == 1)
    )


def custody_report() -> dict[str, Any]:
    """Read visible POSIX metadata only; inaccessible children remain unknown."""
    anchor = core.owner_trust_anchor()
    lanes = []
    for role, (name, uid) in ACCOUNTS.items():
        user = pwd.getpwnam(name)
        group = grp.getgrnam(name)
        home = STATE / name
        groups = sorted(os.getgrouplist(name, user.pw_gid))
        row = {
            "role": role,
            "account": name,
            "uid": user.pw_uid,
            "gid": user.pw_gid,
            "identity_matches": user.pw_uid == uid == user.pw_gid == group.gr_gid
            and user.pw_dir == str(home)
            and user.pw_shell == "/usr/bin/false",
            "admin_absent": grp.getgrnam("admin").gr_gid not in groups,
            "supplementary_groups": groups,
            "home_root_controlled": _metadata(home, 0, uid, 0o750),
        }
        lanes.append(row)
    root_group = grp.getgrnam("wheel").gr_gid
    return {
        "trust_anchor_sha256": hashlib.sha256(anchor.read_bytes()).hexdigest(),
        "trust_anchor_metadata": _metadata(
            anchor, 0, root_group, 0o644, directory=False
        ),
        "state_root_metadata": _metadata(STATE, 0, root_group, 0o711),
        "lanes": lanes,
        "root_worker_probe_required": True,
        "acl_and_sharing_qualified": False,
        "provider_isolation_qualified": False,
        "network_isolation_qualified": False,
        "reviewer_launch_permitted": False,
    }


def remote_gate_report(repo: str) -> dict[str, Any]:
    """Read effective branch rules twice. Native queue presence alone is not proof."""
    repo = ev.repo_name(repo)
    first = core.items(core.api(repo, "rules/branches/main"), "Rules unavailable")
    second = core.items(core.api(repo, "rules/branches/main"), "Rules unavailable")
    core.require(first == second, "Effective rules changed during inspection")
    rows = [core.mapping(x, "Malformed rule") for x in first]
    kinds = sorted({core.text(x.get("type"), "Rule type missing") for x in rows})
    checks = set()
    strict = []
    for row in rows:
        if row["type"] == "required_status_checks":
            params = core.mapping(row.get("parameters"), "Check parameters missing")
            strict.append(params.get("strict_required_status_checks_policy") is True)
            for check in core.items(
                params.get("required_status_checks"), "Check list missing"
            ):
                checks.add(
                    core.text(
                        core.mapping(check, "Malformed check").get("context"),
                        "Check name missing",
                    )
                )
    return {
        "repo": repo,
        "rules_sha256": core.digest(first),
        "rule_types": kinds,
        "native_merge_queue_present": "merge_queue" in kinds,
        "required_checks": sorted(checks),
        "strict_checks_observed": bool(strict) and all(strict),
        "bypass_paths_qualified": False,
        "atomic_project_veto_base_review_ci_proven": False,
        "automatic_landing_permitted": False,
    }
