"""Bounded SLFRS 10 consolidation from explicit functional-currency books.

Forecast/synthetic only. Direct subsidiaries formed at cost, unchanged control
and equity interests, common LKR functional currency and policy, no goodwill,
acquisition accounting, intercompany asset profit, or dividend elimination.
No finance-model cashflow is silently recognized as an accounting balance.
All amounts are signed integer LKR cents; debits positive, credits negative.
"""

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from fractions import Fraction
from typing import Any, Mapping

from analytics.run_manifest import config_sha256

# Fixed, explicit presentation mapping. These are accounts, not cashflow KPIs.
ASSET_CURRENT = (
    "cash",
    "restricted_cash_current",
    "trade_receivables",
    "vat_receivable",
    "other_current_assets",
    "interco_receivable_current",
)
ASSET_NONCURRENT = (
    "ppe_cost",
    "accumulated_depreciation",
    "cip",
    "rou_cost",
    "rou_accumulated_depreciation",
    "intangible_cost",
    "intangible_amortization",
    "concession_receivable_noncurrent",
    "deferred_tax_asset",
    "restricted_cash_noncurrent",
    "other_noncurrent_assets",
    "investment_subsidiary",
    "interco_receivable_noncurrent",
)
LIAB_CURRENT = (
    "trade_payables",
    "current_tax_payable",
    "debt_current",
    "lease_current",
    "provision_current",
    "other_current_liabilities",
    "vat_bridge_current",
    "interco_payable_current",
)
LIAB_NONCURRENT = (
    "debt_noncurrent",
    "lease_noncurrent",
    "deferred_tax_liability",
    "provision_noncurrent",
    "other_noncurrent_liabilities",
    "interco_payable_noncurrent",
)
EQUITY = ("share_capital", "retained_earnings", "oci_reserve")
OPERATING = (
    "revenue",
    "interco_service_revenue",
    "other_operating_income",
    "operating_expense",
    "interco_service_expense",
    "depreciation",
    "rou_depreciation",
    "amortization",
    "impairment",
    "credit_loss_operating",
    "fx_operating",
)
INVESTING = ("investment_income", "investment_expense", "interco_interest_income")
FINANCING = (
    "financing_liability_income",
    "finance_expense",
    "interco_interest_expense",
    "fx_financing",
)
TAX = ("current_tax", "deferred_tax")
OCI = ("oci_reclassifiable", "oci_nonreclassifiable")
BS = ASSET_CURRENT + ASSET_NONCURRENT + LIAB_CURRENT + LIAB_NONCURRENT + EQUITY
PL = OPERATING + INVESTING + FINANCING + TAX
COUNTERPARTY = {
    "investment_subsidiary",
    "interco_receivable_current",
    "interco_receivable_noncurrent",
    "interco_payable_current",
    "interco_payable_noncurrent",
    "interco_service_revenue",
    "interco_service_expense",
    "interco_interest_income",
    "interco_interest_expense",
}
PAIRS = (
    ("interco_receivable_current", "interco_payable_current"),
    ("interco_receivable_noncurrent", "interco_payable_noncurrent"),
    ("interco_service_expense", "interco_service_revenue"),
    ("interco_interest_expense", "interco_interest_income"),
)
CONTRA = {
    "accumulated_depreciation",
    "rou_accumulated_depreciation",
    "intangible_amortization",
}


@dataclass(frozen=True)
class Posting:
    account: str
    cents: int
    counterparty: str = ""


@dataclass(frozen=True)
class Journal:
    journal_id: str
    day: date
    source: str
    postings: tuple[Posting, ...]


@dataclass(frozen=True)
class EntityBook:
    entity_id: str
    functional_currency: str
    policy_ref: str
    opening: tuple[Posting, ...]
    journals: tuple[Journal, ...]
    opening_source: str


@dataclass(frozen=True)
class Subsidiary:
    entity_id: str
    ownership: Fraction
    control_ref: str
    formation_cost_ref: str


