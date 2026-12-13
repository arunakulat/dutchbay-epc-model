"""Independent legal-entity books for two participants in shared infrastructure.

Explicit synthetic recognition assumptions only. No parent, consolidation, NCI,
tax pooling or cross-guarantee inferred. Integer LKR minor units, annual arrears.
Reuse existing exact accounting oracles; not a substitute for native finance
or authenticated chronological energy/contract data.
"""

from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Any, Literal

from analytics.run_manifest import config_sha256
from finance.irr import npv
from finance.project_accounting_schedules import (
    FixedPayment,
    amortised_cost,
    present_value,
)
from finance.project_shared_accounting import (
    impairment_loss,
    ordinary_deferred_tax,
    split_minor,
)

F = Fraction
Kind = Literal["BESS", "GRID"]
Mode = Literal[
    "direct_interests",
    "owner_service",
    "unresolved",
    "lease",
    "joint_venture",
    "concession",
]


@dataclass(frozen=True)
class PartyTerms:
    entity: str
    wind_lkr_cents: int
    wind_usd_cents: int
    wind_life: int
    opening_cash_cents: int
    tariff_lkr_cents_kwh: int
    annual_opex_lkr_cents: int
    annual_opex_usd_cents: int
    debt_payments_lkr_cents: tuple[int, ...]
    debt_eir: Fraction
    tax_rate: Fraction
    tax_depreciation: Fraction
    dta_recovery_probable: bool
    coverage_floor: Fraction
    source: str


@dataclass(frozen=True)
class SharedTerms:
    asset_id: str
    kind: Kind
    mode: Mode
    lkr_cost_cents: int
    usd_cost_cents: int
    life: int
    ownership: tuple[tuple[str, Fraction], ...]
    operating_obligations: tuple[tuple[str, Fraction], ...]
    annual_opex_lkr_cents: int
    service_owner: str
    annual_fees_cents: tuple[int, ...]
    annual_payments_cents: tuple[int, ...]
    rights_source: str


@dataclass(frozen=True)
class EnergyYear:
    entity: str
    year: int
    generation_wh: int
    charge_wh: int
    discharge_wh: int
    storage_losses_wh: int
    curtailment_wh: int
    export_wh: int
    grid_losses_wh: int
    opening_storage_wh: int
    closing_storage_wh: int


@dataclass(frozen=True)
class ImpairmentCase:
    entity: str
    asset_id: str
    year: int
    viu_lkr_cents: int
    fvlcd_lkr_cents: int
    source: str


@dataclass(frozen=True)
class PairPlan:
    parties: tuple[PartyTerms, PartyTerms]
    shared: tuple[SharedTerms, SharedTerms]
    energy: tuple[EnergyYear, ...]
    impairments: tuple[ImpairmentCase, ...]
    start_year: int
    years: int
    storage_capacity_wh: int
    initial_fx_lkr_usd: Fraction
    annual_fx_drift: Fraction
    common_discount: Fraction
    source: str
    synthetic_only: bool = True


def _label(x: str) -> bool:
    return type(x) is str and bool(x.strip()) and x == x.strip()


def _ints(*xs: int) -> None:
    if any(type(x) is not int or x < 0 for x in xs):
        raise ValueError("nonnegative exact integer units required")


def _fraction(x: Fraction, low: Fraction, high: Fraction) -> None:
    if type(x) is not Fraction or not low <= x <= high:
        raise ValueError("explicit rational range required")


def _weights(
    rows: tuple[tuple[str, Fraction], ...], ids: set[str]
) -> dict[str, Fraction]:
    w = dict(rows)
    if len(rows) != 2 or set(w) != ids:
        raise ValueError("exact separate entity allocation population required")
    for v in w.values():
        _fraction(v, F(0), F(1))
    if sum(w.values()) != 1:
        raise ValueError("allocation must sum to one")
    return w


