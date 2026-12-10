- A DSRA can be held as a standby letter of credit (#1399 Part B, slice 1b). Default-off:
  no committed scenario uses it, so no figure moves.
  - `Financing_Terms.dsra.funding_form: letter_of_credit` needs `dsra.lc_fee_pct`, the
    annual fee on the LC amount as a decimal in [0, 0.2]. It has no default. Setting
    `lc_fee_pct` under any other form is refused as dead config.
  - The equity waterfall builds no cash reserve. The LC amount is `min_reserve_months` of
    each year's debt service. A debt-service shortfall draws the LC after any cash
    reserve. The fee and then the reimbursement of earlier draws are paid ahead of the
    balloon and equity. A fee the year's cash cannot pay is a sponsor cash call. A draw
    still unreimbursed at the horizon is repaid from the released cash, and any remainder
    is a final cash call.
  - Rows carry `dsra_lc_amount_usd`, `dsra_lc_fee_usd`, `dsra_lc_draw_usd`,
    `dsra_lc_reimbursed_usd` and `dsra_lc_drawn_balance_usd`, and `equity_summary` carries
    their totals. Funding publishes `dsra_lc_fee_rate` and
    `dsra_at_close_basis: none_letter_of_credit`.
  - The three statements carry the fee as an operating cost and the draws and
    reimbursements as financing flows, so they still reconcile with the waterfall.
    Held-financing Monte Carlo returns refuse a letter-of-credit DSRA until they carry
    these flows.