@dataclass(frozen=True)
class ConsolidationScope:
    parent: str
    subsidiaries: tuple[Subsidiary, ...]
    year: int
    policy_ref: str
    source_run_sha256: str
    synthetic_only: bool = True


Key = tuple[str, str]
Balance = dict[Key, int]


def _label(s: Any) -> bool:
    return type(s) is str and bool(s.strip()) and s == s.strip()


def _posting(p: Posting, entity: str, ids: set[str], *, opening: bool = False) -> None:
    if (
        type(p) is not Posting
        or p.account not in (BS if opening else BS + PL + OCI)
        or type(p.cents) is not int
        or type(p.counterparty) is not str
    ):
        raise ValueError("invalid classified exact-cent posting")
    if (
        p.account in COUNTERPARTY
        and (p.counterparty not in ids or p.counterparty == entity)
    ) or (p.account not in COUNTERPARTY and p.counterparty):
        raise ValueError("invalid intercompany posting identity")


def _total(b: Mapping[Key, int], accounts: tuple[str, ...]) -> int:
    return sum(v for (a, _), v in b.items() if a in accounts)


def _close(b: Balance) -> Balance:
    c = {k: v for k, v in b.items() if k[0] in BS}
    c[("retained_earnings", "")] = c.get(("retained_earnings", ""), 0) + _total(b, PL)
    c[("oci_reserve", "")] = c.get(("oci_reserve", ""), 0) + _total(b, OCI)
    return c


def _validate_balance(b: Balance) -> None:
    if sum(b.values()):
        raise ValueError("trial balance does not balance")
    for (a, _), v in b.items():
        if a in ASSET_CURRENT + ASSET_NONCURRENT and a not in CONTRA and v < 0:
            raise ValueError(f"negative asset balance: {a}")
        if (
            a in LIAB_CURRENT + LIAB_NONCURRENT or a in CONTRA or a == "share_capital"
        ) and v > 0:
            raise ValueError(f"invalid credit balance: {a}")
    for asset, contra in (
        ("ppe_cost", "accumulated_depreciation"),
        ("rou_cost", "rou_accumulated_depreciation"),
        ("intangible_cost", "intangible_amortization"),
    ):
        if _total(b, (asset, contra)) < 0:
            raise ValueError("negative net carrying amount")


def _aggregate(books: Mapping[str, Balance]) -> Balance:
    out: Balance = defaultdict(int)
    for b in books.values():
        for k, v in b.items():
            out[k] += v
    return dict(out)


