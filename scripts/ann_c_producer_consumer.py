"""Opt-in semantic consumer of compact ANN-C joint MC producer receipts.

The independently retained native receipt, binding and cohort are required.
This checks the closed linear-rate fixture; it cannot establish physical coverage
or original approval of source lines omitted from the compact receipt.
"""

import json
import re
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from app.reports.ann_c_joint_emit import FILES, verify_joint_ann_report

# Independent mapping to package identities, not the producer execution order.
_FAMILIES = {
    1: "tower",
    2: "logistics",
    3: "civil",
    4: "erection",
    5: "electrical",
    6: "bess",
    7: "lifecycle",
    8: "wind_service",
    9: "bess_service",
}
_FIXED = (
    "development",
    "imports",
    "transmission",
    "replacement_budgets_usd",
    "group_cash_scope",
    "vat_bridge",
    "funding_projection_sha256",
)


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ValueError(f"joint producer consumer: {label}")


def _decimal(v: Any) -> Decimal:
    _require(type(v) in (int, float, str), "invalid numeric type")
    try:
        value = Decimal(str(v))
    except InvalidOperation as exc:
        raise ValueError("joint producer consumer: invalid decimal") from exc
    _require(value.is_finite(), "non-finite amount")
    return value


def _pin(value: Any) -> None:
    _require(
        type(value) is str and bool(re.fullmatch(r"[0-9a-f]{64}", value)),
        "invalid digest",
    )


def _held(obj: Mapping[str, Any]) -> None:
    _require(
        obj.get("synthetic_only") is True and obj.get("finance_eligible") is False,
        "not held synthetic",
    )


