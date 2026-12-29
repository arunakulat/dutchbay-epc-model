- **DFI workbook negative high-precision float emission & pipeline reliability (#3032)** —
  `WorkbookInputItem` now accepts exact negative finite `>15`-significant-digit IEEE-754
  float strings emitted by `scripts/dfi_native_adapter._excel_safe` exclusively under
  `number_format="@"` while preserving strict formula-injection rejection (`-SUM(A1)`,
  `-1+1`, `=A1`, `+1`, `@cmd`, and `<=15`-digit or non-`@` negative strings still fail
  closed); inner-loop Monte Carlo / Sobol evaluation `INFO` messages and transient
  pre-waterfall `equity_irr not computed` warnings are suppressed without silencing
  direct-caller warnings; `run_full_pipeline_v14.py` writes transient patched scenario
  YAMLs inside isolated `tempfile.TemporaryDirectory` paths outside tracked `scenarios/`;
  and `wind_resource.arco_assessment.era5_config_from_scenario` resolves `project.name`
  when top-level `name` is absent.