def _eliminate(
    books: Mapping[str, Balance], scope: ConsolidationScope
) -> tuple[Balance, list[dict[str, Any]], int, int, int, int]:
    out = _aggregate(books)
    rows = []
    nci_equity = nci_profit = nci_oci = nci_oci_reserve = 0
    parent = books[scope.parent]

    def move(a: str, cp: str, amount: int) -> None:
        out[(a, cp)] = out.get((a, cp), 0) + amount

    for s in scope.subsidiaries:
        b = books[s.entity_id]
        capital = -b.get(("share_capital", ""), 0)
        investment = parent.get(("investment_subsidiary", s.entity_id), 0)
        owned = Fraction(capital) * s.ownership
        if (
            owned.denominator != 1
            or investment != owned
            or capital <= 0
            or any(v for (a, _), v in b.items() if a == "investment_subsidiary")
        ):
            raise ValueError("formation-at-cost direct investment mismatch")
        move("share_capital", "", capital)
        move("investment_subsidiary", s.entity_id, -investment)
        nonowned = 1 - s.ownership
        profit = -_total(b, PL)
        oci = -_total(b, OCI)
        opening_re = -b.get(("retained_earnings", ""), 0)
        opening_reserve = -b.get(("oci_reserve", ""), 0)
        # Allocate cumulative amounts consistently across periods, with parent
        # taking the complementary rounding residual. No equity balancing plug.
        closing_nci_re = round(Fraction(opening_re + profit) * nonowned)
        closing_nci_reserve = round(Fraction(opening_reserve + oci) * nonowned)
        nci_capital = capital - investment
        nci_equity += nci_capital + closing_nci_re + closing_nci_reserve
        nci_profit += closing_nci_re - round(Fraction(opening_re) * nonowned)
        nci_oci += closing_nci_reserve - round(Fraction(opening_reserve) * nonowned)
        nci_oci_reserve += closing_nci_reserve
        # Carry the eliminated external subsidiary capital as an explicit NCI credit.
        move("share_capital", "", -nci_capital)
        rows.append(
            {
                "kind": "formation_investment_elimination",
                "entity": s.entity_id,
                "investment_cents": investment,
                "share_capital_cents": capital,
                "nci_capital_cents": nci_capital,
            }
        )
    # Exactly reconcile each direction and maturity/classification; a group-wide
    # zero is insufficient. Intercompany asset sales and dividends unsupported.
    for a, z in PAIRS:
        for e, b in sorted(books.items()):
            for cp in sorted(set(books) - {e}):
                debit = b.get((a, cp), 0)
                credit = books[cp].get((z, e), 0)
                if debit < 0 or credit > 0 or debit != -credit:
                    raise ValueError(f"intercompany pair mismatch: {e}/{cp}/{a}")
                if debit:
                    move(a, cp, -debit)
                    move(z, e, debit)
                    rows.append(
                        {
                            "kind": "reciprocal_elimination",
                            "entity": e,
                            "counterparty": cp,
                            "debit_account": a,
                            "credit_account": z,
                            "cents": debit,
                        }
                    )
    if sum(out.values()) or any(v for (a, _), v in out.items() if a in COUNTERPARTY):
        raise ValueError("uneliminated intercompany or unbalanced group trial balance")
    return out, rows, nci_equity, nci_profit, nci_oci, nci_oci_reserve


def _statements(
    b: Balance,
    *,
    nci: int = 0,
    nci_profit: int = 0,
    nci_oci: int = 0,
    group: bool = False,
    parent_capital: int | None = None,
    nci_oci_reserve: int = 0,
) -> dict[str, Any]:
    _validate_balance(b)
    closed = _close(b)
    assets_c = _total(closed, ASSET_CURRENT)
    assets_n = _total(closed, ASSET_NONCURRENT)
    liab_c = -_total(closed, LIAB_CURRENT)
    liab_n = -_total(closed, LIAB_NONCURRENT)
    equity = -_total(closed, EQUITY)
    operating = -_total(b, OPERATING)
    investing = -_total(b, INVESTING)
    financing = -_total(b, FINANCING)
    tax = -_total(b, TAX)
    profit = operating + investing + financing + tax
    oci = -_total(b, OCI)
    capital = -closed.get(("share_capital", ""), 0)
    retained = -closed.get(("retained_earnings", ""), 0)
    reserve = -closed.get(("oci_reserve", ""), 0)
    if group:
        # Subsidiary capital after investment elimination contains the NCI share.
        # Split NCI's post-formation retained earnings and OCI from parent equity.
        if parent_capital is None:
            raise ValueError("parent share capital required")
        capital = parent_capital
    bs = {
        "current_assets": {a: _total(closed, (a,)) for a in ASSET_CURRENT},
        "noncurrent_assets": {a: _total(closed, (a,)) for a in ASSET_NONCURRENT},
        "total_assets_cents": assets_c + assets_n,
        "total_current_assets_cents": assets_c,
        "total_noncurrent_assets_cents": assets_n,
        "current_liabilities": {a: -_total(closed, (a,)) for a in LIAB_CURRENT},
        "noncurrent_liabilities": {a: -_total(closed, (a,)) for a in LIAB_NONCURRENT},
        "total_current_liabilities_cents": liab_c,
        "total_noncurrent_liabilities_cents": liab_n,
        "total_liabilities_cents": liab_c + liab_n,
        "share_capital_cents": capital,
        "retained_earnings_and_other_reserves_attributable_to_parent_cents": equity
        - nci
        - capital,
        "nci_cents": nci,
        "total_equity_cents": equity,
        "total_equity_and_liabilities_cents": equity + liab_c + liab_n,
        "balance_check_cents": assets_c + assets_n - equity - liab_c - liab_n,
    }
    if group:
        bs.update(
            retained_earnings_cents=equity
            - nci
            - capital
            - (reserve - nci_oci_reserve),
            oci_reserve_cents=reserve - nci_oci_reserve,
        )
    else:
        bs.update(retained_earnings_cents=retained, oci_reserve_cents=reserve)
    pl = {
        "operating": {a: -_total(b, (a,)) for a in OPERATING},
        "operating_profit_cents": operating,
        "investing": {a: -_total(b, (a,)) for a in INVESTING},
        "profit_before_financing_and_income_tax_cents": operating + investing,
        "financing": {a: -_total(b, (a,)) for a in FINANCING},
        "profit_before_tax_cents": operating + investing + financing,
        "tax": {a: -_total(b, (a,)) for a in TAX},
        "profit_cents": profit,
        "profit_attributable_to_parent_cents": profit - nci_profit,
        "profit_attributable_to_nci_cents": nci_profit,
        "oci": {a: -_total(b, (a,)) for a in OCI},
        "total_oci_cents": oci,
        "total_comprehensive_income_cents": profit + oci,
        "comprehensive_income_parent_cents": profit + oci - nci_profit - nci_oci,
        "comprehensive_income_nci_cents": nci_profit + nci_oci,
    }
    if bs["balance_check_cents"]:
        raise ValueError("financial position does not balance")
    return {"balance_sheet": bs, "income_statement": pl}


