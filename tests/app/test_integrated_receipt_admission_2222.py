"""Cross-emitter receipt admission controls; synthetic content only."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from analytics.hub_height_joint_risk import canonical_receipt_sha256
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from app.reports import integrated_portfolio_emit as emitter


def seal(body: dict[str, Any]) -> dict[str, Any]:
    body["receipt_sha256"] = canonical_receipt_sha256(body)
    return body


def receipt() -> dict[str, Any]:
    paired = seal(
        {
            "schema": "joint-spv-committed-v1",
            "population_identity": "a" * 64,
            "counts": {"n": 2, "a": 1, "b": 0, "union": 1, "intersection": 0},
            "rows": [
                {"index": 0, "a_trial_identity": "a1", "b_trial_identity": "b1"},
                {"index": 1, "a_trial_identity": "a2", "b_trial_identity": "b2"},
            ],
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        }
    )
    return seal(
        {
            "schema": "integrated-r03-r06-operating-screen-v1",
            "population_identity": "a" * 64,
            "entity_a_cohort_digest": "b" * 64,
            "paired": paired,
            "debt_search": {
                "schema": "model-risk-debt-v1",
                "cohort_digest": "b" * 64,
                "candidates": [
                    {
                        "key": "g1",
                        "cohort_digest": "b" * 64,
                        "denominator": 2,
                        "observations": [
                            {"trial_identity": "a1", "minimum_dscr": 1.2},
                            {"trial_identity": "a2", "minimum_dscr": 1.4},
                        ],
                    }
                ],
            },
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        }
    )


@pytest.mark.parametrize(
    "case",
    [
        "outer",
        "paired",
        "paired_population",
        "debt_cohort",
        "candidate_cohort",
        "reordered_trials",
        "denominator",
        "native_digest",
        "native_population",
        "notice",
        "missing_identity",
    ],
)
def test_invalid_receipt_refused_before_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    r = receipt()
    if case == "outer":
        r["population_identity"] = "c" * 64
    elif case == "paired":
        r["paired"]["counts"]["a"] = 0
        seal(r)
    elif case == "paired_population":
        r["paired"]["population_identity"] = "c" * 64
        seal(r["paired"])
        seal(r)
    elif case == "debt_cohort":
        r["debt_search"]["cohort_digest"] = "c" * 64
        seal(r)
    elif case == "candidate_cohort":
        r["debt_search"]["candidates"][0]["cohort_digest"] = "c" * 64
        seal(r)
    elif case == "reordered_trials":
        r["debt_search"]["candidates"][0]["observations"].reverse()
        seal(r)
    elif case == "denominator":
        r["debt_search"]["candidates"][0]["denominator"] = 1
        seal(r)
    elif case.startswith("native"):
        r["native_pair"] = seal(
            {
                "schema": "integrated-native-paired-covenant-v1",
                "population_identity": "a" * 64,
                "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            }
        )
        r["native_pair"]["population_identity"] = "c" * 64
        if case == "native_population":
            seal(r["native_pair"])
        seal(r)
    elif case == "notice":
        r["non_reliance_notice"] = "approved for reliance"
        seal(r)
    elif case == "missing_identity":
        del r["entity_a_cohort_digest"]
        seal(r)

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("inadmissible receipt reached renderer")

    for name in (
        "emit_joint_spv_workbook",
        "emit_internal_joint_spv_dbpl",
        "emit_integrated_portfolio_workbook",
        "emit_integrated_portfolio_dbpl",
    ):
        monkeypatch.setattr(emitter, name, unexpected)
    with pytest.raises(ValueError, match="integrated receipt"):
        emitter.emit_integrated_portfolio_annexures(
            r, config_path="synthetic", stage=tmp_path
        )
    assert list(tmp_path.iterdir()) == []


def test_consistent_receipt_reaches_all_renderers_without_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = receipt()
    before = copy.deepcopy(r)
    calls: list[str] = []

    def record(name: str) -> Any:
        def inner(*args: object, **kwargs: object) -> None:
            calls.append(name)
            assert args[0] == (r["paired"] if "joint" in name else r)

        return inner

    for name in (
        "emit_joint_spv_workbook",
        "emit_internal_joint_spv_dbpl",
        "emit_integrated_portfolio_workbook",
        "emit_integrated_portfolio_dbpl",
    ):
        monkeypatch.setattr(emitter, name, record(name))
    emitter.emit_integrated_portfolio_annexures(
        r, config_path="synthetic", stage=tmp_path
    )
    assert r == before and len(calls) == 4
    assert (tmp_path / "integrated" / "integrated-portfolio.json").is_file()
    assert (tmp_path / "integrated" / "integrated-casper.json").is_file()