class Book:
    """Explicit bounded account ledger; no statutory group scope."""

    def __init__(self, entity: str) -> None:
        self.entity = entity
        self.bal: dict[str, int] = {}
        self.journals: list[dict[str, Any]] = []

    def post(
        self, ref: str, dr: str, cr: str, cents: int, cash_category: str = ""
    ) -> None:
        _ints(cents)
        if not cents:
            return
        if not _label(ref) or dr == cr or any(j["id"] == ref for j in self.journals):
            raise ValueError("invalid or duplicate journal")
        has_cash = "cash" in (dr, cr)
        if cash_category not in (
            "",
            "operating",
            "investing",
            "financing",
        ) or has_cash != (cash_category in ("operating", "investing", "financing")):
            raise ValueError("explicit cash classification required")
        self.bal[dr] = self.bal.get(dr, 0) + cents
        self.bal[cr] = self.bal.get(cr, 0) - cents
        self.journals.append(
            {
                "id": ref,
                "debit": dr,
                "credit": cr,
                "cents": cents,
                "cash_category": cash_category,
            }
        )

    def move(self, ref: str, dr: str, cr: str, cents: int) -> None:
        self.post(ref, dr, cr, cents) if cents >= 0 else self.post(ref, cr, dr, -cents)

    def get(self, account: str) -> int:
        return self.bal.get(account, 0)

    def total(self, prefix: str) -> int:
        return sum(v for k, v in self.bal.items() if k.startswith(prefix))

    def position(self, current_debt: int) -> dict[str, Any]:
        cash = self.get("cash")
        ppe = self.total("ppe:")
        ar = self.total("receivable:")
        dta = self.get("dta")
        dtl = -self.get("dtl")
        ap = -self.total("payable:")
        debt = -self.get("debt")
        capital = -self.get("capital")
        retained = -self.get("retained")
        if (
            sum(self.bal.values())
            or any(
                v < 0
                for v in (cash, ppe, ar, dta, dtl, ap, debt, capital, current_debt)
            )
            or current_debt > debt
            or any(
                v < 0
                for k, v in self.bal.items()
                if k.startswith(("ppe:", "receivable:"))
            )
            or any(v > 0 for k, v in self.bal.items() if k.startswith("payable:"))
        ):
            raise ValueError("unbalanced or unfunded standalone books")
        assets = cash + ppe + ar + dta
        liabilities = ap + debt + dtl
        equity = capital + retained
        if assets != liabilities + equity:
            raise ValueError("standalone position mismatch")
        return {
            "cash_cents": cash,
            "ppe_cents": ppe,
            "receivable_cents": ar,
            "dta_cents": dta,
            "assets_cents": assets,
            "payable_cents": ap,
            "debt_current_cents": current_debt,
            "debt_noncurrent_cents": debt - current_debt,
            "dtl_cents": dtl,
            "liabilities_cents": liabilities,
            "capital_cents": capital,
            "retained_cents": retained,
            "equity_cents": equity,
            "balance_difference_cents": 0,
        }


