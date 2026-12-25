- **WACC equity share is derived, not filled in (#2697, ARCH-01).** When a WACC result does
  not state `target_equity_to_value`, it is now `1 - target_debt_to_value`. Before, the code
  used 1.0, so a project with debt could be shown as 100% equity. Debt and equity shares that
  do not sum to one are refused. Results of the committed scenarios are unchanged.
