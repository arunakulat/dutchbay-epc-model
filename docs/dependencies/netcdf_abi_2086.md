# Native netCDF4 qualification — #2086

> **HISTORICAL PR-DRAFT RECORD (2026-12-27, #2966):** This file preserves the point-in-time #2086 dependency qualification note drafted at base `a3352af1` for `netCDF4 1.7.5.1.post1`. For current locked dependencies see `requirements.txt` and `pyproject.toml`; for active holds see `analytics.run_identity.HOLD_UNION` (`#1110`, `v15.6.1`; `F-5` was lifted 2026-12-21 by Owner directive `#2541#issuecomment-7913946984`).

Status: historical PR-draft note (#2086; retained for dependency-qualification provenance). Base:
`a3352af1f41edcb29204b4c170da1de42c9c286e`. No actual project run or private
source evidence is part of this change.

## Cause and supported candidate

The locked netCDF4 1.7.4 reproduces the reported ndarray-size RuntimeWarning
in a freshly reconstructed Python 3.12.16 environment. Both native netCDF4 and
PyWake fail when warnings are made errors **after importing NumPy**. NumPy
installs ignore filters during import, so setting `-Werror` before NumPy loads
alone is an insufficient probe. The new tests enforce the later error policy
in separate interpreters and check their exit status, empty stderr and completion.
For PyWake, Matplotlib's cold font cache is initialized in a distinct subprocess
with the same controlled environment and post-NumPy error policy. Only the known
font-cache initialization log is permitted there; native imports remain in fresh
processes with strict empty stderr. No netCDF4/PyWake pre-import is used. The
test forces a cold cache and a negative control proves RuntimeWarning rejection.

[Unidata issue #1354](https://github.com/Unidata/netcdf4-python/issues/1354)
and [source correction #1471](https://github.com/Unidata/netcdf4-python/pull/1471/files)
identify the obsolete Cython declaration in `include/netCDF4.pxi`.
The upstream correction adds `check_size ignore` to its opaque ndarray
declaration, matching NumPy's declaration. Be precise about the mechanism:
upstream removes an invalid size comparison; it does not change the ndarray
binary layout or establish compatibility by rebuilding it. This diagnosis
does not establish numerical corruption in the previous results.

The candidate is the unmodified released PyPI netCDF4 **1.7.5.1.post1**.
The abstract wind dependency floor and regenerated lock require that release.
There is no DutchBay warning filter, vendor patch or NumPy downgrade.
The upstream source declaration change is explicitly disclosed rather than
presenting disappearance of the warning as sufficient evidence.

[Upstream release history](https://raw.githubusercontent.com/Unidata/netcdf4-python/master/Changelog)
also identifies the 1.7.5.1 netCDF-C version-comparison/diskless-persistence fix
and the post1 Linux plugin-packaging correction. The released
[PyPI metadata](https://pypi.org/project/netCDF4/1.7.5.1.post1/)
requires Python >=3.11 and NumPy >=1.23.2. The Mac ABI3 wheels target macOS
15 or newer; older Mac deployment and Windows are unqualified by this task.
No dependency policy cap is removed, including PyWake's existing security cap.

| Dependency | Baseline | Candidate |
|---|---|---|
| NumPy | 2.4.6 | 2.4.6 |
| netCDF4 | 1.7.4 | 1.7.5.1.post1 |
| PyWake | 2.6.19 | 2.6.19 |
| SciPy | 1.18.1 | 1.18.1 |
| h5py | 3.16.0 | 3.16.0 |
| xarray | 2026.7.0 | 2026.7.0 |

## Bounded verification

The disposable environment was created with the governed Python 3.12.16
interpreter and populated from the exact existing 316-distribution lock.
The baseline reproduced the warning before netCDF4 alone was upgraded.
`make lock` then resolved the complete declared extras under `constraints.txt`
in that environment: the sole distribution delta is netCDF4. The temporary
editable project install used by the lock recipe was removed afterwards.
The persistent shared environment was not resynced or altered.

`ABI_PY` below denotes that disposable environment's absolute Python path;
all checks ran from the exclusive task worktree with that worktree first on
`PYTHONPATH`, `PYTHONDONTWRITEBYTECODE=1`, and the fast test profile. Counts
are separate invocations, not additive qualification milestones.

| Check | Command or exact selection | Observed result |
|---|---|---|
| Baseline native imports | Import NumPy; set `warnings.simplefilter('error')`; import `netCDF4._netCDF4` or `py_wake`, each in a fresh process | Both fail with the reported expected-16/observed-96 RuntimeWarning |
| Regression guard negative control | Shared baseline Python, `-m pytest -q -p no:cacheprovider tests/wind/test_netcdf_abi.py -k native_import` | Both import tests fail on the original 1.7.4; expected negative control |
| Candidate native I/O | `ABI_PY -m pytest -q -p no:cacheprovider -W error tests/wind/test_netcdf_abi.py` | 5 passed, no warnings; native imports, warning-policy negative control and compressed/masked NetCDF data read through netCDF4, h5py and xarray, both h5py/netCDF4 import orders |
| Canonical native/wake selection | Same pytest options, `tests/wind/test_netcdf_abi.py tests/analytics/test_bankable_aep.py tests/wind/test_layout_optimizer.py` | 40 passed, no warnings |
| Mixed-height numerical parity | Exact frozen HH02 screen, homogeneous and 100m/120m synthetic cases, identical power/Ct and shear inputs, old and candidate environments | Entire per-turbine, owner and total energy vectors exactly equal; vector SHA-256 `334f4ba790060e0838c339085350c1868b6bd055086a7ab852449ce0a5b82b91` |
| Exact combined WHALE | `ABI_PY -m pytest -q -p no:cacheprovider -W error docs/research/hub_height_2074*/test*.py` | 85 passed, no warnings |
| Expanded combined regression | Same seven WHALE test files plus the nine canonical files listed below | 379 passed, no warnings |
| Distribution consistency | `ABI_PY -m pip check` | No broken requirements found |
| Types | Governed Python `-m mypy --config-file mypy.ini --cache-dir=/tmp/2086-mypy tests/wind/test_netcdf_abi.py` | No issues in 1 source file |
| Lint and format | Governed Ruff check, Black check and isort check over the new test | Pass |
| Changelog | Governed `scripts/compile_changelog.py --dry-run` | Exit 0; no changelog rewrite |

Expanded canonical selection:

```text
tests/analytics/test_committed_interest_mc_2011.py
tests/analytics/test_bankable_aep.py
tests/analytics/test_covenant_breach_shared.py
tests/analytics/test_emit_selection.py
tests/analytics/test_native_capex_overrides.py
tests/analytics/test_run_manifest.py
tests/app/test_module_ledger.py
tests/wind/test_mcp.py
tests/wind/test_layout_optimizer.py
```

The seven frozen draft heads are #2076/#2078/#2079/#2080/#2082/#2083/#2084.
Their 28 additive paths were verified by Git blob and mode, temporarily
materialized in the new worktree and removed only after re-verification.
They are not part of this dependency PR. The previous combined worktree and
all seven draft refs remain unchanged. The evidence pack binds the final
dependency head and the frozen overlay manifest without putting private study
evidence in the public repository.

## Remaining gates and limits

The targeted native workflow runs the locked Python 3.12 selection on Ubuntu
and macOS 15 against the exact PR head, including `pip check`. Its observed
results belong in the PR evidence pack. A pending job is not a pass. The initial
head's hosted run passed 39 checks on Ubuntu; macOS passed 38 and exposed an
over-broad empty-stderr assertion when Matplotlib logged font-cache creation.
The final probe initializes the cold font cache separately, preserves strict
native stderr checks and adds the warning-policy negative control; fresh hosted
evidence is required on its head.
Full sharded CI, coverage, applicable Grid Study and independent domain and
assurance acceptance remain separate REVIEW-01 merge gates. The dependency
paths require Grid Study at merge qualification; the draft skip is not a waiver.
No Ready transition or merge is authorized by this record.

The legacy `dutchbay_bootstrap.py` searches only a worktree/parent `.venv`
and therefore fails its layout check despite the actual persistent environment
passing `check_venv.sh`. The canonical rules bootstrap (79 active rules),
project association and R25 worktree/base preflight passed. This task records
that stale helper limitation without creating a replacement environment or
editing unrelated bootstrap logic. Shared-environment governance is unchanged;
no claim of a shared-runtime resync or two-worktree resync qualification is made.

The earlier unresolved structural-load candidate was deliberately planted
synthetic negative-control evidence: withholding an optimum was correct.
Actual site suitability still needs qualified external load/site evidence.
Structural constraints must never be bypassed to force a selected optimum.
#1110, the v15.6.1 reliance boundary, and every owner-specific approval and
publication HOLD remain in force (F-5 was subsequently lifted on 2026-12-21 by
Owner directive #2541#issuecomment-7913946984). This draft changes no finance/covenant logic
or project configuration, and makes no project-specific KPI or design claim.