def consolidate(
    scope: ConsolidationScope, books: tuple[EntityBook, ...]
) -> dict[str, Any]:
    """Produce comparative-ready period statements and traceable elimination journal."""
    if (
        type(scope) is not ConsolidationScope
        or scope.synthetic_only is not True
        or type(scope.year) is not int
        or not 2027 <= scope.year <= 9998
        or not _label(scope.parent)
        or not _label(scope.policy_ref)
        or type(scope.source_run_sha256) is not str
        or len(scope.source_run_sha256) != 64
        or any(x not in "0123456789abcdef" for x in scope.source_run_sha256)
        or type(scope.subsidiaries) is not tuple
        or not scope.subsidiaries
        or type(books) is not tuple
    ):
        raise ValueError("explicit bounded synthetic accounting scope required")
    ids = {scope.parent}
    for s in scope.subsidiaries:
        if (
            type(s) is not Subsidiary
            or not _label(s.entity_id)
            or s.entity_id in ids
            or type(s.ownership) is not Fraction
            or not 0 < s.ownership <= 1
            or not _label(s.control_ref)
            or not _label(s.formation_cost_ref)
        ):
            raise ValueError("explicit control and formation facts required")
        ids.add(s.entity_id)
    if (
        len(books) != len(ids)
        or any(type(b) is not EntityBook for b in books)
        or {b.entity_id for b in books} != ids
    ):
        raise ValueError("complete controlled entity population required")
    openings = {}
    unclosed = {}
    entity = {}
    journal_ids = set()
    for book in books:
        if (
            book.functional_currency != "LKR"
            or book.policy_ref != scope.policy_ref
            or not _label(book.opening_source)
            or type(book.opening) is not tuple
            or type(book.journals) is not tuple
        ):
            raise ValueError("common LKR currency, policy and opening source required")
        start: Balance = {}
        for p in book.opening:
            _posting(p, book.entity_id, ids, opening=True)
            key = (p.account, p.counterparty)
            if key in start:
                raise ValueError("duplicate opening account")
            start[key] = p.cents
        _validate_balance(start)
        b = dict(start)
        for j in book.journals:
            if (
                type(j) is not Journal
                or not _label(j.journal_id)
                or j.journal_id in journal_ids
                or not _label(j.source)
                or type(j.day) is not date
                or j.day.year != scope.year
                or type(j.postings) is not tuple
                or len(j.postings) < 2
            ):
                raise ValueError("invalid or duplicate source journal")
            journal_ids.add(j.journal_id)
            for p in j.postings:
                _posting(p, book.entity_id, ids)
                if p.account in (
                    "share_capital",
                    "investment_subsidiary",
                    "retained_earnings",
                    "oci_reserve",
                ):
                    raise ValueError(
                        "capital changes, dividends and direct equity entries outside bounded period scope"
                    )
                key = (p.account, p.counterparty)
                b[key] = b.get(key, 0) + p.cents
            if sum(p.cents for p in j.postings):
                raise ValueError("unbalanced journal")
        _validate_balance(b)
        openings[book.entity_id] = start
        unclosed[book.entity_id] = b
        entity[book.entity_id] = _statements(b)
    op, opening_elim, opening_nci, _, _, opening_nci_oci = _eliminate(openings, scope)
    group, elim, nci, np, no, closing_nci_oci = _eliminate(unclosed, scope)
    cap = -openings[scope.parent].get(("share_capital", ""), 0)
    before = _statements(
        op,
        nci=opening_nci,
        group=True,
        parent_capital=cap,
        nci_oci_reserve=opening_nci_oci,
    )
    after = _statements(
        group,
        nci=nci,
        nci_profit=np,
        nci_oci=no,
        group=True,
        parent_capital=cap,
        nci_oci_reserve=closing_nci_oci,
    )
    if (
        after["balance_sheet"]["total_equity_cents"]
        - before["balance_sheet"]["total_equity_cents"]
        != after["income_statement"]["total_comprehensive_income_cents"]
        or nci - opening_nci != np + no
    ):
        raise ValueError("group equity rollforward does not reconcile")
    return {
        "schema": "dutchbay.group_financial_statements.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "scope": asdict(scope),
        "book_sha256": config_sha256({"books": [asdict(x) for x in books]}),
        "opening_group": before,
        "group": after,
        "entities": entity,
        "opening_eliminations": opening_elim,
        "eliminations": elim,
        "closing_books": {
            k: [asdict(Posting(a, v, cp)) for (a, cp), v in sorted(_close(b).items())]
            for k, b in unclosed.items()
        },
        "equity_rollforward_cents": {
            "opening": before["balance_sheet"]["total_equity_cents"],
            "comprehensive_income": after["income_statement"][
                "total_comprehensive_income_cents"
            ],
            "closing": after["balance_sheet"]["total_equity_cents"],
        },
        "presentation": "SLFRS 18 categories for periods from 2027; operating/investing/financing/income tax, no discontinued operations. LKR cents.",
        "limitations": "Direct formed-at-cost subsidiaries; no acquisitions, goodwill, changes of control, foreign functional currency translation, dividends, intercompany asset sales or unrecognized accounting estimates. Source books must independently apply recognition and measurement standards. Synthetic statements, not a complete statutory financial statement set or compliance assertion.",
    }


