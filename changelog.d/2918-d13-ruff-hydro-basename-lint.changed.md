- **Ruff coverage expanded across `scripts/` and `tests/` (`#2918`)** — cleared all
  pre-existing Ruff findings in `scripts/` and `tests/` and removed both directories
  from `extend-exclude` in `ruff.toml`.
- **`hydro_resource` coverage, type-check & security gating (`#2918`)** — added
  `hydro_resource` to `.coveragerc` `source`, CI shard/comparison `--cov` flags
  (`.github/workflows/test-suite.yml`, `.github/workflows/whale-coverage-comparison.yml`),
  `Makefile` (`SURFACE`/`COV`), and the strict `mypy` CI target in
  `.github/workflows/test-suite.yml`.
- **Script basename uniqueness lint (`#2918`)** — added
  `tests/lint/test_script_basename_uniqueness.py` enforcing `LESSON-01`
  (`give-scripts-unique-names.yaml`) against duplicate script basenames and top-level
  package collisions, and relabelled the misnamed `tests/api/test_cashflow_v14_rows.py`
  step in `.github/workflows/regression-smoke.yml`.
