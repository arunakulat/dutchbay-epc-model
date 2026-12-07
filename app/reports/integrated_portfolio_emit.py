"""Internal opt-in integrated portfolio emitter (#2049)."""

from __future__ import annotations

import json
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any

from analytics.casper.casper_payload import build_casper_payload
from analytics.executive_workbook import (
    emit_integrated_portfolio_workbook,
    emit_joint_spv_workbook,
)
from analytics.grid.capabilities.shared_bess_ledger import ExternalEvent
from analytics.hub_height_joint_risk import canonical_receipt_sha256
from analytics.mc.integrated_portfolio import evaluate_integrated_portfolio
from analytics.mc.joint_population import Entity
from analytics.mc.risk_constrained_debt import (
    Constraint,
    GearingAlternative,
    NativeAlternative,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from app.reports.joint_spv_emit import _load_joint_spv_request
from app.reports.lender_report_emit import (
    emit_integrated_portfolio_dbpl,
    emit_internal_joint_spv_dbpl,
)
from app.reports.risk_debt_emit import _parse_native_alternative
from finance.shared_bess_funding import (
    CapitalComponent,
    SettlementFX,
    SharedCapitalPlan,
)


def evaluate_integrated_portfolio_request(
    config_path: str,
    integrated_request_path: str,
    receipt: dict[str, Any],
    *,
    expected_manifest_config_sha256: str,
) -> dict[str, Any]:
    """Parse and evaluate an integrated portfolio request against a shared BESS receipt."""

    def exact(obj: Any, keys: set[str]) -> None:
        if not isinstance(obj, dict) or set(obj) != keys:
            raise ValueError("invalid integrated portfolio request schema")

    def rational(value: Any) -> Fraction:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("explicit rational string required")
        return Fraction(value)

    def parse_quote(q: Any) -> SettlementFX:
        exact(q, {"date", "lkr_per_usd", "source"})
        return SettlementFX(
            date.fromisoformat(q["date"]), rational(q["lkr_per_usd"]), q["source"]
        )

    def parse_quotes(rows: Any) -> tuple[SettlementFX, ...]:
        if not isinstance(rows, list):
            raise ValueError("explicit dated FX list required")
        return tuple(parse_quote(q) for q in rows)

    integration = json.loads(Path(integrated_request_path).read_text(encoding="utf-8"))
    required = {
        "joint_request",
        "calendar_years",
        "declared_nonoverlap",
        "alternatives",
        "risk_cap",
    }
    optional = {"settlement_fx", "capital_plan", "native_pair"}
    if (
        not isinstance(integration, dict)
        or not required <= set(integration)
        or set(integration) - required - optional
    ):
        raise ValueError("invalid integrated portfolio request fields")

    capital_plan = None
    if "capital_plan" in integration:
        c = integration["capital_plan"]
        if not isinstance(c, dict):
            raise ValueError("capital plan mapping required")
        exact(
            {k: v for k, v in c.items() if k != "components"},
            {
                "asset_identity",
                "financial_close",
                "events",
                "source",
                "declared_nonoverlap",
                "depreciation_years",
            },
        )
        if not isinstance(c["events"], list):
            raise ValueError("explicit shared capital event list required")
        events = []
        for e in c["events"]:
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
            events.append(
                ExternalEvent(
                    **{
                        **e,
                        "settlement_date": date.fromisoformat(e["settlement_date"]),
                    }
                )
            )
        components = []
        if "components" in c:
            if not isinstance(c["components"], list) or not c["components"]:
                raise ValueError("explicit nonempty WBS component list required")
            for row in c["components"]:
                exact(
                    row,
                    {
                        "settlement_identity",
                        "wbs_key",
                        "imported_fraction",
                        "tax_class",
                        "source_reference",
                    },
                )
                components.append(
                    CapitalComponent(
                        **{
                            **row,
                            "imported_fraction": rational(row["imported_fraction"]),
                        }
                    )
                )
        capital_plan = SharedCapitalPlan(
            c["asset_identity"],
            parse_quote(c["financial_close"]),
            tuple(events),
            c["source"],
            c["declared_nonoverlap"],
            c["depreciation_years"],
            tuple(components),
        )
    native_schedules: dict[Entity, NativeAlternative] | None = None
    native_source_registers: dict[Entity, dict[str, Any]] | None = None
    native_fx: dict[Entity, dict[str, tuple[SettlementFX, ...]]] | None = None
    entities: tuple[Entity, Entity] = ("A", "B")
    if "native_pair" in integration:
        native = integration["native_pair"]
        exact(native, {"schedules", "fx_by_trial", "source_registers"})
        exact(native["source_registers"], {"A", "B"})
        native_source_registers = {e: native["source_registers"][e] for e in entities}
        exact(native["schedules"], {"A", "B"})
        exact(native["fx_by_trial"], {"A", "B"})
        native_schedules = {
            e: _parse_native_alternative(native["schedules"][e]) for e in entities
        }
        if any(not isinstance(v, dict) for v in native["fx_by_trial"].values()):
            raise ValueError("native FX rows must be keyed by exact trial identities")
        native_fx = {
            e: {k: parse_quotes(v) for k, v in native["fx_by_trial"][e].items()}
            for e in entities
        }
    if (
        not isinstance(integration["joint_request"], str)
        or not integration["joint_request"].strip()
        or not isinstance(integration["calendar_years"], list)
        or not isinstance(integration["alternatives"], list)
    ):
        raise ValueError("explicit integrated portfolio request required")
    ca, cb, population, fields, joint = _load_joint_spv_request(
        config_path,
        integration["joint_request"],
        expected_manifest_config_sha256=expected_manifest_config_sha256,
    )
    cap = integration["risk_cap"]
    exact(cap, {"numerator", "denominator"})
    if type(cap["numerator"]) is not int or type(cap["denominator"]) is not int:
        raise ValueError("exact rational empirical risk cap required")
    for alt in integration["alternatives"]:
        exact(alt, {"key", "maximum_gearing"})
    return evaluate_integrated_portfolio(
        population,
        ca,
        cb,
        fields,
        [receipt],
        calendar_years=integration["calendar_years"],
        declared_nonoverlap=integration["declared_nonoverlap"],
        alternatives=tuple(
            GearingAlternative(**v) for v in integration["alternatives"]
        ),
        constraint_a=Constraint(
            joint["floor_a"], Fraction(cap["numerator"], cap["denominator"])
        ),
        floor_b=joint["floor_b"],
        settlement_fx=parse_quotes(integration.get("settlement_fx", [])),
        capital_plan=capital_plan,
        native_schedules=native_schedules,
        native_source_registers=native_source_registers,
        native_fx_by_trial=native_fx,
    )


def _validate_annexure_receipt(integrated: dict[str, Any]) -> None:
    """Bind content and shared population before any output; not authentication."""

    def digest(record: Any, schema: str) -> None:
        if (
            not isinstance(record, dict)
            or record.get("schema") != schema
            or record.get("receipt_sha256") != canonical_receipt_sha256(record)
            or record.get("non_reliance_notice") != F5_NON_RELIANCE_NOTICE
        ):
            raise ValueError("integrated receipt content or notice mismatch")

    def identity(value: Any) -> str:
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)
        ):
            raise ValueError("integrated receipt identity invalid")
        return value

    try:
        digest(integrated, "integrated-r03-r06-operating-screen-v1")
        population = identity(integrated["population_identity"])
        cohort = identity(integrated["entity_a_cohort_digest"])
        paired = integrated["paired"]
        digest(paired, "joint-spv-committed-v1")
        debt = integrated["debt_search"]
        if (
            paired["population_identity"] != population
            or debt["schema"] != "model-risk-debt-v1"
            or debt["cohort_digest"] != cohort
        ):
            raise ValueError("integrated receipt population or cohort mismatch")
        rows = paired["rows"]
        n = paired["counts"]["n"]
        if not isinstance(rows, list) or type(n) is not int or n <= 0 or len(rows) != n:
            raise ValueError("integrated receipt denominator mismatch")
        a_ids = tuple(row["a_trial_identity"] for row in rows)
        b_ids = tuple(row["b_trial_identity"] for row in rows)
        for ids in (a_ids, b_ids):
            if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != n:
                raise ValueError("integrated receipt trial identities invalid")
        if any(
            type(row["index"]) is not int or row["index"] != i
            for i, row in enumerate(rows)
        ):
            raise ValueError("integrated receipt paired order mismatch")
        candidates = debt["candidates"]
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("integrated receipt candidates required")
        for candidate in candidates:
            if (
                candidate["cohort_digest"] != cohort
                or type(candidate["denominator"]) is not int
                or candidate["denominator"] != n
                or tuple(row["trial_identity"] for row in candidate["observations"])
                != a_ids
            ):
                raise ValueError(
                    "integrated receipt candidate cohort or order mismatch"
                )
        if "native_pair" in integrated:
            native = integrated["native_pair"]
            digest(native, "integrated-native-paired-covenant-v1")
            if native["population_identity"] != population:
                raise ValueError("integrated receipt native population mismatch")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("integrated receipt admission failed") from exc


