"""Owner review of every original value and calculation the run intake does not ask (#2541).

The run intake questionnaire (:mod:`analytics.run_intake`, #2552) asks 55 headline
inputs. The synthetic ANN-C joint plan holds many more original values inside its cost
packages: quantities, unit rates, masses, dates, currencies, exchange rates, contract
terms. The joint execution also calculates results from them (plant capex and opex, debt
sizing, VAT bridge, funding rounding, transmission finance, SPV allocation, group cash).
The owner asked (2026-12-17) for all of those to be checked and verified as well.

This module does four things:

* :func:`plan_values` lists every reviewable input value in a joint plan: numbers, dates,
  flags, currencies and other plain values. Identifiers, hashes, source bytes, approval and
  coverage records are left out (they are bindings, not values to verify), and so are the
  terms #2552 already asks.
* :func:`calculated_values` runs the joint execution once and lists every calculated
  result, each with a plain statement of how it is calculated.
* :func:`render_review_html` renders a self-contained page (no network) with one row per
  value, grouped by package, where the owner marks each value verified or needing change,
  with a proposed value and a note. It downloads a review submission.
* :func:`build_review_record` checks that submission against the exact inventory (by
  digest) and writes a hashed review record. The record is never finance-eligible and
  changes nothing: a "needs change" row is a request, applied in a later change.

CLI (``scripts/value_review.py``; argparse stays out of ``analytics/``, R3)::

    python scripts/value_review.py render --out values.html
    python scripts/value_review.py build review.json --out review_record.json
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from analytics.run_manifest import config_sha256

INVENTORY_SCHEMA = "dutchbay.value_review.inventory.v1"
SUBMISSION_SCHEMA = "dutchbay.value_review.submission.v1"
RECORD_SCHEMA = "dutchbay.value_review.record.v1"
REVIEW_STATUSES = ("unreviewed", "verified", "needs_change")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

#: Plan paths whose values the run intake questionnaire (#2552) already asks.
INTAKE_COVERED = (
    re.compile(r"^group_cash_scope\."),
    re.compile(r"^vat_bridge_terms\[\d+\]\.(draw_date|recovery_date|annual_rate)$"),
    re.compile(r"^escalation\.(escalation_pct|price_vintage)$"),
    re.compile(r"^risk\.(method|uncertainty_pct|confidence|estimate_class)$"),
    re.compile(
        r"^(replaced_development_capex_usd|replaced_development_opex_usd|"
        r"replaced_invoice_cif_usd|contemporaneous_vat_recovery)$"
    ),
)
#: Containers that hold bindings (hashes, approvals, raw source documents), not values.
_SKIP_CONTAINERS = frozenset(
    {"source_bytes", "approvals", "approval", "coverage", "transfer_source_bytes"}
)
#: Calculated result groups, with how each is calculated.
CALCULATIONS: Dict[str, str] = {
    "plant_capex_usd": (
        "Total plant capital cost in USD: the plant packages' built-up cost (tower, "
        "logistics, civil, erection, electrical, BESS), development capex, the imported "
        "goods' CIF value and net statutory import levies, tower escalation and QRA "
        "provision (plus any broad-risk escalation and QRA), financing fees, and the "
        "fixture's retained other capex after the replaced development capex and CIF "
        "are taken out. Each line is listed under input_binding.plant_capex_breakdown_usd."
    ),
    "plant_annual_opex_usd": (
        "Yearly operating cost in USD: the fixture base opex less the replaced wind "
        "opex, plus the wind and BESS service agreements, plus development opex less "
        "the replaced development opex."
    ),
    "input_binding.plant_capex_breakdown_usd": (
        "The capital cost build-up behind plant_capex_usd, line by line in USD, after "
        "the package costs replace the fixture's top-down lines."
    ),
    "input_binding.imports": (
        "Import cost bridge: gross landed cost, CIF value, recoverable VAT and net cost "
        "in LKR, the net statutory levy in USD at the fixture exchange rate, and the "
        "USD rounding residual."
    ),
    "input_binding.risk": (
        "Tower escalation and QRA provision in USD, from the risk register and the "
        "escalation and risk terms."
    ),
    "input_binding.broad_risk": (
        "Additional escalation and QRA by package in USD, when broad risk applies."
    ),
    "input_binding.plant.lifecycle_rows": (
        "BESS lifecycle by year: augmentation capex and revenue in LKR, which must equal "
        "the plant annual rows."
    ),
    "plant_kpis": (
        "Plant headline results from the canonical finance engine run on the built-up "
        "costs: CFADS, DSCR statistics, NPV, IRR, debt, LLCR/PLCR and equity returns."
    ),
    "plant_annual_rows": (
        "The plant's year-by-year cash flow: generation, revenue, opex, tax, CFADS, "
        "debt service and equity cash."
    ),
    "plant_debt_result": (
        "Debt sizing and service by tranche: principal, interest during construction, "
        "repayments and DSCR by year."
    ),
    "plant_equity_distribution": (
        "Equity cash flows after debt service, reserves and lock-up tests."
    ),
    "vat_bridge": (
        "Import VAT drawn on the bridge facility, interest at the bridge rate from draw "
        "to recovery date, and the recovery cash flow."
    ),
    "funding": "Construction funding register lines (capex, fee, IDC) as reconciled.",
    "funding_rounding_receipt": (
        "How raw IDC by period and senior debt were rounded to cents and balanced so "
        "funding equals uses exactly."
    ),
    "transmission_finance": (
        "Transmission line finance: investment, debt share, interest, tenor, annuity "
        "receipts by year and the transmission NPV."
    ),
    "spv": (
        "Each owner SPV's share of the shared BESS invoices and the reimbursement "
        "transfers between them."
    ),
    "group_cash_projection": (
        "Plant and transmission cash flows on one timeline, discounted at the common "
        "project and equity rates, with recovered VAT translated at the recovery FX."
    ),
    "group_npv": "Group net present value, where the scope allows one.",
}


#: Result sub-trees that carry inputs through unchanged. They are listed as
#: ``echoed`` rows, not as calculated values.
ECHOED_INPUTS = tuple(
    re.compile(p)
    for p in (
        r"^group_cash_projection\.scope\.",
        r"^transmission_finance\.terms\.",
        r"^transmission_finance\.input_years\[",
        r"^spv\.scope\.",
        r"^vat_bridge\.events\[\d+\]\.terms\.",
        r"^plant_debt_result\.funding\.",
        r"^plant_equity_distribution\.metadata\.",
    )
)


class ValueReviewError(ValueError):
    """An inventory or review submission is malformed or stale."""


@dataclass(frozen=True)
class ValueRow:
    """One value for the owner to verify."""

    key: str
    kind: str  # "input", "calculated" or "echoed" (an input carried into the result)
    group: str
    path: str
    value: str
    unit: str

    def to_dict(self) -> Dict[str, str]:
        """Return the row as a plain mapping."""
        return {
            "key": self.key,
            "kind": self.kind,
            "group": self.group,
            "path": self.path,
            "value": self.value,
            "unit": self.unit,
        }


_UNIT_TOKENS = {
    "usd": "USD",
    "lkr": "LKR",
    "mwh": "MWh",
    "mw": "MW",
    "kwh": "kWh",
    "kw": "kW",
    "t": "tonne",
    "kg": "kg",
    "m": "metre",
    "km": "km",
    "year": "year",
    "month": "month",
    "unit": "unit",
    "lift": "lift",
}
_SUFFIX_UNITS = (
    ("_usd", "USD"),
    ("_lkr", "LKR"),
    ("_cents", "US cents"),
    ("_minor", "minor currency units (1/100 of the row's currency)"),
    ("_bps", "basis points"),
    ("_pct", "percent"),
    ("_mwh", "MWh"),
    ("_mw", "MW"),
    ("_kwh", "kWh"),
    ("_kv", "kV"),
    ("_mva", "MVA"),
    ("_t", "tonnes"),
    ("_m", "metres"),
    ("_years", "years"),
    ("_year", "year"),
    ("_months", "months"),
    ("_date", "date"),
)
#: Money names without a unit suffix, by where they sit in the joint result. The
#: debt engine carries every tranche in USD; its ``*_m`` names hold full amounts,
#: not millions.
_PATH_UNITS = tuple(
    (re.compile(pattern), unit)
    for pattern, unit in (
        (r"\.idc_by_year_cents\[\d+\]\[0\]$", "year"),
        (r"\.idc_by_year_cents\[\d+\]\[1\]$", "US cents"),
        (r"_cents\.|_cents\[", "US cents"),
        (r"\.dscr_by_year\.", "ratio (DSCR)"),
        (
            r"^plant_debt_result\.(usd|lkr|dfi)\.(principal|idc)(_m)?$",
            "USD (tranche amount; the _m name holds the full amount, not millions)",
        ),
        (
            r"^plant_debt_result\.total_idc(_m)?$",
            "USD (the _m name holds the full amount)",
        ),
        (
            r"^plant_debt_result\.(principal_by_tranche|idc_by_tranche|debt_schedules)\.",
            "USD",
        ),
        (
            r"^plant_debt_result\.(debt_total|debt_outstanding|debt_service_total|"
            r"interest_total|total_service|balloon_interest|balloon_interest_paid|"
            r"balloon_resolution)(\[|$)",
            "USD",
        ),
        (
            r"^plant_annual_rows\[\d+\]\.(cf_pre_debt|cf_after_debt|debt_service_total)$",
            "USD",
        ),
        (r"^plant_annual_rows\[\d+\]\.grid_loss$", "kWh"),
        (r"^plant_annual_rows\[\d+\]\.carried_forward_losses$", "LKR"),
        (r"(^|\.)(npv|project_npv|equity_npv)$", "USD"),
        (r"(^|[._])fx_(rate|avg|min|max)$|^fx_rate$", "LKR per USD"),
        (r"^vat_bridge\.events\[\d+\]\.liability\[\d+\]\.(?!year$)", "LKR"),
        (
            r"^spv\.allocation_rows\[\d+\]\.(accounting_expense|accounting_ppe|"
            r"beneficiary_cost|funding_cash|vat_receivable|unresolved_cost|unsettled_funding_difference)$",
            "functional currency (see the row's functional_currency)",
        ),
        (r"(cash_on_cash|moic|multiple)(\[|$)", "multiple (times)"),
    )
)


_NUMERIC_TEXT = re.compile(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?(/\d+)?$")
#: Plain names with no unit suffix, read the same wherever they appear.
_NAME_UNITS = (
    (
        re.compile(
            r"^(count|quantity|crew|nonoperator_crew|slots|circuits|"
            r"equity_cashflow_sign_changes)$"
        ),
        "count",
    ),
    (re.compile(r"^package$"), "package number"),
    (re.compile(r"(^|_)(period|periods|index)$"), "period number"),
    (re.compile(r"_digits$"), "digits"),
    (re.compile(r"^(hours_each|shift_hours|duration_h)$"), "hours"),
    (re.compile(r"_km$"), "km"),
    (
        re.compile(
            r"(weight|^owner_allocations|^factor|^soh|soh$|_fade$|_multiplier$|"
            r"^confidence$)"
        ),
        "ratio",
    ),
    (
        re.compile(r"^(amount|amount_native|rate|original_native)$"),
        "native currency (see the row currency)",
    ),
    (re.compile(r"^(hs_code|incoterm_edition|estimate_class)$"), "code"),
    (re.compile(r"^rating$"), "rating (in the spec's own unit)"),
    (re.compile(r"_fx$|^fx_lkr_per_usd$"), "LKR per USD"),
    (re.compile(r"^tax_holiday_applied$"), "flag (1 = applied)"),
    (
        re.compile(
            r"^(balloon_resolution|balloon_residual|balloon_remaining|"
            r"senior_fee_deferred_residual|usd_rounding_residual)$"
        ),
        "USD",
    ),
    (re.compile(r"^balloon_covenant_breach$"), "flag (1 = breach)"),
)


def _is_number(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_NUMERIC_TEXT.match(value.strip()))
    return isinstance(value, (int, float, Decimal, Fraction)) and not isinstance(
        value, bool
    )


def _unit(name: str, value: Any, path: str = "") -> str:
    """The unit of one value, from its name and, for unsuffixed money, its place.

    Only numbers get a numeric unit: flags read yes/no, and status text gets none.
    """
    n = name.lower()
    if isinstance(value, bool):
        return "yes/no"
    if isinstance(value, (date, datetime)) or n.endswith("_date"):
        return "date"
    if not _is_number(value):
        if n in {"currency", "native_currency", "functional_currency"} or n.endswith(
            "_currency"
        ):
            return "currency code"
        return ""
    for pattern, unit in _PATH_UNITS:
        if pattern.search(path):
            return unit
    if n == "wht_on_interest" or path.endswith(".wht_on_interest"):
        return "LKR"
    if n == "min_dscr_period" or path.endswith(".min_dscr_period"):
        return "ratio (DSCR)"
    if n == "functional_per_invoice" or path.endswith(".functional_per_invoice"):
        return "functional currency per invoice currency"
    if "_per_" in n:
        head, tail = n.split("_per_", 1)
        num = _UNIT_TOKENS.get(head.rsplit("_", 1)[-1], "")
        den = " per ".join(_UNIT_TOKENS.get(t, t) for t in tail.split("_"))
        return f"{num or 'currency (see the row currency)'} per {den}"
    if (
        n in {"balloon_pct", "max_balloon_pct", "risk_haircut_pct"}
        or path.endswith(
            ("_pct", ".balloon_pct", ".max_balloon_pct", ".risk_haircut_pct")
        )
        and n in {"balloon_pct", "max_balloon_pct", "risk_haircut_pct"}
    ):
        return "fraction (0-1)"
    for suffix, unit in _SUFFIX_UNITS:
        if n.endswith(suffix):
            return unit
    if n == "year" or n.endswith("_year"):
        return "year"
    for pattern, unit in _NAME_UNITS:
        if pattern.search(n):
            return unit
    if n == "native_rate":
        return "native currency per unit (see the row currency)"
    if n.endswith("_rate") or n == "discount_rate_used":
        yearly = ("discount", "interest", "annual", "debt", "fee", "equity", "project")
        return "ratio (per year)" if any(k in n for k in yearly) else "ratio"
    if any(k in n for k in ("dscr", "irr", "llcr", "plcr", "fraction", "share")):
        return "ratio"
    return ""


def _text(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Fraction):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _skip_name(name: str) -> bool:
    n = name.lower()
    return (
        n.endswith("sha256")
        or n.endswith("_sha")
        or n.endswith("_id")
        or n.endswith("_ids")
        or n in {"id", "ids", "schema", "line_hashes", "purpose"}
    )


def _leaves(obj: Any, path: str, name: str) -> Iterable[Tuple[str, str, Any]]:
    if name in _SKIP_CONTAINERS or _skip_name(name) or isinstance(obj, bytes):
        return
    if is_dataclass(obj) and not isinstance(obj, type):
        for f in fields(obj):
            child = f"{path}.{f.name}" if path else f.name
            yield from _leaves(getattr(obj, f.name), child, f.name)
    elif isinstance(obj, Mapping):
        for k in sorted(obj, key=str):
            child = f"{path}.{k}" if path else str(k)
            yield from _leaves(obj[k], child, str(k))
    elif isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            yield from _leaves(item, f"{path}[{i}]", name)
    elif obj is None:
        return
    elif isinstance(obj, str) and _SHA256.match(obj):
        return
    elif isinstance(
        obj, (bool, int, float, Decimal, Fraction, str, date, datetime, Enum)
    ):
        yield path, name, obj


def _group(path: str) -> str:
    head = re.split(r"[.\[]", path, maxsplit=1)[0]
    if head == "plant":
        parts = re.split(r"[.\[]", path)
        return f"plant.{parts[1]}" if len(parts) > 1 else head
    return head


def plan_values(plan: Any) -> List[ValueRow]:
    """Every reviewable input value of ``plan`` that #2552 does not already ask."""
    request = getattr(plan, "request", plan)
    rows: List[ValueRow] = []
    for path, name, value in _leaves(request, "", ""):
        if any(p.match(path) for p in INTAKE_COVERED):
            continue
        rows.append(
            ValueRow(
                key=f"input:{path}",
                kind="input",
                group=_group(path),
                path=path,
                value=_text(value),
                unit=_unit(name, value, path),
            )
        )
    return rows


