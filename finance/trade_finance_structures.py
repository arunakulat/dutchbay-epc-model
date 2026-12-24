"""Synthetic multi-leg procurement and funded trade-credit cash ledgers."""

from __future__ import annotations

from dataclasses import dataclass
from math import fsum, isclose, isfinite

from finance.trade_finance import EvidenceKind, Instrument, Screen


def _number(value: float, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name}: expected finite nonnegative number")


@dataclass(frozen=True)
class Transfer:
    """A single USD payment between distinct actors, never two buyer payments."""

    day: int
    payer: str
    payee: str
    kind: str
    usd: float

    def __post_init__(self) -> None:
        if type(self.day) is not int or self.day < 0:
            raise ValueError("invalid transfer day")
        if (
            not all(
                isinstance(x, str) and x.strip()
                for x in (self.payer, self.payee, self.kind)
            )
            or self.payer == self.payee
        ):
            raise ValueError("invalid transfer parties")
        _number(self.usd, "transfer amount")


@dataclass(frozen=True)
class Structure:
    """A synthetic transaction; no authentic bank or legal commitment."""

    name: str
    principal_usd: float
    transfers: tuple[Transfer, ...]
    contingent_faces_usd: tuple[float, ...]
    quote_id: str

    def __post_init__(self) -> None:
        _number(self.principal_usd, "principal")
        if self.principal_usd <= 0 or not self.quote_id.startswith(
            ("TF-SYN-", "TF-QTE-")
        ):
            raise ValueError("positive principal and synthetic quote ID required")
        if not self.transfers or not all(
            isinstance(t, Transfer) for t in self.transfers
        ):
            raise ValueError("missing transfers")
        for face in self.contingent_faces_usd:
            _number(face, "contingent face")
        if (
            type(self.transfers) is not tuple
            or type(self.contingent_faces_usd) is not tuple
        ):
            raise ValueError("immutable tuple ledgers required")
        supplier_payments = [t for t in self.transfers if t.payee == "supplier"]
        if len(supplier_payments) != 1:
            raise ValueError("supplier must receive exactly one payment")
        received = fsum(t.usd for t in supplier_payments)
        if abs(received - self.principal_usd) > 1e-6:
            raise ValueError("supplier must receive principal exactly once")
        expected_faces = 2 if self.name == "back_to_back_lc" else 1
        if (
            self.name not in ("confirmed_lc", "back_to_back_lc", "funded_credit")
            or len(self.contingent_faces_usd) != expected_faces
        ):
            raise ValueError("unknown structure or missing contingent leg")
        allowed = {
            "fees": ("buyer", "bank"),
            "margin_post": ("buyer", "escrow"),
            "margin_release": ("escrow", "buyer"),
            "supplier_principal": ("buyer", "supplier"),
            "upstream_fee": ("buyer", "upstream_bank"),
            "downstream_fee_reimbursement": ("buyer", "intermediary"),
            "downstream_fee": ("intermediary", "downstream_bank"),
            "additional_margin_post": ("buyer", "intermediary_escrow"),
            "additional_margin_release": ("intermediary_escrow", "buyer"),
            "upstream_principal": ("buyer", "intermediary"),
            "downstream_principal": ("intermediary", "supplier"),
            "credit_draw": ("credit_bank", "buyer"),
            "credit_principal": ("buyer", "credit_bank"),
            "credit_interest": ("buyer", "credit_bank"),
            "funding_fee": ("buyer", "credit_bank"),
        }
        kinds = {t.kind: t for t in self.transfers}
        if len(kinds) != len(self.transfers):
            raise ValueError("duplicate transfer kind")
        if any(allowed.get(t.kind) != (t.payer, t.payee) for t in self.transfers):
            raise ValueError("unknown transfer or inconsistent parties")
        single = {"fees", "supplier_principal"}
        margin = {"margin_post", "margin_release"}
        legs = {
            "upstream_fee",
            "downstream_fee_reimbursement",
            "downstream_fee",
            "additional_margin_post",
            "additional_margin_release",
            "upstream_principal",
            "downstream_principal",
        }
        credit = {"credit_draw", "credit_principal", "credit_interest", "funding_fee"}
        permitted = (legs if self.name == "back_to_back_lc" else single) | margin
        if self.name == "funded_credit":
            permitted |= credit
        if set(kinds) - permitted:
            raise ValueError("transfer incompatible with structure")
        if any(face > self.principal_usd for face in self.contingent_faces_usd):
            raise ValueError("contingent face exceeds procurement principal")
        if self.name == "back_to_back_lc":
            if set(legs) - set(kinds) - {"additional_margin_release"}:
                raise ValueError("incomplete LC legs")
            if self.contingent_faces_usd != (self.principal_usd, self.principal_usd):
                raise ValueError("back-to-back requires full face on both legs")
            if (
                kinds["upstream_principal"].usd != self.principal_usd
                or kinds["upstream_principal"].day != supplier_payments[0].day
                or kinds["downstream_fee"].usd
                != kinds["downstream_fee_reimbursement"].usd
            ):
                raise ValueError("LC legs do not match")
        # Each escrow and pass-through intermediary must close flat, without
        # relying on cash received on a later day. Same-day transfers net.
        for party in ("escrow", "intermediary_escrow", "intermediary"):
            balance = 0.0
            for day in sorted({t.day for t in self.transfers}):
                balance += fsum(
                    t.usd * (int(t.payee == party) - int(t.payer == party))
                    for t in self.transfers
                    if t.day == day
                )
                if balance < -1e-6:
                    raise ValueError(f"{party}: cash deficit")
            if abs(balance) > 1e-6:
                raise ValueError(f"{party}: unsettled balance")
        draws = [t for t in self.transfers if t.kind == "credit_draw"]
        repayments = [t for t in self.transfers if t.kind == "credit_principal"]
        if self.name == "funded_credit":
            if (
                len(draws) != 1
                or len(repayments) != 1
                or not isclose(draws[0].usd, repayments[0].usd, rel_tol=0, abs_tol=1e-6)
                or not 0 < draws[0].usd <= self.principal_usd
                or draws[0].day != supplier_payments[0].day
                or draws[0].day >= repayments[0].day
                or (draws[0].payer, draws[0].payee) != ("credit_bank", "buyer")
                or (repayments[0].payer, repayments[0].payee)
                != ("buyer", "credit_bank")
            ):
                raise ValueError("funded principal not conserved")
        elif draws or repayments:
            raise ValueError("security-only structure cannot create funded debt")

    def buyer_net(self) -> float:
        """Signed total buyer cash, including collateral and funding."""
        return fsum(
            t.usd * (int(t.payee == "buyer") - int(t.payer == "buyer"))
            for t in self.transfers
        )

    def buyer_events(self) -> tuple[tuple[int, str, float], ...]:
        """Signed buyer events only."""
        return tuple(
            (t.day, t.kind, t.usd * (1 if t.payee == "buyer" else -1))
            for t in self.transfers
            if "buyer" in (t.payer, t.payee)
        )