def _parse_ownership(value: Any) -> Fraction:
    """Parse serialized Fraction ownership while rejecting bool, int, or float."""
    if isinstance(value, Fraction):
        return value
    if type(value) is not str or not value.strip():
        raise ValueError("ownership must be a fraction string")
    return Fraction(value)


def replay_statement_ledger(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Replay the closed JSON ledger representation; no arithmetic from PDFs."""
    if set(payload) != {"scope", "books"}:
        raise ValueError("closed ledger payload required")
    raw = dict(payload["scope"])
    raw["subsidiaries"] = tuple(
        Subsidiary(**(dict(x) | {"ownership": _parse_ownership(x["ownership"])}))
        for x in raw["subsidiaries"]
    )
    scope = ConsolidationScope(**raw)
    books = []
    for book in payload["books"]:
        b = dict(book)
        b["opening"] = tuple(Posting(**x) for x in b["opening"])
        b["journals"] = tuple(
            Journal(
                **(
                    dict(j)
                    | {
                        "day": (
                            date.fromisoformat(j["day"])
                            if isinstance(j["day"], str)
                            else j["day"]
                        ),
                        "postings": tuple(Posting(**x) for x in j["postings"]),
                    }
                )
            )
            for j in b["journals"]
        )
        books.append(EntityBook(**b))
    return consolidate(scope, tuple(books))