def _subtree(result: Mapping[str, Any], group: str) -> Any:
    node: Any = result
    for part in group.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def calculated_values(result: Mapping[str, Any]) -> List[ValueRow]:
    """Every calculated result of a joint execution, grouped as in :data:`CALCULATIONS`.

    Leaves under :data:`ECHOED_INPUTS` are inputs carried through, listed as ``echoed``.
    """
    rows: List[ValueRow] = []
    for group in CALCULATIONS:
        node = _subtree(result, group)
        if node is None:
            continue
        name = group.rsplit(".", 1)[-1]
        for path, leaf, value in _leaves(node, group, name):
            echoed = any(p.match(path) for p in ECHOED_INPUTS)
            rows.append(
                ValueRow(
                    key=f"{'echoed' if echoed else 'calculated'}:{path}",
                    kind="echoed" if echoed else "calculated",
                    group=group,
                    path=path,
                    value=_text(value),
                    unit=_unit(leaf, value, path),
                )
            )
    return rows


def build_inventory(
    plan: Any, config: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    """The full inventory: input values, and calculated values when ``config`` is given."""
    rows = plan_values(plan)
    if config is not None:
        from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann

        rows += calculated_values(execute_joint_ann(config, plan.request))
    keys = [r.key for r in rows]
    if len(set(keys)) != len(keys):
        raise ValueReviewError("inventory keys must be unique")
    body = {
        "schema": INVENTORY_SCHEMA,
        "rows": [r.to_dict() for r in rows],
        "calculations": {
            g: CALCULATIONS[g]
            for g in sorted({r.group for r in rows if r.kind != "input"})
        },
    }
    body["inventory_sha256"] = config_sha256({"value_review_inventory": body})
    return body


def _check_inventory(inventory: Mapping[str, Any]) -> None:
    if not isinstance(inventory, Mapping):
        raise ValueReviewError("inventory must be a JSON object")
    body = {k: v for k, v in inventory.items() if k != "inventory_sha256"}
    if inventory.get("schema") != INVENTORY_SCHEMA or inventory.get(
        "inventory_sha256"
    ) != config_sha256({"value_review_inventory": body}):
        raise ValueReviewError("inventory is not intact")


def _entry_text(value: Any) -> str:
    """Text of a proposed value or note; ``None`` is empty, while 0, 0.0 and False stay."""
    return "" if value is None else _text(value).strip()


def build_review_record(
    submission: Mapping[str, Any], inventory: Mapping[str, Any]
) -> Dict[str, Any]:
    """Validate a review submission against ``inventory`` into a hashed record."""
    _check_inventory(inventory)
    if not isinstance(submission, Mapping):
        raise ValueReviewError("submission must be a JSON object")
    if submission.get("schema") != SUBMISSION_SCHEMA:
        raise ValueReviewError(f"submission schema must be {SUBMISSION_SCHEMA}")
    if submission.get("inventory_sha256") != inventory["inventory_sha256"]:
        raise ValueReviewError(
            "the review was made against different values; re-render and review again"
        )
    reviewer = submission.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueReviewError("reviewer must be named")
    reviews = submission.get("reviews", {})
    if not isinstance(reviews, Mapping):
        raise ValueReviewError("reviews must be an object")
    by_key = {r["key"]: r for r in inventory["rows"]}
    unknown = sorted(set(reviews) - set(by_key))
    if unknown:
        raise ValueReviewError(f"reviews name unknown values: {unknown[:5]}")
    out: Dict[str, Dict[str, str]] = {}
    for key, entry in sorted(reviews.items()):
        if not isinstance(entry, Mapping) or not set(entry) <= {
            "status",
            "proposed",
            "note",
        }:
            raise ValueReviewError(f"{key}: review must be {{status, proposed, note}}")
        status = entry.get("status")
        if status not in REVIEW_STATUSES:
            raise ValueReviewError(
                f"{key}: status must be one of {list(REVIEW_STATUSES)}"
            )
        proposed = _entry_text(entry.get("proposed"))
        note = _entry_text(entry.get("note"))
        if status == "needs_change" and not (proposed or note):
            raise ValueReviewError(
                f"{key}: needs_change needs a proposed value or a note"
            )
        if status == "verified" and proposed:
            raise ValueReviewError(f"{key}: a verified value takes no proposed value")
        if status == "unreviewed" and not (proposed or note):
            continue
        clean = {"status": status}
        if proposed:
            clean["proposed"] = proposed
        if note:
            clean["note"] = note
        out[key] = clean
    counts = {
        s: sum(1 for e in out.values() if e["status"] == s) for s in REVIEW_STATUSES[1:]
    }
    counts["unreviewed"] = len(by_key) - counts["verified"] - counts["needs_change"]
    groups: Dict[str, Dict[str, int]] = {}
    for key, row in by_key.items():
        g = groups.setdefault(
            row["group"], {"total": 0, "verified": 0, "needs_change": 0}
        )
        g["total"] += 1
        status = out.get(key, {}).get("status")
        if status in ("verified", "needs_change"):
            g[status] += 1
    record: Dict[str, Any] = {
        "schema": RECORD_SCHEMA,
        "inventory_sha256": inventory["inventory_sha256"],
        "reviewer": reviewer.strip(),
        "reviews": out,
        "summary": {
            **counts,
            "total": len(by_key),
            "groups": groups,
            "needs_change": [
                {"key": k, "current": by_key[k]["value"], **e}
                for k, e in out.items()
                if e["status"] == "needs_change"
            ],
        },
        "finance_eligible": False,
    }
    record["summary"]["needs_change_count"] = counts["needs_change"]
    record["record_sha256"] = config_sha256({"value_review_record": record})
    return record


_CSS = """
:root{--fg:#1d2430;--muted:#5b6575;--line:#d9dee6;--accent:#1f5fae;--bg:#fff;--soft:#f5f7fa;
--warn:#a35a00}@media (prefers-color-scheme:dark){:root{--fg:#e7ebf0;--muted:#a3acb9;
--line:#39414d;--accent:#7fb0ef;--bg:#161a20;--soft:#1f252d;--warn:#f0b35a}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,sans-serif;color:var(--fg);
background:var(--bg)}main{max-width:1400px;margin:0 auto;padding:24px}
h1{font-size:1.5rem;margin:0 0 4px}.muted{color:var(--muted)}
.bar{display:flex;gap:12px;flex-wrap:wrap;align-items:end;margin:12px 0 18px}
.bar>div{flex:1 1 220px}input,select,textarea{font:inherit;color:inherit;background:var(--soft);
border:1px solid var(--line);border-radius:6px;padding:4px 7px;width:100%}
details{border:1px solid var(--line);border-radius:8px;margin:0 0 10px;padding:6px 12px}
summary{cursor:pointer;font-weight:600}summary .count{font-weight:400;color:var(--muted)}
table{width:100%;border-collapse:collapse;margin:8px 0}th,td{text-align:left;padding:4px 6px;
border-top:1px solid var(--line);vertical-align:top}th{font-size:.8rem;color:var(--muted)}
td.path{font-family:ui-monospace,monospace;font-size:.8rem;word-break:break-all}
td.val{font-family:ui-monospace,monospace}tr.needs_change td{color:var(--warn)}
button{font:inherit;border:1px solid var(--accent);color:var(--accent);background:transparent;
border-radius:6px;padding:5px 12px;cursor:pointer}button.primary{background:var(--accent);
color:var(--bg)}textarea.out{min-height:160px;font-family:ui-monospace,monospace;font-size:.8rem}
"""

_JS = """
const D = JSON.parse(document.getElementById('inventory').textContent);
const $ = (s, el=document) => el.querySelector(s);
const state = {};
function rowsFor(g){ return D.rows.filter(r => r.group === g); }
function render(){
  const q = $('#filter').value.trim().toLowerCase(); const kind = $('#kind').value;
  const host = $('#groups'); host.innerHTML = '';
  const groups = [...new Set(D.rows.map(r => r.group))];
  for (const g of groups){
    const rows = rowsFor(g).filter(r => (kind === 'all' || r.kind === kind)
      && (!q || (r.path + ' ' + r.value).toLowerCase().includes(q)));
    if (!rows.length) continue;
    const d = document.createElement('details'); if (q) d.open = true;
    const done = rows.filter(r => state[r.key] && state[r.key].status !== 'unreviewed').length;
    d.innerHTML = '<summary></summary>';
    const s = $('summary', d); s.textContent = g + ' ';
    const c = document.createElement('span'); c.className = 'count';
    c.textContent = '(' + rows.length + ' values, ' + done + ' reviewed)'; s.appendChild(c);
    if (D.calculations[g]){ const p = document.createElement('p'); p.className = 'muted';
      p.textContent = 'How it is calculated: ' + D.calculations[g]; d.appendChild(p); }
    const t = document.createElement('table');
    t.innerHTML = '<thead><tr><th>Value path</th><th>Current value</th><th>Unit</th><th>Review</th>'
      + '<th>Proposed value</th><th>Note</th></tr></thead><tbody></tbody>';
    const tb = $('tbody', t);
    for (const r of rows){
      const st = state[r.key] || {status: 'unreviewed', proposed: '', note: ''};
      const tr = document.createElement('tr'); tr.className = st.status;
      tr.innerHTML = '<td class="path"></td><td class="val"></td><td></td><td></td><td></td><td></td>';
      tr.children[0].textContent = (r.kind === 'calculated' ? '= ' : r.kind === 'echoed' ? '\u2261 ' : '') + r.path;
      tr.children[1].textContent = r.value; tr.children[2].textContent = r.unit;
      const sel = document.createElement('select');
      for (const v of D.statuses){ const o = document.createElement('option'); o.value = v;
        o.textContent = v.replace('_', ' '); sel.appendChild(o); }
      sel.value = st.status;
      const prop = document.createElement('input'); prop.value = st.proposed || '';
      const note = document.createElement('input'); note.value = st.note || '';
      const save = () => { state[r.key] = {status: sel.value, proposed: prop.value, note: note.value};
        tr.className = sel.value; update(); };
      sel.onchange = save; prop.oninput = save; note.oninput = save;
      tr.children[3].appendChild(sel); tr.children[4].appendChild(prop); tr.children[5].appendChild(note);
      tb.appendChild(tr);
    }
    const all = document.createElement('button'); all.type = 'button';
    all.textContent = 'Mark the unreviewed values shown here as verified';
    all.onclick = () => { for (const r of rows){ if (!state[r.key] || state[r.key].status === 'unreviewed')
      state[r.key] = {status: 'verified', proposed: '', note: ''}; } render(); };
    d.append(t, all); host.appendChild(d);
  }
  update();
}
function submission(){
  const reviews = {};
  for (const [k, v] of Object.entries(state)){
    if (v.status === 'unreviewed' && !v.proposed && !v.note) continue;
    const e = {status: v.status};
    if (v.proposed) e.proposed = v.proposed; if (v.note) e.note = v.note; reviews[k] = e;
  }
  return {schema: D.submission_schema, inventory_sha256: D.inventory_sha256,
    reviewer: $('#reviewer').value.trim(), reviews};
}
function update(){
  const s = submission(); $('#out').value = JSON.stringify(s, null, 2);
  const v = Object.values(s.reviews);
  $('#tally').textContent = D.rows.length + ' values: ' + v.filter(x => x.status === 'verified').length
    + ' verified, ' + v.filter(x => x.status === 'needs_change').length + ' need change';
}
function download(){
  const blob = new Blob([$('#out').value + '\\n'], {type: 'application/json'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = 'value_review.submission.json'; a.click();
}
$('#filter').oninput = render; $('#kind').onchange = render; $('#reviewer').oninput = update;
$('#download').onclick = download; render();
"""


def render_review_html(inventory: Mapping[str, Any]) -> str:
    """Render the self-contained review page for ``inventory``."""
    _check_inventory(inventory)
    payload = {
        "submission_schema": SUBMISSION_SCHEMA,
        "inventory_sha256": inventory["inventory_sha256"],
        "statuses": list(REVIEW_STATUSES),
        "rows": inventory["rows"],
        "calculations": inventory["calculations"],
    }
    data = json.dumps(payload, sort_keys=True).replace("</", "<\\/")
    inputs = sum(1 for r in inventory["rows"] if r["kind"] == "input")
    echoed = sum(1 for r in inventory["rows"] if r["kind"] == "echoed")
    calculated = len(inventory["rows"]) - inputs - echoed
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Original values review</title><style>{_CSS}</style></head>
<body><main>
<h1>Original values review</h1>
<p class="muted">Every original value inside the ANN-C cost packages ({inputs}) and every
value the joint run calculates from them ({calculated}, marked =), plus the inputs the run
carries into its result unchanged ({echoed}, marked &#8801;), apart from the inputs the
run intake questionnaire already asks. Mark each value verified, or needing change with the
value it should be or a note. Then download the review and record it with
<code>python scripts/value_review.py build</code>. Values are synthetic until replaced, and a
review changes nothing by itself.</p>
<div class="bar">
<div><label for="reviewer">Reviewer</label><input id="reviewer" placeholder="Your name"></div>
<div><label for="kind">Show</label><select id="kind"><option value="all">All values</option>
<option value="input">Original inputs</option><option value="calculated">Calculated</option>
<option value="echoed">Echoed inputs</option>
</select></div>
<div><label for="filter">Filter</label><input id="filter" placeholder="Path or value"></div>
<div><strong id="tally"></strong></div>
</div>
<div id="groups"></div>
<h2>Review submission</h2>
<textarea class="out" id="out" readonly aria-label="Review submission JSON"></textarea>
<p><button type="button" class="primary" id="download">Download review</button></p>
<p class="muted">Inventory {html.escape(str(inventory["inventory_sha256"]))}</p>
</main>
<script type="application/json" id="inventory">{data}</script>
<script>{_JS}</script>
</body></html>
"""


def verify_review_record(
    record: Mapping[str, Any], inventory: Mapping[str, Any]
) -> None:
    """Raise unless ``record`` is an intact review of ``inventory``."""
    if not isinstance(record, Mapping):
        raise ValueReviewError("review record must be a JSON object")
    _check_inventory(inventory)
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    if (
        record.get("schema") != RECORD_SCHEMA
        or record.get("inventory_sha256") != inventory["inventory_sha256"]
        or record.get("finance_eligible") is not False
        or record.get("record_sha256") != config_sha256({"value_review_record": body})
    ):
        raise ValueReviewError("review record is not intact for this inventory")


__all__ = [
    "ECHOED_INPUTS",
    "CALCULATIONS",
    "INTAKE_COVERED",
    "REVIEW_STATUSES",
    "ValueReviewError",
    "ValueRow",
    "build_inventory",
    "build_review_record",
    "calculated_values",
    "plan_values",
    "render_review_html",
    "verify_review_record",
]
