"""Advisory credential-free provider envelope and atomic landing assessment.

No network transport, secret retrieval, provider credential or mutation
authority is supplied by this module. A separate qualified broker may consume
a pinned request. Responses are untrusted model output, never review receipts.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

import camp_mqm as core
import camp_mqm_evidence as ev

core.register_loaded("camp_mqm_broker.py", Path(__file__))

MODELS = {
    "openai": frozenset({"gpt-6.2-sol"}),
    "anthropic": frozenset({"claude-opus-5-5-high"}),
    "google": frozenset({"gemini-4-neon-xhigh"}),
}
CREDENTIAL_NAMES = frozenset(
    {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "SSH_AUTH_SOCK",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    }
)
MAX_INPUT = 200_000
MAX_OUTPUT = 64_000


def prepare_request(
    packet: Any, expected_pin: str, expected_role: str, expected_subject: str
) -> dict[str, Any]:
    """Consume only exact, explicitly approved text and fixed provider/model.
    This is validation, not authorization to disclose private project data.
    """
    ev.pin(packet, expected_pin, "Broker packet pin differs")
    p = ev.closed(
        packet,
        {
            "schema",
            "request_id",
            "role",
            "subject",
            "provider",
            "model",
            "prompt",
            "prompt_sha256",
            "classification",
            "expires_at",
        },
        "Invalid broker request",
    )
    core.require(
        p["schema"] == "camp-mqm.broker-request.v1"
        and p["role"] == expected_role
        and expected_role in ("domain", "assurance")
        and p["subject"] == expected_subject,
        "Broker lane or subject differs",
    )
    ev.hex_value(expected_subject, 64, "Subject")
    ev.hex_value(p["request_id"], 32, "Request ID")
    core.require(
        isinstance(p["provider"], str)
        and p["provider"] in MODELS
        and isinstance(p["model"], str)
        and p["model"] in MODELS[p["provider"]],
        "Unapproved provider/model",
    )
    core.require(
        p["classification"] == "SYNTHETIC_ONLY", "No live project disclosure qualified"
    )
    prompt = core.text(p["prompt"], "Prompt missing")
    core.require(
        len(prompt.encode()) <= MAX_INPUT and ev.body_sha(prompt) == p["prompt_sha256"],
        "Prompt pin or size differs",
    )
    now = dt.datetime.now(dt.timezone.utc)
    expires = core.timestamp(p["expires_at"], "Broker expiration")
    core.require(
        now < expires <= now + dt.timedelta(minutes=10),
        "Broker request expired or unbounded",
    )
    return {
        "request_sha256": expected_pin,
        "request_id": p["request_id"],
        "role": expected_role,
        "subject": expected_subject,
        "provider": p["provider"],
        "model": p["model"],
        "prompt_sha256": p["prompt_sha256"],
        "classification": "SYNTHETIC_ONLY",
        "provider_call_permitted": False,
        "credential_export_permitted": False,
        "review_acceptance": False,
    }


def collect_response(request: dict[str, Any], response: Any) -> dict[str, Any]:
    r = ev.closed(
        response,
        {
            "schema",
            "request_sha256",
            "request_id",
            "role",
            "subject",
            "output",
            "output_sha256",
        },
        "Invalid broker response",
    )
    core.require(
        r["schema"] == "camp-mqm.broker-response.v1"
        and all(
            r[k] == request[k]
            for k in ("request_sha256", "request_id", "role", "subject")
        ),
        "Response request binding differs",
    )
    output = core.text(r["output"], "Output missing")
    core.require(
        len(output.encode()) <= MAX_OUTPUT
        and ev.body_sha(output) == r["output_sha256"],
        "Output pin or size differs",
    )
    return {
        "request_sha256": request["request_sha256"],
        "output_sha256": r["output_sha256"],
        "status": "UNTRUSTED_SYNTHETIC_OUTPUT",
        "review_acceptance": False,
        "action_permitted": False,
    }


def worker_environment(home: str, account: str) -> dict[str, str]:
    """Build a minimal environment without consulting any parent secrets."""
    core.require(
        re.fullmatch(r"campmqm(?:domain|assurance|exec)", account) is not None
        and home == "/private/var/db/dutchbay/camp-mqm/" + account,
        "Unknown worker home",
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": home,
        "USER": account,
        "LOGNAME": account,
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": home + "/tmp",
    }
    core.require(
        not CREDENTIAL_NAMES.intersection(env), "Credential in worker environment"
    )
    return env


def landing_contract(snapshot: Any, current: Any) -> dict[str, Any]:
    """Compare exact evidence snapshots. A match is not an atomic remote gate."""
    fields = {
        "repo",
        "pr",
        "head",
        "base",
        "review_sha256",
        "hold_sha256",
        "ci_sha256",
        "rules_sha256",
    }
    a = ev.closed(snapshot, fields, "Invalid landing snapshot")
    b = ev.closed(current, fields, "Invalid live snapshot")
    for x in (a, b):
        ev.repo_name(x["repo"])
        core.exact_int(x["pr"], "PR")
        for k in ("head", "base"):
            ev.hex_value(x[k], 40, k)
        for k in ("review_sha256", "hold_sha256", "ci_sha256", "rules_sha256"):
            ev.hex_value(x[k], 64, k)
    return {
        "status": "EXACT_PREFLIGHT_ONLY" if a == b else "STALE_PREFLIGHT",
        "changed_fields": sorted(k for k in fields if a[k] != b[k]),
        "head_match_supported": True,
        "atomic_base_review_hold_ci_supported": False,
        "automatic_landing_permitted": False,
    }
