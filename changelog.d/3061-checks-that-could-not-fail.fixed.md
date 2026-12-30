- **Two checks can now fail** (#3061) — the covenant replay check refuses a distribution larger
  than the cash left after debt service, the reserve and earlier distributions; it used to
  accept any amount outside a lock-up. The bankability pack refuses a debt period outside the
  debt service schedule; it used to skip it and report an error of 0.0. The replay ledger states
  no opening reserve, so cash released before its first period does not count.
