"""Guard host-neutral THREAD-01 and ENV-01 project association across canonical CSV and gateways (#2018)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_RULESET = REPO_ROOT / "go_with_the_flow_rules_v3_0_clean.csv"
GATEWAYS = (
    "AGENTS.md",
    "CLAUDE.md",
    "docs/governance/agent_session_routing.md",
    "Rules to follow.md",
)

THREAD_01_HOST_NEUTRAL_CONTROLS = (
    "Codex remains a supported host, not a mandatory operational dependency",
    "independently checkable",
    "A named project or agent-authored receipt alone does not prove authority",
    "owner appointment",
    "unique session binding",
    "actual host/runtime/repository evidence",
    "invalidation",
    "fresh preflight",
    "native ChatGPT",
    "/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin/python",
    "portable fallback",
    "HOLD",
)

ENV_01_FORBIDDEN_CODEX_ONLY = (
    "durable Codex project folder",
    "The Codex project association required by THREAD-01",
)

THREAD_01_FORBIDDEN_CODEX_ONLY = ("replace the persistent local Codex environment",)


def _rules_by_id() -> dict[str, dict[str, str]]:
    with CANONICAL_RULESET.open(encoding="utf-8", newline="") as handle:
        return {row["rule_id"]: row for row in csv.DictReader(handle)}


def _flat(text: str) -> str:
    return " ".join(text.split())


def _policy(rule_id: str) -> str:
    row = _rules_by_id()[rule_id]
    return _flat(" ".join((row["title"], row["description"], row["enforcement"])))


def _assert_thread_01_host_neutral(policy: str) -> None:
    for control in THREAD_01_HOST_NEUTRAL_CONTROLS:
        assert control in policy, f"THREAD-01 missing control: {control!r}"
    for retired in THREAD_01_FORBIDDEN_CODEX_ONLY:
        assert (
            retired not in policy
        ), f"THREAD-01 retains Codex-only phrase: {retired!r}"


def _assert_env_01_host_neutral(policy: str) -> None:
    assert "host-neutral project association required by THREAD-01" in policy
    for retired in ENV_01_FORBIDDEN_CODEX_ONLY:
        assert retired not in policy, f"ENV-01 retains Codex-only phrase: {retired!r}"


def _assert_gateway_host_neutral(relative_path: str, text: str) -> None:
    flat = _flat(text)
    assert (
        "A named project or agent-authored receipt alone does not prove authority"
        in flat
    ), f"{relative_path} lacks authority-proof refusal"
    assert (
        "Required Codex task origin and Python runtime" not in flat
    ), f"{relative_path} retains Codex-only heading"
    if relative_path in (
        "AGENTS.md",
        "docs/governance/agent_session_routing.md",
        "Rules to follow.md",
    ):
        for control in (
            "Codex remains a supported host",
            "not a mandatory operational dependency",
            "owner appointment",
            "unique session binding",
            "actual host/runtime/repository evidence",
            "invalidation",
            "fresh preflight",
        ):
            assert control in flat, f"{relative_path} lacks {control!r}"


def test_thread_01_and_env_01_are_host_neutral_in_csv() -> None:
    """Canonical THREAD-01 and ENV-01 permit authorized non-Codex hosts while preserving Codex support."""
    _assert_thread_01_host_neutral(_policy("THREAD-01"))
    _assert_env_01_host_neutral(_policy("ENV-01"))


@pytest.mark.parametrize("relative_path", GATEWAYS)
def test_gateways_reflect_host_neutral_thread_01(relative_path: str) -> None:
    """Every agent gateway reflects host-neutral THREAD-01 and refuses receipt-only authority."""
    text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    _assert_gateway_host_neutral(relative_path, text)


@pytest.mark.parametrize("removed_control", THREAD_01_HOST_NEUTRAL_CONTROLS)
def test_thread_01_host_neutral_guard_rejects_control_loss(
    removed_control: str,
) -> None:
    """Negative control: removing any host-neutral or authority-proof control fails closed."""
    policy = _policy("THREAD-01")
    mutated = policy.replace(removed_control, "REMOVED_CONTROL")
    assert mutated != policy
    with pytest.raises(AssertionError):
        _assert_thread_01_host_neutral(mutated)


@pytest.mark.parametrize("restored_phrase", ENV_01_FORBIDDEN_CODEX_ONLY)
def test_env_01_guard_rejects_codex_only_regression(restored_phrase: str) -> None:
    """Negative control: restoring Codex-only wording in ENV-01 fails closed."""
    policy = _policy("ENV-01") + " " + restored_phrase
    with pytest.raises(AssertionError):
        _assert_env_01_host_neutral(policy)


@pytest.mark.parametrize("relative_path", GATEWAYS)
def test_gateway_guard_rejects_missing_authority_proof_clause(
    relative_path: str,
) -> None:
    """Negative control: dropping the authority-proof refusal from any gateway fails closed."""
    text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    mutated = _flat(text).replace(
        "A named project or agent-authored receipt alone does not prove authority",
        "REMOVED_AUTHORITY_CLAUSE",
    )
    with pytest.raises(AssertionError):
        _assert_gateway_host_neutral(relative_path, mutated)