def from_security(screen: Screen) -> Structure:
    """Convert only a scenario-eligible confirmed LC (bounded slice).

    Its terms are synthetic, or come from supplied quotations that nobody has
    authenticated (#2060). Neither is a bank commitment.
    """
    if (
        screen.instrument is not Instrument.CONFIRMED_LC
        or not screen.scenario_eligible
        or screen.eligibility_verified
        or screen.evidence_kind
        not in (
            EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC,
            EvidenceKind.SUPPLIED_NOT_AUTHENTICATED,
        )
    ):
        raise ValueError(
            "bounded slice requires owner-authorized synthetic confirmed LC screen"
        )
    actors = {
        "fees": "bank",
        "margin_post": "escrow",
        "margin_release": "escrow",
        "supplier_principal": "supplier",
    }
    transfers = tuple(
        Transfer(
            e.day,
            "buyer" if e.cash_usd < 0 else actors[e.kind],
            actors[e.kind] if e.cash_usd < 0 else "buyer",
            e.kind,
            abs(e.cash_usd),
        )
        for e in screen.events
        if e.cash_usd
    )
    principal = fsum(t.usd for t in transfers if t.payee == "supplier")
    return Structure(
        "confirmed_lc",
        principal,
        transfers,
        (screen.face_security_usd,),
        screen.evidence_ref,
    )