def execute_independent_pair(plan: PairPlan) -> dict[str, Any]:
    """Run complete bounded standalone annual books and management cash analysis."""
    if (
        type(plan) is not PairPlan
        or plan.synthetic_only is not True
        or not _label(plan.source)
        or type(plan.start_year) is not int
        or not 2027 <= plan.start_year <= 2050
        or type(plan.years) is not int
        or not 1 <= plan.years <= 30
    ):
        raise ValueError("explicit bounded synthetic scope required")
    ids = {p.entity for p in plan.parties}
    if len(plan.parties) != 2 or len(ids) != 2 or any(not _label(x) for x in ids):
        raise ValueError("two separate entities required")
    _ints(plan.storage_capacity_wh)
    if not plan.storage_capacity_wh:
        raise ValueError("positive shared energy capacity required")
    _fraction(plan.initial_fx_lkr_usd, F(1), F(100000))
    _fraction(plan.annual_fx_drift, F(-1, 2), F(1))
    _fraction(plan.common_discount, F(0), F(1))
    years = list(range(plan.start_year, plan.start_year + plan.years))
    parties = {p.entity: p for p in plan.parties}
    books = {e: Book(e) for e in sorted(ids)}
    assets: dict[str, dict[str, dict[str, int]]] = {e: {} for e in ids}

    def asset(e: str, k: str, cost: int, life: int) -> None:
        if k in assets[e] or not cost or type(life) is not int or life < 1:
            raise ValueError("unique positive asset and useful life required")
        assets[e][k] = {"cost": cost, "carrying": cost, "life": life, "tax_base": cost}

    for e, p in parties.items():
        _ints(
            p.wind_lkr_cents,
            p.wind_usd_cents,
            p.opening_cash_cents,
            p.tariff_lkr_cents_kwh,
            p.annual_opex_lkr_cents,
            p.annual_opex_usd_cents,
            *p.debt_payments_lkr_cents,
        )
        if (
            not _label(p.source)
            or type(p.dta_recovery_probable) is not bool
            or len(p.debt_payments_lkr_cents) > plan.years
        ):
            raise ValueError("explicit entity finance and tax source required")
        for v in (p.debt_eir, p.tax_rate, p.tax_depreciation):
            _fraction(v, F(0), F(1))
        _fraction(p.coverage_floor, F(1), F(10))
        asset(
            e,
            "wind",
            p.wind_lkr_cents + round(p.wind_usd_cents * plan.initial_fx_lkr_usd),
            p.wind_life,
        )
    if (
        len(plan.shared) != 2
        or {x.kind for x in plan.shared} != {"BESS", "GRID"}
        or len({x.asset_id for x in plan.shared}) != 2
    ):
        raise ValueError("one physical BESS and one physical grid asset required")
    shared_costs: dict[str, int] = {}
    allocs: dict[str, dict[str, int]] = {}
    opex: dict[str, dict[str, int]] = {}
    for s in plan.shared:
        if (
            not _label(s.asset_id)
            or s.asset_id == "wind"
            or not _label(s.rights_source)
        ):
            raise ValueError("explicit distinct contract identity required")
        if s.mode not in ("direct_interests", "owner_service"):
            raise ValueError(
                "contract classification not admitted: lease, JV, concession or unresolved rights require separate recognition"
            )
        _ints(
            s.lkr_cost_cents,
            s.usd_cost_cents,
            s.annual_opex_lkr_cents,
            *s.annual_fees_cents,
            *s.annual_payments_cents,
        )
        w = _weights(s.ownership, ids)
        ob = _weights(s.operating_obligations, ids)
        if s.mode == "direct_interests":
            if (
                s.service_owner
                or s.annual_fees_cents
                or s.annual_payments_cents
                or any(v <= 0 for v in w.values())
            ):
                raise ValueError(
                    "direct interests must not infer an internal service charge"
                )
        elif (
            s.service_owner not in ids
            or w[s.service_owner] != 1
            or ob[s.service_owner] != 1
            or len(s.annual_fees_cents) != plan.years
            or len(s.annual_payments_cents) != plan.years
        ):
            raise ValueError(
                "owner-service rights and full settlement schedule required"
            )
        cost = s.lkr_cost_cents + round(s.usd_cost_cents * plan.initial_fx_lkr_usd)
        if not cost:
            raise ValueError("positive shared asset cost required")
        shared_costs[s.asset_id] = cost
        allocs[s.asset_id] = split_minor(cost, w)
        opex[s.asset_id] = split_minor(s.annual_opex_lkr_cents, ob)
        for e, cost in allocs[s.asset_id].items():
            if cost:
                asset(e, s.asset_id, cost, s.life)
    energy = {(r.entity, r.year): r for r in plan.energy}
    if len(energy) != len(plan.energy) or set(energy) != {
        (e, y) for e in ids for y in years
    }:
        raise ValueError("complete unique source-tagged energy population required")
    imps = {(r.entity, r.asset_id, r.year): r for r in plan.impairments}
    if len(imps) != len(plan.impairments) or any(
        e not in ids or k not in assets[e] or y not in years for e, k, y in imps
    ):
        raise ValueError("invalid impairment subject population")
    for i in plan.impairments:
        _ints(i.viu_lkr_cents, i.fvlcd_lkr_cents)
        if not _label(i.source):
            raise ValueError("explicit impairment assessment source required")
    opening: dict[str, Any] = {}
    debtrows = {}
    capex = {}
    for e, p in parties.items():
        b = books[e]
        pay = tuple(
            FixedPayment(y, F(v, 100))
            for y, v in zip(
                years[: len(p.debt_payments_lkr_cents)],
                p.debt_payments_lkr_cents,
                strict=True,
            )
        )
        initial = present_value(pay, p.debt_eir) if pay else F(0)
        debtrows[e] = (
            amortised_cost(pay, p.debt_eir, initial, source=p.source) if pay else ()
        )
        capex[e] = sum(a["cost"] for a in assets[e].values())
        capital = capex[e] + p.opening_cash_cents - round(initial * 100)
        if capital <= 0:
            raise ValueError("explicit positive modeled formation equity required")
        b.post("formation-equity", "cash", "capital", capital, "financing")
        b.post("formation-loan", "cash", "debt", round(initial * 100), "financing")
        for k, a in assets[e].items():
            b.post("formation-" + k, "ppe:" + k, "cash", a["cost"], "investing")
        first = debtrows[e][0] if pay else None
        current = (
            round(first.opening * 100) - round(first.closing * 100) if first else 0
        )
        opening[e] = {
            "position": b.position(current),
            "journals": list(b.journals),
            "formation_equity_cents": capital,
            "capital_cost_cents": capex[e],
        }
    results = []
    inventory = dict.fromkeys(ids, 0)
    cash_vectors = {e: [-capex[e]] for e in ids}
    economic = [-sum(capex.values())]
    outstanding: dict[str, list[tuple[str, int]]] = {
        s.asset_id: [] for s in plan.shared
    }
    for idx, y in enumerate(years):
        fx = plan.initial_fx_lkr_usd * (1 + plan.annual_fx_drift) ** (idx + 1)
        if fx <= 0:
            raise ValueError("positive common FX required")
        year_energy = []
        opens = {
            e: books[e].position(
                -books[e].get("debt") - round(debtrows[e][idx].closing * 100)
                if idx < len(debtrows[e])
                else 0
            )
            for e in ids
        }
        for e in sorted(ids):
            b = books[e]
            b.journals = []
            p = parties[e]
            r = energy[e, y]
            _ints(
                r.generation_wh,
                r.charge_wh,
                r.discharge_wh,
                r.storage_losses_wh,
                r.curtailment_wh,
                r.export_wh,
                r.grid_losses_wh,
                r.opening_storage_wh,
                r.closing_storage_wh,
            )
            if (
                r.opening_storage_wh != inventory[e]
                or r.opening_storage_wh + r.charge_wh
                != r.discharge_wh + r.storage_losses_wh + r.closing_storage_wh
                or r.generation_wh + r.discharge_wh
                != r.charge_wh + r.curtailment_wh + r.grid_losses_wh + r.export_wh
            ):
                raise ValueError("source-tagged physical energy conservation failure")
            inventory[e] = r.closing_storage_wh
            year_energy.append(asdict(r))
            b.post(
                "external-energy",
                "cash",
                "revenue:energy",
                round(F(r.export_wh * p.tariff_lkr_cents_kwh, 1000)),
                "operating",
            )
            b.post(
                "external-opex",
                "expense:opex",
                "cash",
                p.annual_opex_lkr_cents + round(p.annual_opex_usd_cents * fx),
                "operating",
            )
        if (
            sum(inventory.values()) > plan.storage_capacity_wh
            or sum(r["opening_storage_wh"] for r in year_energy)
            > plan.storage_capacity_wh
        ):
            raise ValueError("shared stored energy capacity exceeded")
        settlements: list[dict[str, Any]] = []
        for s in plan.shared:
            for e in sorted(ids):
                books[e].post(
                    s.asset_id + "-opex",
                    "expense:shared",
                    "cash",
                    opex[s.asset_id][e],
                    "operating",
                )
            if s.mode == "owner_service":
                owner = s.service_owner
                user = next(e for e in ids if e != owner)
                owner_book = books[owner]
                b = books[user]
                key = s.asset_id
                fee = s.annual_fees_cents[idx]
                payment = s.annual_payments_cents[idx]
                ref = f"{key}-{y}"
                ar = owner_book.get("receivable:" + key)
                ap = -b.get("payable:" + key)
                if ar != ap or payment > ar + fee:
                    raise ValueError("reciprocal settlement amount mismatch")
                if fee:
                    outstanding[key].append((ref, fee))
                owner_book.post(
                    ref + "-invoice", "receivable:" + key, "revenue:shared", fee
                )
                b.post(
                    ref + "-invoice", "expense:shared-service", "payable:" + key, fee
                )
                remaining = payment
                applications = []
                for invoice_idx, invoice in enumerate(outstanding[key]):
                    amount = min(invoice[1], remaining)
                    outstanding[key][invoice_idx] = (invoice[0], invoice[1] - amount)
                    remaining -= amount
                    if amount:
                        applications.append({"invoice": invoice[0], "cents": amount})
                if remaining:
                    raise ValueError("unallocated settlement")
                owner_book.post(
                    ref + "-receipt", "cash", "receivable:" + key, payment, "operating"
                )
                b.post(ref + "-payment", "payable:" + key, "cash", payment, "operating")
                close = ar + fee - payment
                if (
                    owner_book.get("receivable:" + key) != close
                    or -b.get("payable:" + key) != close
                    or sum(v[1] for v in outstanding[key]) != close
                ):
                    raise ValueError("reciprocal invoice parity failure")
                settlements.append(
                    {
                        "contract": key,
                        "owner": owner,
                        "customer": user,
                        "opening_cents": ar,
                        "invoice_cents": fee,
                        "paid_cents": payment,
                        "closing_cents": close,
                        "applications": applications,
                    }
                )
        individual: dict[str, dict[str, Any]] = {}
        external_cash = 0
        internal_paid = sum(r["paid_cents"] for r in settlements)
        for e in sorted(ids):
            b = books[e]
            p = parties[e]
            prior = opens[e]
            component = []
            tax_dep = 0
            dta = dtl = 0
            unrecognized = 0
            for k, a in sorted(assets[e].items()):
                dep = (
                    round(F(a["carrying"], max(1, a["life"] - idx)))
                    if idx < a["life"]
                    else 0
                )
                a["carrying"] -= dep
                b.post("dep-" + k, "expense:depreciation", "ppe:" + k, dep)
                loss = 0
                if (e, k, y) in imps:
                    imp = imps[e, k, y]
                    loss = round(
                        impairment_loss(
                            F(a["carrying"], 100),
                            F(imp.viu_lkr_cents, 100),
                            F(imp.fvlcd_lkr_cents, 100),
                            cgu_evidence=imp.source,
                        )
                        * 100
                    )
                    a["carrying"] -= loss
                    b.post("impairment-" + k, "expense:impairment", "ppe:" + k, loss)
                td = min(a["tax_base"], round(a["cost"] * p.tax_depreciation))
                tax_dep += td
                a["tax_base"] -= td
                tax = ordinary_deferred_tax(
                    F(a["carrying"], 100),
                    F(a["tax_base"], 100),
                    p.tax_rate,
                    exception_review=p.source,
                    asset_recovery_probable=p.dta_recovery_probable,
                    recovery_evidence=p.source,
                )
                dta += round(tax["deferred_tax_asset"] * 100)
                dtl += round(tax["deferred_tax_liability"] * 100)
                unrecognized += round(tax["unrecognized_deferred_tax_asset"] * 100)
                component.append(
                    {
                        "asset_id": k,
                        **a,
                        "depreciation_cents": dep,
                        "impairment_cents": loss,
                        "tax_depreciation_cents": td,
                    }
                )
            interest = principal = service = next_principal = 0
            if idx < len(debtrows[e]):
                d = debtrows[e][idx]
                service = round(d.cash_payment * 100)
                principal = round(d.opening * 100) - round(d.closing * 100)
                interest = service - principal
                if min(interest, principal) < 0:
                    raise ValueError("negative amortisation outside bounded scope")
                b.post(
                    "debt-interest", "expense:interest", "cash", interest, "financing"
                )
                b.post("debt-principal", "debt", "cash", principal, "financing")
                if idx + 1 < len(debtrows[e]):
                    n = debtrows[e][idx + 1]
                    next_principal = round(n.opening * 100) - round(n.closing * 100)
                if -b.get("debt") != round(d.closing * 100):
                    raise ValueError("EIR carrying mismatch")
            revenue = -b.total("revenue:")
            expenses = b.total("expense:")
            # Declared ordinary synthetic taxable income: no loss relief, no
            # deduction of accounting impairment, separate tax depreciation.
            taxable = max(
                0,
                revenue
                - expenses
                + b.get("expense:depreciation")
                + b.get("expense:impairment")
                - tax_dep,
            )
            current_tax = round(taxable * p.tax_rate)
            b.post(
                "current-tax", "expense:current-tax", "cash", current_tax, "operating"
            )
            b.move("dta", "dta", "expense:deferred-tax", dta - b.get("dta"))
            b.move("dtl", "expense:deferred-tax", "dtl", dtl + b.get("dtl"))
            profit = -b.total("revenue:") - b.total("expense:")
            pl = {
                "energy_revenue_cents": -b.get("revenue:energy"),
                "shared_revenue_cents": -b.get("revenue:shared"),
                "operating_expense_cents": b.get("expense:opex")
                + b.get("expense:shared")
                + b.get("expense:shared-service"),
                "depreciation_cents": b.get("expense:depreciation"),
                "impairment_cents": b.get("expense:impairment"),
                "interest_cents": interest,
                "current_tax_cents": current_tax,
                "deferred_tax_cents": b.get("expense:deferred-tax"),
                "profit_cents": profit,
            }
            cf = dict.fromkeys(("operating", "investing", "financing"), 0)
            for j in b.journals:
                if j["cash_category"]:
                    cf[j["cash_category"]] += (
                        j["cents"] if j["debit"] == "cash" else -j["cents"]
                    )
            if b.get("cash") - prior["cash_cents"] != sum(cf.values()):
                raise ValueError("standalone cashflow mismatch")
            for account in list(b.bal):
                if account.startswith(("revenue:", "expense:")):
                    b.bal["retained"] = b.get("retained") + b.bal.pop(account)
            pos = b.position(next_principal)
            if pos["equity_cents"] - prior["equity_cents"] != profit:
                raise ValueError("standalone equity rollforward mismatch")
            ratio = F(cf["operating"], service) if service else None
            external_cash += cf["operating"]
            cash_vectors[e].append(cf["operating"])
            individual[e] = {
                "opening_position": prior,
                "balance_sheet": pos,
                "income_statement": pl,
                "cashflow": {
                    "opening_cents": prior["cash_cents"],
                    **{k + "_cents": v for k, v in cf.items()},
                    "closing_cents": pos["cash_cents"],
                    "difference_cents": 0,
                },
                "equity": {
                    "opening_cents": prior["equity_cents"],
                    "profit_cents": profit,
                    "closing_cents": pos["equity_cents"],
                },
                "components": component,
                "tax": {
                    "taxable_cents": taxable,
                    "current_cents": current_tax,
                    "dta_cents": dta,
                    "dtl_cents": dtl,
                    "unrecognized_dta_cents": unrecognized,
                },
                "debt": {
                    "service_cents": service,
                    "interest_cents": interest,
                    "principal_cents": principal,
                    "closing_cents": -b.get("debt"),
                    "eir": str(p.debt_eir),
                    "cash_service_coverage": str(ratio) if ratio is not None else None,
                    "floor_met": (
                        ratio >= p.coverage_floor if ratio is not None else None
                    ),
                },
                "journals": list(b.journals),
            }
        # Independent cash oracle: exclude only the actual matched receivable
        # receipts and payable settlements from source journal cash.
        external_oracle = received = paid = 0
        for subject in individual.values():
            for j in subject["journals"]:
                if j["cash_category"] != "operating":
                    continue
                if j["debit"] == "cash" and j["credit"].startswith("receivable:"):
                    received += j["cents"]
                elif j["credit"] == "cash" and j["debit"].startswith("payable:"):
                    paid += j["cents"]
                else:
                    external_oracle += (
                        j["cents"] if j["debit"] == "cash" else -j["cents"]
                    )
        if (
            external_oracle != external_cash
            or paid != received
            or received != internal_paid
        ):
            raise ValueError("external cash and reciprocal settlement oracle mismatch")
        economic.append(external_cash)
        results.append(
            {
                "year": y,
                "fx_lkr_usd": str(fx),
                "physical_energy": year_energy,
                "settlements": settlements,
                "entities": individual,
                "management": {
                    "external_operating_cash_cents": external_cash,
                    "reciprocal_cash_removed_once_cents": internal_paid,
                    "internal_cash_inflow_cents": received,
                    "internal_cash_outflow_cents": paid,
                    "external_energy_revenue_cents": sum(
                        x["income_statement"]["energy_revenue_cents"]
                        for x in individual.values()
                    ),
                    "reciprocal_accrual_removed_once_cents": sum(
                        x["invoice_cents"] for x in settlements
                    ),
                    "sum_of_individual_profits_cents": sum(
                        x["income_statement"]["profit_cents"]
                        for x in individual.values()
                    ),
                    "statutory_consolidation": False,
                },
            }
        )
    if any(sum(cash_vectors[e][i] for e in ids) != v for i, v in enumerate(economic)):
        raise ValueError("combined cashflow parity failure")
    return {
        "schema": "dutchbay.independent_entity_accounting.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "statutory_consolidation": False,
        "source_sha256": config_sha256(asdict(plan)),
        "opening": opening,
        "shared_asset_cost_cents": shared_costs,
        "recognition_modes": {
            s.asset_id: {
                "kind": s.kind,
                "mode": s.mode,
                "rights_source": s.rights_source,
            }
            for s in plan.shared
        },
        "allocated_cost_cents": allocs,
        "years": results,
        "management": {
            "cashflow_cents": economic,
            "cash_npv_lkr": npv(
                float(plan.common_discount), [v / 100 for v in economic]
            ),
            "entity_cash_npv_lkr": {
                e: npv(float(plan.common_discount), [v / 100 for v in vs])
                for e, vs in cash_vectors.items()
            },
            "policy": "After own current tax, before financing, includes full opening asset investment, no terminal value. Not unlevered project NPV, equity IRR, statutory consolidation or lender covenant. Reciprocal operating cash cancels in combined sum.",
        },
        "limitations": "Annual source-tagged conservation only, not PCS chronology or dispatch validation. Fixed LKR debt, explicit USD cost exposures, declared synthetic direct rights or owner-service terms only; other contract classifications refused. No actual tax eligibility, initial recognition exception, loss carryforward, ECL, capital changes, distributions, construction IDC or legal rights inferred.",
    }


