- **Two checks can now fail** (#3061) — the covenant replay check refuses a distribution larger
  than the cash left after debt service, the reserve and earlier distributions; it used to
  accept any amount outside a lock-up. A reserve filled before the ledger begins is stated in
  `opening_reserve_balance_usd`. The bankability pack checks each debt period with service
  exactly once; it used to accept periods outside the debt service schedule, used twice or
  left out, and to report an error of 0.0.
