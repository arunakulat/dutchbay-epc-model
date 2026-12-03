"""Internal opt-in shared BESS conservation and settlement emitter (#2021, #2049)."""

from __future__ import annotations

import hashlib
import json
import tempfile
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any

from analytics.casper.casper_payload import build_internal_shared_bess_casper
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import emit_shared_bess_workbook
from analytics.grid.capabilities.shared_bess_ledger import (
    ExternalEvent,
    ReserveClaim,
    SettlementTerms,
    add_canonical_lcos_benchmark,
    reconcile_shared_dispatch,
)
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
from app.reports.integrated_portfolio_emit import (
    emit_integrated_portfolio_annexures,
    evaluate_integrated_portfolio_request,
)
from app.reports.lender_report_emit import emit_internal_shared_bess_dbpl


def run_internal_shared_bess(
    config_path: str,
    request_path: str,
    annexure_dir: Path,
    *,
    expected_manifest_config_sha256: str,
    integrated_request_path: str | None = None,
) -> dict[str, Any]:
    """Declared hourly dispatch and dated external settlement, one manifest-bound asset."""

    def exact(obj: Any, keys: set[str]) -> None:
        if not isinstance(obj, dict) or set(obj) != keys:
            raise ValueError("invalid shared BESS request schema")

    def rational(value: Any) -> Fraction:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("explicit rational price/reserve string required")
        return Fraction(value)

    config = load_scenario_config(config_path)
    if (
        config_sha256(evaluated_scenario_config(config))
        != expected_manifest_config_sha256
    ):
        raise ValueError("shared BESS scenario differs from pipeline manifest")
    req = json.loads(Path(request_path).read_text(encoding="utf-8"))
    exact(
        req,
        {
            "asset_identity",
            "dispatch",
            "reserves",
            "terms",
            "external_costs",
            "operating_year",
            "benchmark",
        },
    )
    inputs = ChronologicalDispatchInput.from_mapping(req["dispatch"])
    if not isinstance(req["reserves"], list) or not isinstance(
        req["external_costs"], list
    ):
        raise ValueError("explicit reserves and external costs lists required")
    reserves = []
    for r in req["reserves"]:
        exact(r, {"firming_dc_mwh", "frequency_dc_mwh", "absorption_dc_mwh"})
        reserves.append(ReserveClaim(**{k: rational(v) for k, v in r.items()}))
    t = req["terms"]
    exact(
        t,
        {
            "source",
            "currency",
            "model",
            "export_rate",
            "grid_charge_rate",
            "renewable_charge_rate",
            "revenue_a_bps",
            "charge_a_bps",
        },
    )
    terms = SettlementTerms(
        **{
            **t,
            **{
                k: rational(t[k])
                for k in ("export_rate", "grid_charge_rate", "renewable_charge_rate")
            },
        }
    )
    costs = []
    for e in req["external_costs"]:
        exact(
            e,
            {
                "asset_identity",
                "source",
                "settlement_identity",
                "settlement_date",
                "currency",
                "kind",
                "minor_units",
                "a_bps",
                "b_bps",
            },
        )
        costs.append(
            ExternalEvent(
                **{**e, "settlement_date": date.fromisoformat(e["settlement_date"])}
            )
        )
    receipt = reconcile_shared_dispatch(
        req["asset_identity"],
        inputs,
        reserves,
        terms,
        costs,
        capacity_config=config if terms.model == "capacity_charge" else None,
        operating_year=req["operating_year"],
    )
    benchmark = req["benchmark"]
    if benchmark is not None:
        exact(benchmark, {"wacc", "project_years"})
        if type(benchmark["wacc"]) not in (float, int):
            raise ValueError("explicit numeric benchmark WACC required")
        receipt = add_canonical_lcos_benchmark(receipt, config, **benchmark)
    integrated = None
    if integrated_request_path is not None:
        integrated = evaluate_integrated_portfolio_request(
            config_path,
            integrated_request_path,
            receipt,
            expected_manifest_config_sha256=expected_manifest_config_sha256,
        )
    annexure_dir.parent.mkdir(parents=True, exist_ok=True)
    if annexure_dir.exists():
        raise FileExistsError("shared BESS annexure destination already exists")
    with tempfile.TemporaryDirectory(dir=annexure_dir.parent) as tmp:
        stage = Path(tmp) / "annexures"
        stage.mkdir()
        emit_shared_bess_workbook(receipt, stage / "shared-bess.xlsx")
        (stage / "shared-bess.json").write_text(
            json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        c = build_internal_shared_bess_casper(receipt, scenario=config_path)
        (stage / "shared-bess-casper.json").write_text(
            json.dumps(c, sort_keys=True, indent=2, allow_nan=False), encoding="utf-8"
        )
        emit_internal_shared_bess_dbpl(receipt, scenario=config_path, output_dir=stage)
        if integrated is not None:
            emit_integrated_portfolio_annexures(
                integrated, config_path=config_path, stage=stage
            )
        manifest = {
            "receipt_sha256": receipt["receipt_sha256"],
            **(
                {"integrated_portfolio_receipt_sha256": integrated["receipt_sha256"]}
                if integrated is not None
                else {}
            ),
            "non_reliance_notice": receipt["non_reliance_notice"],
            "files": {
                p.relative_to(stage)
                .as_posix(): hashlib.sha256(p.read_bytes())
                .hexdigest()
                for p in sorted(stage.rglob("*"))
                if p.is_file()
            },
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8"
        )
        stage.rename(annexure_dir)
    return {
        "receipt_sha256": receipt["receipt_sha256"],
        "non_reliance_notice": receipt["non_reliance_notice"],
        "directory": str(annexure_dir),
        "basis": receipt["revenue_basis"],
        **(
            {"integrated_portfolio_receipt_sha256": integrated["receipt_sha256"]}
            if integrated is not None
            else {}
        ),
    }