def emit_integrated_portfolio_annexures(
    integrated: dict[str, Any],
    *,
    config_path: str,
    stage: Path,
) -> None:
    """Write integrated portfolio JSON, workbooks, DBPL PDFs, and CASPER summary."""
    _validate_annexure_receipt(integrated)
    sub = stage / "integrated"
    sub.mkdir()
    (sub / "integrated-portfolio.json").write_text(
        json.dumps(integrated, sort_keys=True, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    emit_joint_spv_workbook(integrated["paired"], sub / "joint-spv.xlsx")
    emit_internal_joint_spv_dbpl(
        integrated["paired"], scenario=config_path, output_dir=sub
    )
    emit_integrated_portfolio_workbook(integrated, sub / "integrated-portfolio.xlsx")
    emit_integrated_portfolio_dbpl(integrated, scenario=config_path, output_dir=sub)
    summary = {
        k: v
        for k, v in integrated.items()
        if k not in ("paired", "debt_search", "native_pair", "capital")
    }
    summary["paired_receipt_sha256"] = integrated["paired"]["receipt_sha256"]
    if "capital" in integrated:
        summary["capital_receipt_sha256"] = integrated["capital"]["allocation"][
            "receipt_sha256"
        ]
        summary["capital_allocation_lkr_minor"] = integrated["capital"]["allocation"][
            "allocation_lkr_minor"
        ]
        summary["funding_delta_usd"] = {
            e: {
                k: v
                for k, v in integrated["capital"]["funding"][e].items()
                if k
                in (
                    "basis",
                    "uses_delta_usd",
                    "sources_delta_usd",
                    "import_levies_in_capex_delta_usd",
                    "funding_rounding_residual_usd",
                )
            }
            for e in ("A", "B")
        }
        if "component_funding" in integrated["capital"]:
            c = integrated["capital"]
            summary["capital_component_totals"] = {
                e: {k: v for k, v in row.items() if k != "components"}
                for e, row in c["allocation"]["entities"].items()
            }
            summary["component_funding_basis"] = c["component_funding"]["basis"]
    if "native_pair" in integrated:
        summary["native_pair"] = {
            k: v
            for k, v in integrated["native_pair"].items()
            if k not in ("entities", "source_controls")
        }
        summary["native_pair"]["source_control_summaries"] = {
            e: {k: v for k, v in c.items() if k != "rows"}
            for e, c in integrated["native_pair"]["source_controls"].items()
        }

    summary["debt_candidates"] = [
        {k: v for k, v in c.items() if k != "observations"}
        for c in integrated["debt_search"]["candidates"]
    ]
    (sub / "integrated-casper.json").write_text(
        json.dumps(
            build_casper_payload(
                scenario=config_path,
                metadata={"internal_integrated_portfolio": summary},
            ),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        ),
        encoding="utf-8",
    )
