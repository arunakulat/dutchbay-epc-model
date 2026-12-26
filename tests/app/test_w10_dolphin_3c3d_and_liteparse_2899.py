"""Comprehensive TEST-01 suite for W10 (#2899): Dolphin 3C/3D & LiteParse shadow wiring."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from analytics.contracts.liteparse_shadow_adapter import (
    DEFAULT_ENABLED,
    OCRIA_COMMERCIAL_LICENCE_GATED,
    BoundingBox,
    LiteParseShadowConfig,
    LiteParseShadowError,
    PageFrame,
    SpatialSpanBlock,
)
from analytics.feasibility_report_contract.context_binding import (
    _bind_d3c_context_from_catalogue_for_test,
)
from analytics.run_identity import HOLD_UNION
from app.reports import feasibility_contract_emit as fce
from app.reports.bankability_pack_emit import (
    BankabilityPackError,
    _canonical_sha256,
    build_bankability_pack,
    verify_bankability_pack_receipt,
)
from app.reports.feasibility_contract_emit import (
    FeasibilityContractEmitError,
    evaluate_dolphin_3c3d_projection_and_binding,
    evaluate_editorial_knowledge_register,
    evaluate_feasibility_contract_surfaces,
    evaluate_liteparse_shadow_quarantine,
)
from tests.contracts.test_d3c_context_binding_contract import (  # noqa: F401 - pytest fixture import
    _ContextFixture,
    context_fixture,
)
from tests.contracts.test_editorial_knowledge_register import (
    _valid_inventory,
    _valid_register,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = REPO_ROOT / "docs" / "MODULE_COVERAGE_MAP.md"
_UNREACHED_ROW_RE = re.compile(r"^\| `([^`]+)` \| unreached \|")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _shadow_kwargs(text: str = "Row1 | DSCR | 1.35") -> dict[str, Any]:
    return {
        "source_sha256": _sha(b"w10-synthetic-pdf"),
        "page_frames": (PageFrame(page_number=1, width_pt=612.0, height_pt=792.0),),
        "page_texts": {1: text},
        "blocks": (
            SpatialSpanBlock(
                block_id="p1:b0",
                page_number=1,
                kind="text",
                text="Row1",
                start_offset=0,
                end_offset=4,
                bbox=BoundingBox(x_pt=10.0, y_pt=20.0, width_pt=50.0, height_pt=12.0),
            ),
            SpatialSpanBlock(
                block_id="p1:c0",
                page_number=1,
                kind="table_cell",
                text="1.35",
                start_offset=14,
                end_offset=18,
                bbox=BoundingBox(x_pt=120.0, y_pt=20.0, width_pt=40.0, height_pt=12.0),
                row_index=0,
                col_index=2,
            ),
        ),
    }


def test_default_off_surfaces_and_bankability_pack_byte_identity() -> None:
    d3c = evaluate_dolphin_3c3d_projection_and_binding()
    assert d3c["status"] == "not_configured"
    assert d3c["report_go"] is False
    assert d3c["board_release_ready"] is False
    assert d3c["release_authorized"] is False
    assert tuple(d3c["hold_union"]) == HOLD_UNION

    ek = evaluate_editorial_knowledge_register()
    assert ek["status"] == "not_configured"
    assert ek["report_writer_go"] is False
    assert ek["report_go"] is False
    assert ek["release_authorized"] is False
    assert tuple(ek["hold_union"]) == HOLD_UNION

    lp = evaluate_liteparse_shadow_quarantine()
    assert lp["status"] == "disabled_default_off"
    assert lp["default_enabled"] is DEFAULT_ENABLED is False
    assert lp["allow_production_index_write"] is False
    assert (
        lp["ocria_commercial_licence_gated"] is OCRIA_COMMERCIAL_LICENCE_GATED is True
    )
    assert lp["release_authorized"] is False
    assert tuple(lp["hold_union"]) == HOLD_UNION

    assert evaluate_feasibility_contract_surfaces(None) is None
    assert evaluate_feasibility_contract_surfaces({"enabled": False}) is None

    # Bankability pack stays byte-identical when unconfigured vs explicitly disabled.
    base_cfg = {"scenario_name": "w10_synth"}
    p_omit = build_bankability_pack(scenario_config=base_cfg)
    p_off = build_bankability_pack(
        scenario_config=base_cfg,
        pack_config={"feasibility_contract_surfaces": {"enabled": False}},
    )
    assert "feasibility_contract_surfaces" not in p_omit.sections
    assert p_omit.pack_sha256 == p_off.pack_sha256

    # Opt-in bankability pack attaches all 3 fail-closed surfaces and verifies cleanly.
    p_on = build_bankability_pack(
        scenario_config=base_cfg,
        pack_config={"feasibility_contract_surfaces": {"enabled": True}},
    )
    verified = verify_bankability_pack_receipt(p_on)
    fc = verified.sections["feasibility_contract_surfaces"]
    assert fc["dolphin_3c3d"]["status"] == "not_configured"
    assert fc["editorial_knowledge"]["status"] == "not_configured"
    assert fc["liteparse_shadow"]["status"] == "disabled_default_off"
    assert fc["report_go"] is False
    assert fc["board_release_ready"] is False
    assert fc["release_authorized"] is False
    assert fc["allow_production_index_write"] is False
    assert fc["ocria_commercial_licence_gated"] is True


def test_real_d3c_projection_and_context_binding_preserve_holds(
    context_fixture: _ContextFixture,  # noqa: F811 - pytest fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real D3C-1a projection only.
    projected = evaluate_dolphin_3c3d_projection_and_binding(
        d3b_success=context_fixture.success
    )
    assert projected["status"] == "projected"
    assert projected["projection_status"] == "projected"
    assert projected["binding_status"] == "not_configured"
    assert projected["report_go"] is False
    assert projected["board_release_ready"] is False
    assert projected["release_authorized"] is False
    assert tuple(projected["hold_union"]) == HOLD_UNION

    # Real public bind_d3c_context with non-registered authority fails closed as blocked.
    blocked = evaluate_dolphin_3c3d_projection_and_binding(
        d3b_success=context_fixture.success,
        project_case=context_fixture.project_case,
        request=context_fixture.request,
        authority_id=context_fixture.authority.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    assert blocked["status"] == "binding_blocked"
    assert blocked["binding_status"] == "blocked"
    assert blocked["release_authorized"] is False

    # Constructive candidate binding using the fixture's real authority catalogue.
    def _bind_with_catalogue(**kwargs: Any) -> Any:
        return _bind_d3c_context_from_catalogue_for_test(
            **kwargs,
            authority_catalogue=MappingProxyType(
                {context_fixture.authority.authority_id: context_fixture.authority}
            ),
        )

    monkeypatch.setattr(fce, "bind_d3c_context", _bind_with_catalogue)
    bound = evaluate_dolphin_3c3d_projection_and_binding(
        d3b_success=context_fixture.success,
        project_case=context_fixture.project_case,
        request=context_fixture.request,
        authority_id=context_fixture.authority.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    assert bound["status"] == "candidate_bound"
    assert bound["binding_status"] == "candidate_bound"
    assert bound["contract_release_status"] == "hold"
    assert bound["report_go"] is False
    assert bound["board_release_ready"] is False
    assert bound["release_authorized"] is False
    assert tuple(bound["hold_union"]) == HOLD_UNION


def test_real_editorial_knowledge_and_liteparse_shadow_quarantine() -> None:
    ek = evaluate_editorial_knowledge_register(
        inventory=_valid_inventory(),
        iteration_register=_valid_register(converged=True),
    )
    assert ek["status"] == "verified"
    assert ek["knowledge_total"] == 4
    assert ek["iteration_count"] == 2
    assert ek["converged"] is True
    assert ek["report_writer_go"] is False
    assert ek["report_go"] is False
    assert ek["release_authorized"] is False
    assert tuple(ek["hold_union"]) == HOLD_UNION

    shadow = evaluate_liteparse_shadow_quarantine(
        config={"enabled": True, "backend": "tesseract"},
        baseline_kwargs=_shadow_kwargs(),
        candidate_kwargs=_shadow_kwargs(),
    )
    assert shadow["status"] == "shadow_evaluated"
    assert shadow["gate_passed"] is True
    assert shadow["allow_production_index_write"] is False
    assert shadow["ocria_commercial_licence_gated"] is True
    assert shadow["release_authorized"] is False
    assert tuple(shadow["hold_union"]) == HOLD_UNION


def test_hostile_inputs_and_tampered_pack_fail_closed() -> None:
    # LiteParse production write refused loudly.
    with pytest.raises(LiteParseShadowError) as exc_prod:
        evaluate_liteparse_shadow_quarantine(
            config={"enabled": True, "allow_production_index_write": True},
            baseline_kwargs=_shadow_kwargs(),
            candidate_kwargs=_shadow_kwargs(),
        )
    assert exc_prod.value.reason_code == "production_write_prohibited"

    # LiteParse uncleared ocria-nano-1 licence refused loudly.
    with pytest.raises(LiteParseShadowError) as exc_lic:
        evaluate_liteparse_shadow_quarantine(
            config=LiteParseShadowConfig(
                enabled=True,
                backend="ocria-nano-1",
                ocria_commercial_licence_cleared=False,
            ),
            baseline_kwargs=_shadow_kwargs(),
            candidate_kwargs=_shadow_kwargs(),
        )
    assert exc_lic.value.reason_code == "ocria_licence_gated"

    # Non-boolean enabled rejected.
    with pytest.raises(FeasibilityContractEmitError, match="must be a boolean"):
        evaluate_feasibility_contract_surfaces({"enabled": 1})
    with pytest.raises(FeasibilityContractEmitError, match="must be a boolean"):
        evaluate_liteparse_shadow_quarantine(config={"enabled": "true"})

    # release_authorized / allow_release cannot be forced True.
    with pytest.raises(FeasibilityContractEmitError, match="release authorization"):
        evaluate_dolphin_3c3d_projection_and_binding(allow_release=True)
    with pytest.raises(FeasibilityContractEmitError, match="release authorization"):
        evaluate_editorial_knowledge_register(allow_release=True)
    with pytest.raises(FeasibilityContractEmitError, match="release authorization"):
        evaluate_liteparse_shadow_quarantine(allow_release=True)

    # Partial editorial bundle rejected loudly.
    with pytest.raises(FeasibilityContractEmitError, match="both inventory and"):
        evaluate_editorial_knowledge_register(inventory=_valid_inventory())

    # Partial D3C binding args rejected loudly.
    with pytest.raises(FeasibilityContractEmitError, match="d3b_success is required"):
        evaluate_dolphin_3c3d_projection_and_binding(authority_id="auth-only")

    # Tampered re-sealed bankability pack fails verification loudly (outer + nested).
    p_on = build_bankability_pack(
        scenario_config={"scenario_name": "w10_tamper"},
        pack_config={"feasibility_contract_surfaces": {"enabled": True}},
    )

    def _reseal(mutated: dict[str, Any]) -> dict[str, Any]:
        mutated.pop("pack_sha256", None)
        mutated["pack_sha256"] = _canonical_sha256(mutated)
        return mutated

    for bad_key, bad_val in (
        ("report_go", True),
        ("board_release_ready", True),
        ("release_authorized", True),
        ("allow_production_index_write", True),
        ("ocria_commercial_licence_gated", False),
        ("hold_union", ["#1110"]),
    ):
        tampered = p_on.model_dump(mode="json")
        tampered["sections"]["feasibility_contract_surfaces"][bad_key] = bad_val
        with pytest.raises(BankabilityPackError, match="feasibility_contract_surfaces"):
            verify_bankability_pack_receipt(_reseal(tampered))

    for sub_name in ("dolphin_3c3d", "editorial_knowledge", "liteparse_shadow"):
        # Deleting or replacing a nested sub-section fails loudly.
        tampered_del = p_on.model_dump(mode="json")
        del tampered_del["sections"]["feasibility_contract_surfaces"][sub_name]
        with pytest.raises(BankabilityPackError, match=sub_name):
            verify_bankability_pack_receipt(_reseal(tampered_del))

        tampered_type = p_on.model_dump(mode="json")
        tampered_type["sections"]["feasibility_contract_surfaces"][sub_name] = "bad"
        with pytest.raises(BankabilityPackError, match=sub_name):
            verify_bankability_pack_receipt(_reseal(tampered_type))

        for bad_key, bad_val in (
            ("report_go", True),
            ("board_release_ready", True),
            ("release_authorized", True),
            ("hold_union", ["#1110"]),
        ):
            tampered_sub = p_on.model_dump(mode="json")
            tampered_sub["sections"]["feasibility_contract_surfaces"][sub_name][
                bad_key
            ] = bad_val
            with pytest.raises(BankabilityPackError, match=sub_name):
                verify_bankability_pack_receipt(_reseal(tampered_sub))

    tampered_ek = p_on.model_dump(mode="json")
    tampered_ek["sections"]["feasibility_contract_surfaces"]["editorial_knowledge"][
        "report_writer_go"
    ] = True
    with pytest.raises(BankabilityPackError, match="report_writer_go"):
        verify_bankability_pack_receipt(_reseal(tampered_ek))

    for lp_key, lp_val in (
        ("allow_production_index_write", True),
        ("ocria_commercial_licence_gated", False),
    ):
        tampered_lp = p_on.model_dump(mode="json")
        tampered_lp["sections"]["feasibility_contract_surfaces"]["liteparse_shadow"][
            lp_key
        ] = lp_val
        with pytest.raises(BankabilityPackError, match=lp_key):
            verify_bankability_pack_receipt(_reseal(tampered_lp))


def test_feasibility_contract_surface_key_release_and_symlink_guards(
    tmp_path: Path,
) -> None:
    # Unknown and non-string top-level keys rejected loudly.
    with pytest.raises(FeasibilityContractEmitError, match="unexpected key"):
        evaluate_feasibility_contract_surfaces({"enabled": True, "bogus": 1})
    with pytest.raises(FeasibilityContractEmitError, match="unexpected key"):
        evaluate_feasibility_contract_surfaces({"enabled": False, "bogus": 1})
    with pytest.raises(FeasibilityContractEmitError, match="keys must be strings"):
        evaluate_feasibility_contract_surfaces({123: True})  # type: ignore[dict-item]

    # allow_release=True refused even when enabled=False (never silently returns None).
    with pytest.raises(FeasibilityContractEmitError, match="release authorization"):
        evaluate_feasibility_contract_surfaces(
            {"enabled": False, "allow_release": True}
        )

    # Direct symlinked repo_root and symlinked ancestor directory rejected loudly.
    real_root = tmp_path / "real_repo"
    real_root.mkdir()
    link_root = tmp_path / "link_repo"
    link_root.symlink_to(real_root)
    with pytest.raises(FeasibilityContractEmitError, match="must not be a symlink"):
        evaluate_editorial_knowledge_register(
            inventory=_valid_inventory(),
            iteration_register=_valid_register(converged=True),
            repo_root=link_root,
        )
    nested_under_link = link_root / "sub"
    with pytest.raises(
        FeasibilityContractEmitError, match="ancestor must not be a symlink"
    ):
        evaluate_editorial_knowledge_register(
            inventory=_valid_inventory(),
            iteration_register=_valid_register(converged=True),
            repo_root=nested_under_link,
        )

    # Home-level volume-mount symlink (e.g., /Users/<user>/Downloads -> /Volumes/...)
    # must remain accepted as an ancestor, while a nested symlink below it is refused.
    home_dl = Path.home() / "Downloads"
    repo_candidate = home_dl / "dutchbay-epc-model"
    if home_dl.is_symlink() and home_dl.resolve().parts[:2] == ("/", "Volumes"):
        fce._reject_symlinked_repo_root(repo_candidate)
    assert not fce._is_allowed_host_mount_symlink(repo_candidate / "nested_link")


def test_module_coverage_map_has_zero_unreached_modules() -> None:
    unreached = [
        match.group(1)
        for line in MAP_PATH.read_text(encoding="utf-8").splitlines()
        if (match := _UNREACHED_ROW_RE.match(line)) is not None
    ]
    assert unreached == [], f"Unexpected unreached modules: {unreached}"