def back_to_back(
    base: Structure,
    *,
    upstream_fee_usd: float,
    downstream_fee_usd: float,
    intermediary_margin_usd: float,
    release_day: int,
) -> Structure:
    """Two distinct LC legs; the intermediary passes principal through on settlement.

    Gross contingent face on each leg is disclosed, not summed into debt.
    Upstream/downstream fees replace the original aggregate fee; intermediary
    margin is additional cash collateral held by the intermediary.
    """
    if base.name != "confirmed_lc" or base.contingent_faces_usd != (
        base.principal_usd,
    ):
        raise ValueError(
            "back-to-back requires a single confirmed LC with full coverage"
        )
    for value in (upstream_fee_usd, downstream_fee_usd, intermediary_margin_usd):
        _number(value, "leg charge")
    if type(release_day) is not int or release_day < max(t.day for t in base.transfers):
        raise ValueError("invalid additional margin release")
    t = next(t for t in base.transfers if t.payee == "supplier")
    if intermediary_margin_usd > t.usd:
        raise ValueError("additional margin exceeds principal")
    retained = tuple(
        e for e in base.transfers if e.kind not in ("fees", "supplier_principal")
    )
    return Structure(
        "back_to_back_lc",
        base.principal_usd,
        retained
        + (
            Transfer(0, "buyer", "upstream_bank", "upstream_fee", upstream_fee_usd),
            Transfer(
                0,
                "buyer",
                "intermediary",
                "downstream_fee_reimbursement",
                downstream_fee_usd,
            ),
            Transfer(
                0,
                "intermediary",
                "downstream_bank",
                "downstream_fee",
                downstream_fee_usd,
            ),
            Transfer(
                0,
                "buyer",
                "intermediary_escrow",
                "additional_margin_post",
                intermediary_margin_usd,
            ),
            Transfer(t.day, "buyer", "intermediary", "upstream_principal", t.usd),
            Transfer(t.day, "intermediary", "supplier", "downstream_principal", t.usd),
            Transfer(
                release_day,
                "intermediary_escrow",
                "buyer",
                "additional_margin_release",
                intermediary_margin_usd,
            ),
        ),
        (base.principal_usd, base.principal_usd),
        base.quote_id,
    )


def funded_credit(
    base: Structure,
    *,
    draw_usd: float,
    annual_interest_pct: float,
    maturity_day: int,
    funding_fee_usd: float,
) -> Structure:
    """Bank funds buyer at supplier settlement; buyer repays once at maturity."""
    if base.name != "confirmed_lc":
        raise ValueError("funded credit requires a single confirmed LC")
    for value in (draw_usd, annual_interest_pct, funding_fee_usd):
        _number(value, "credit term")
    payment = next(t for t in base.transfers if t.payee == "supplier")
    if payment.payer != "buyer" or not 0 < draw_usd <= payment.usd:
        raise ValueError(
            "funding must be positive and cover direct supplier payment only"
        )
    if type(maturity_day) is not int or maturity_day <= payment.day:
        raise ValueError("funding maturity must follow draw")
    interest = draw_usd * annual_interest_pct / 100 * (maturity_day - payment.day) / 365
    return Structure(
        "funded_credit",
        base.principal_usd,
        base.transfers
        + (
            Transfer(payment.day, "credit_bank", "buyer", "credit_draw", draw_usd),
            Transfer(
                payment.day, "buyer", "credit_bank", "funding_fee", funding_fee_usd
            ),
            Transfer(
                maturity_day, "buyer", "credit_bank", "credit_principal", draw_usd
            ),
            Transfer(maturity_day, "buyer", "credit_bank", "credit_interest", interest),
        ),
        base.contingent_faces_usd,
        base.quote_id,
    )