def _claims(plant: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    _held(plant)
    result: dict[int, dict[str, Any]] = {}
    seen: set[str] = set()
    for producer in plant["producer_receipts"]:
        package = producer["package"]
        _require(
            type(package) is int and package in _FAMILIES and package not in result,
            "duplicate or unexpected package",
        )
        _pin(producer["register_sha256"])
        rows: dict[str, Any] = {}
        for claim in producer["claims"]:
            k = claim["line_id"]
            _require(
                type(k) is str and bool(k.strip()) and k not in seen,
                "duplicate or invalid line",
            )
            _pin(claim["line_sha256"])
            _require(
                claim["currency"] in ("USD", "LKR")
                and _decimal(claim["amount_native"]) >= 0
                and type(claim["consumer_id"]) is str
                and bool(claim["consumer_id"].strip()),
                "invalid native claim",
            )
            seen.add(k)
            rows[k] = claim
        _require(bool(rows), "empty package")
        result[package] = {"register": producer["register_sha256"], "lines": rows}
    _require(set(result) == set(_FAMILIES), "nine-package census mismatch")
    return result


def _references(binding: Mapping[str, Any], claims: Mapping[int, Any]) -> int:
    """Check risk and SPV references against the actual compact native claim set."""
    risk = binding["risk"]
    _require(
        risk["register_sha256"] == claims[1]["register"]
        and dict(risk["line_hashes"])
        == {k: v["line_sha256"] for k, v in claims[1]["lines"].items()}
        and len(risk["line_hashes"]) == len(claims[1]["lines"]),
        "tower risk reference mismatch",
    )
    broad = binding["broad_risk"]
    _held(broad)
    dev = binding["development"]
    _pin(dev["register_sha256"])
    dev_lines = dict(dev["claims"])
    _require(len(dev_lines) == len(dev["claims"]), "duplicate development claim")
    seen: set[tuple[int, str]] = set()
    for row in broad["rows"]:
        n, k = row["package"], row["line_id"]
        _require(
            type(n) is int and (n in (2, 3, 4, 5, 6, 10)) and (n, k) not in seen,
            "duplicate or unexpected broad risk subject",
        )
        seen.add((n, k))
        if n == 10:
            _require(
                k in dev_lines
                and row["line_sha256"] == dev_lines[k]
                and row["original_register_sha256"] == dev["register_sha256"],
                "development risk reference mismatch",
            )
        else:
            _require(k in claims[n]["lines"], "missing risk source claim")
            c = claims[n]["lines"][k]
            _require(
                row["line_sha256"] == c["line_sha256"]
                and row["original_register_sha256"] == claims[n]["register"]
                and row["currency"] == c["currency"]
                and _decimal(row["original_native"]) == _decimal(c["amount_native"]),
                "native risk reference mismatch",
            )
    spv = binding["spv"]
    _require(spv.get("finance_eligible") is False, "SPV reliance flag")
    scope = spv["scope"]
    pairs = spv["line_hashes"]
    ids = scope["line_ids"]
    _require(
        bool(ids)
        and len(ids) == len(set(ids)) == len(pairs)
        and set(dict(pairs)) == set(ids),
        "SPV line census mismatch",
    )
    for k, pin in pairs:
        _require(
            k in claims[6]["lines"] and pin == claims[6]["lines"][k]["line_sha256"],
            "SPV native reference mismatch",
        )
    return len(seen)


def verify_producer_population(data: Mapping[str, Any]) -> dict[str, int]:
    """Independent semantic check after native artifact identity is verified.

    Exact linear claim scaling is deliberately restricted to this current fixture
    contract; non-linear/rounded alternative producer scopes require a new oracle.
    """
    _held(data)
    baseline = data["baseline"]
    _held(baseline)
    base = baseline["input_binding"]
    _held(base)
    _require(
        list(baseline["package_ids"]) == list(range(1, 16)),
        "baseline package census mismatch",
    )
    reference = _claims(base["plant"])
    _references(base, reference)
    base_risk = {(x["package"], x["line_id"]) for x in base["broad_risk"]["rows"]}
    counts = {
        "trials": 0,
        "producer_receipts": 0,
        "native_claims": 0,
        "risk_references": 0,
    }
    plan = None
    for i, trial in enumerate(data["mc"]["trial_receipts"]):
        _held(trial)
        _require(
            type(trial["trial_index"]) is int
            and trial["trial_index"] == i
            and list(trial["package_ids"]) == list(range(1, 16))
            and all(type(n) is int for n in trial["package_ids"]),
            "trial package or index mismatch",
        )
        _pin(trial["plan_sha256"])
        if plan is None:
            plan = trial["plan_sha256"]
        _require(trial["plan_sha256"] == plan, "mixed plan")
        binding = trial["input_binding"]
        _held(binding)
        _require(all(binding[k] == base[k] for k in _FIXED), "fixed input changed")
        _require(
            binding["trial_funding_derivation"]["parent_plan_sha256"] == plan
            and binding["trial_funding_derivation"]["template_sha256"]
            == base["funding_projection_sha256"],
            "funding parent mismatch",
        )
        sample, realized = trial["sample"], trial["realized_rate_multipliers"]
        _require(
            set(realized) == set(_FAMILIES.values())
            and set(sample)
            == {f"ann_c_multi_mc_fixture.{f}" for f in _FAMILIES.values()},
            "sample population mismatch",
        )
        actual = _claims(binding["plant"])
        with localcontext() as ctx:
            ctx.prec = 40
            for n, family in _FAMILIES.items():
                draw = sample[f"ann_c_multi_mc_fixture.{family}"]
                _require(type(draw) in (float, int), "sample type mismatch")
                d = _decimal(draw)
                factor = _decimal(realized[family])
                _require(
                    Decimal("0.9") <= d <= Decimal("1.1")
                    and factor == d.quantize(Decimal(".01"), rounding=ROUND_HALF_EVEN),
                    "sample multiplier mismatch",
                )
                lines, origin = actual[n]["lines"], reference[n]["lines"]
                _require(set(lines) == set(origin), "native claim census changed")
                for k, c in lines.items():
                    old = origin[k]
                    _require(
                        c["currency"] == old["currency"]
                        and c["consumer_id"] == old["consumer_id"]
                        and _decimal(c["amount_native"])
                        == _decimal(old["amount_native"]) * factor,
                        "native rate or claim identity mismatch",
                    )
                    counts["native_claims"] += 1
                if any(
                    _decimal(c["amount_native"]) != _decimal(origin[k]["amount_native"])
                    for k, c in lines.items()
                ):
                    _require(
                        actual[n]["register"] != reference[n]["register"],
                        "changed amount retained baseline register",
                    )
                counts["producer_receipts"] += 1
        counts["risk_references"] += _references(binding, actual)
        _require(
            {(x["package"], x["line_id"]) for x in binding["broad_risk"]["rows"]}
            == base_risk,
            "risk census changed",
        )
        _require(
            binding["spv"] == trial["spv"]
            and binding["vat_bridge"] == trial["vat_bridge"],
            "trial downstream binding mismatch",
        )
        counts["trials"] += 1
    _require(
        counts["trials"] >= 2 and counts["trials"] == data["mc"]["iterations"],
        "trial census mismatch",
    )
    return counts


def verify_joint_producer_consumer(
    output_dir: Path,
    *,
    trusted_receipt_sha256: str,
    expected_binding_sha256: str,
    expected_cohort: str,
) -> dict[str, Any]:
    """Reuse native receipt verification, then apply the independent claim checks."""
    receipt = verify_joint_ann_report(
        output_dir,
        trusted_receipt_sha256=trusted_receipt_sha256,
        expected_binding_sha256=expected_binding_sha256,
        expected_cohort=expected_cohort,
    )
    raw = (output_dir / FILES[0]).read_bytes()
    _require(
        sha256(raw).hexdigest() == receipt["files"][FILES[0]],
        "source changed after verification",
    )
    counts = verify_producer_population(json.loads(raw))
    return {
        **counts,
        "finance_eligible": False,
        "receipt_sha256": trusted_receipt_sha256,
        "cohort": expected_cohort,
    }
