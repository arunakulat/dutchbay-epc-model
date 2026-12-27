"""Explicit broader native-line escalation and standalone QRA provisions."""

from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from math import isfinite
from typing import Any, Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_escalation_preview import (
    EscalationSpec,
    preview_escalation,
)
from analytics.contracts.ann_c_risk_preview import RiskSpec, preview_risk
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.cost.contingency import resolve_contingency


@dataclass(frozen=True)
class BroadRiskScope:
    """Scope and rate parameters for broader native-line escalation and QRA."""

    expected_line_ids: tuple[str, ...]
    usd_escalation_pct: float
    lkr_escalation_pct: float
    risk: RiskSpec
    fixture_source: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def execute_broad_risk(
    subjects: tuple[
        tuple[AnnCCostRegister, Mapping[str, bytes], Mapping[str, SyntheticApproval]],
        ...,
    ],
    scope: BroadRiskScope,
    *,
    fx_lkr_per_usd: Decimal,
    excluded_ids: tuple[str, ...],
) -> dict[str, Any]:
    """Revalidate exact original line hashes. Exclude quoted CIF and tower.

    QRA is additive individual provisions (fully correlated stress convention),
    not an inferred diversified portfolio uncertainty model. Escalate native
    money first, then translate once at the same pinned synthetic FX.
    """
    if (
        type(scope) is not BroadRiskScope
        or type(scope.expected_line_ids) is not tuple
        or not scope.expected_line_ids
        or len(set(scope.expected_line_ids)) != len(scope.expected_line_ids)
        or not scope.fixture_source.strip()
        or type(scope.risk) is not RiskSpec
        or scope.risk.method != "qra"
        or scope.risk.fixed_line_id is not None
        or scope.risk.uncertainty_pct is None
        or type(scope.risk.uncertainty_pct) not in (int, float)
        or not isfinite(scope.risk.uncertainty_pct)
        or scope.risk.uncertainty_pct < 0
        or scope.risk.confidence is None
        or type(scope.risk.confidence) not in (int, float)
        or not 0.5 <= scope.risk.confidence < 1
        or scope.risk.estimate_class not in ("1", "2", "3", "4", "5")
        or any(
            type(x) not in (int, float) or not isfinite(x) or not 0 <= x < 100
            for x in (scope.usd_escalation_pct, scope.lkr_escalation_pct)
        )
        or type(fx_lkr_per_usd) is not Decimal
        or not fx_lkr_per_usd.is_finite()
        or fx_lkr_per_usd <= 0
    ):
        raise ValueError("explicit broad native risk scope required")
    rows = []
    seen = set()
    esc_total = Decimal(0)
    qra_total = Decimal(0)
    for register, source_bytes, approvals in subjects:
        admitted = validate_ann_c_register(
            register, source_bytes=source_bytes, approvals=approvals
        )
        for line in register.lines:
            if line.ledger is not Ledger.PHYSICAL_CAPEX or line.line_id in excluded_ids:
                continue
            if (
                line.line_id in seen
                or line.package not in (1, 2, 3, 4, 5, 6, 10)
                or line.currency not in ("USD", "LKR")
                or line.amount_native is None
                or line.price_vintage_date is None
                or line.price_basis_id is None
                or line.adjustment_basis_id is None
                or line.evidence.source_sha256 is None
            ):
                raise ValueError("unsupported or repeated native risk subject")
            seen.add(line.line_id)
            sub = AnnCCostRegister(
                register.schema_version,
                tuple(
                    k
                    for k in register.expected_coverage
                    if k.physical_asset_id == line.physical_asset_id
                    and k.event_year == line.event_year
                    and k.coverage_id in line.coverage_ids
                ),
                (line,),
            )
            src = {
                line.evidence.source_sha256: source_bytes[line.evidence.source_sha256]
            }
            app = {line.line_id: approvals[line.line_id]}
            spec = EscalationSpec(
                line.currency,
                line.price_vintage_date,
                line.price_basis_id,
                line.adjustment_basis_id,
                (
                    scope.usd_escalation_pct
                    if line.currency == "USD"
                    else scope.lkr_escalation_pct
                ),
                scope.fixture_source,
            )
            esc = preview_escalation(
                sub,
                source_bytes=src,
                approvals=app,
                asset_id=line.physical_asset_id,
                expected_line_ids=(line.line_id,),
                spec=spec,
            )
            with localcontext() as ctx:
                ctx.prec = 40
                rate = Decimal(1) if line.currency == "USD" else fx_lkr_per_usd
                base = line.amount_native / rate
                increment = (
                    (Decimal(str(esc.rows[0].preview_native)) - line.amount_native)
                    / rate
                ).quantize(Decimal(".01"), rounding=ROUND_HALF_EVEN)
                if line.currency == "USD":
                    risk = preview_risk(
                        sub,
                        source_bytes=src,
                        approvals=app,
                        asset_id=line.physical_asset_id,
                        event_year=line.event_year,
                        price_vintage=line.price_vintage_date,
                        price_basis_id=line.price_basis_id,
                        expected_base_ids=(line.line_id,),
                        spec=scope.risk,
                    ).canonical_contingency
                else:
                    risk = resolve_contingency(
                        float(base),
                        {
                            "contingency": {
                                "method": "qra",
                                "base_cost_uncertainty_pct": scope.risk.uncertainty_pct,
                                "confidence_level": scope.risk.confidence,
                                "estimate_class": scope.risk.estimate_class,
                            }
                        },
                    )
                provision = Decimal(str(risk.contingency_usd)).quantize(
                    Decimal(".01"), rounding=ROUND_HALF_EVEN
                )
                esc_total += increment
                qra_total += provision
            rows.append(
                {
                    "package": line.package,
                    "line_id": line.line_id,
                    "line_sha256": line_sha256(line),
                    "original_register_sha256": admitted.manifest_sha256,
                    "escalation_subject_sha256": esc.manifest_sha256,
                    "currency": line.currency,
                    "original_native": str(line.amount_native),
                    "original_base_usd": str(base),
                    "factor": esc.rows[0].canonical_factor,
                    "escalation_usd": str(increment),
                    "qra_usd": str(provision),
                    "fx_lkr_per_usd": str(fx_lkr_per_usd),
                    "qra_basis": "original price base; individual additive provision",
                }
            )
    if seen != set(scope.expected_line_ids):
        raise ValueError("broad risk line population mismatch")
    return {
        "schema": "dutchbay.ann_c.broad_risk.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "scope": asdict(scope),
        "rows": sorted(rows, key=lambda x: x["line_id"]),
        "escalation_usd": str(esc_total),
        "qra_usd": str(qra_total),
        "limitations": "Only native priced lines; retained unpriced fixture remainder and separately quoted CIF excluded; additive individual QRA, not diversified portfolio distribution.",
    }
