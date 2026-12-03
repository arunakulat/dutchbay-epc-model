# HH04a: fail-loud financial screening (#2074)

Research-only adapter to the actual strict canonical evaluation gateway. It
requires explicit fixed, common WACC driving the NPV, a matching declared rate,
and exact final computed WACC/discount parity. This deliberately narrow
fixed-rate policy is not an owner-approved project valuation or a CAPM/build-up
WACC implementation. No project-specific inputs are used.

Do not parse intermediate warnings as final results. The existing metrics
routine temporarily emits a zero equity IRR before the waterfall runs; the
full pipeline can replace it with a valid computed IRR. Inspect raw final
waterfall status, summary and KPI parity, refuse defaulted/failed/disabled
or undefined/unreliable IRR, and distinguish a genuine computed zero from a
placeholder. Replay project NPV via the existing canonical kernel with complete
USD CFADS and construction lag to detect a silent NPV fallback. No parallel
finance formulas. Check final manifest and configuration identity.

Only flat USD CAPEX and capacity-factor comparisons supported, on the supplied
synthetic example. The Pareto diagnostic maximizes project NPV and minimum
annual DSCR; it does not establish engineering feasibility, full search
coverage, joint risk, BESS dispatch, native WBS or real source admission. Caller
must abort if any candidate cannot be evaluated. No production module, YAML,
KPI or HOLD change. Independent R3 review and merge approval remain pending.

Explicit test invocation:
`python -m pytest -q -p no:cacheprovider docs/research/hub_height_2074_finance/test_finance_method.py`.