def paired_execution(
    plan: PairPlan, draws: tuple[tuple[str, Fraction], ...]
) -> dict[str, Any]:
    """Consume exact shared draw IDs, reexecute both standalone exposures."""
    from dataclasses import replace

    if (
        not draws
        or len({k for k, _ in draws}) != len(draws)
        or any(not _label(k) for k, _ in draws)
    ):
        raise ValueError("unique common draw identities required")
    records = []
    for key, drift in draws:
        r = execute_independent_pair(replace(plan, annual_fx_drift=drift))
        records.append(
            {
                "draw_id": key,
                "drift": str(drift),
                "result_sha256": config_sha256(r),
                "entity_cash_npv_lkr": r["management"]["entity_cash_npv_lkr"],
                "combined_cash_npv_lkr": r["management"]["cash_npv_lkr"],
                "entity_coverage": {
                    e: {
                        "minimum": (
                            str(min(values))
                            if (
                                values := [
                                    F(y["entities"][e]["debt"]["cash_service_coverage"])
                                    for y in r["years"]
                                    if y["entities"][e]["debt"]["cash_service_coverage"]
                                    is not None
                                ]
                            )
                            else None
                        ),
                        "breach_years": [
                            y["year"]
                            for y in r["years"]
                            if y["entities"][e]["debt"]["floor_met"] is False
                        ],
                        "current_tax_cents": sum(
                            y["entities"][e]["tax"]["current_cents"] for y in r["years"]
                        ),
                    }
                    for e in r["opening"]
                },
                "entity_final_equity_cents": {
                    e: v["balance_sheet"]["equity_cents"]
                    for e, v in r["years"][-1]["entities"].items()
                },
            }
        )
    return {
        "schema": "dutchbay.independent_entity_paired.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "draws": records,
        "base_plan_sha256": config_sha256(asdict(plan)),
        "draw_input_sha256": config_sha256({"draws": draws}),
        "entity_year_statements": len(draws) * plan.years * 2,
        "population_sha256": config_sha256({"records": records}),
        "limitations": "Explicit common FX draw replay, not canonical MC engine admission or calibrated non-FX risk.",
    }
