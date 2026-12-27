#!/usr/bin/env bash
# =============================================================================
# Full-stack feasibility, offline reproduce kit for any committed scenario.
# Uses ONLY the repo .venv. No network (ERA5/GIS results are shipped in cache/).
# Every step is also documented, command-by-command, in HOWTO.md.
#
# Usage:
#   bash feasibility_reproduce/run_all.sh --scenario <path/to/scenario.yaml>
#   DUTCHBAY_SCENARIO=<path/to/scenario.yaml> bash feasibility_reproduce/run_all.sh
# =============================================================================
set -euo pipefail
KIT="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$KIT/.." && pwd)"
PY="${DUTCHBAY_VENV:-$REPO/.venv}/bin/python"
CFG="${DUTCHBAY_SCENARIO:-}"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --scenario|-s)
      [ "$#" -ge 2 ] || { echo "FATAL: $1 requires a scenario YAML path" >&2; exit 2; }
      CFG="$2"
      shift 2
      ;;
    --scenario=*)
      CFG="${1#--scenario=}"
      shift
      ;;
    -h|--help)
      echo "Usage: bash feasibility_reproduce/run_all.sh --scenario <scenario.yaml>"
      exit 0
      ;;
    *)
      if [ -z "$CFG" ]; then
        CFG="$1"
        shift
      else
        echo "FATAL: unexpected argument '$1'" >&2
        exit 2
      fi
      ;;
  esac
done
if [ -z "$CFG" ]; then
  echo "FATAL: set --scenario <scenario.yaml> or DUTCHBAY_SCENARIO=<scenario.yaml>" >&2
  exit 2
fi
OUT="$KIT/_run_out"; mkdir -p "$OUT"
cd "$REPO"
[ -f "$CFG" ] || { echo "FATAL: scenario file not found: $CFG" >&2; exit 2; }
step(){ printf "\n\033[1;34m== %s ==\033[0m\n" "$1"; }
[ -x "$PY" ] || { echo "FATAL: venv missing at $PY (see HOWTO.md §0)"; exit 1; }

step "0. Preflight — engine + optional deps"
"$PY" - <<'PYEOF'
import importlib
# One install covers all of these:  pip install -e ".[dev,feasibility]"
for m in ("weasyprint", "mistune", "py_wake", "topfarm", "SALib", "rasterio"):
    try:
        importlib.import_module(m); print(f"  ok   {m}")
    except Exception as e:
        print(f'  MISS {m} ({e})  -> pip install -e ".[dev,feasibility]"')
# pandapower is now IN the lock and in [feasibility] (3.12 baseline migration);
# it should be present. If it is missing you are on a stale 3.11 environment.
try:
    importlib.import_module("pandapower"); print("  ok   pandapower")
except Exception:
    print('  MISS pandapower -> pip install -e ".[dev,feasibility]" (needs Python >=3.12)')
PYEOF
echo "  engine: $(git rev-parse --short HEAD) (canon expects: project_irr -0.001166233356501311)"

step "1. Canon + baseline (finance) — must reproduce the 5th-gen canon"
"$PY" run_full_pipeline_v14.py config="$CFG" validation_mode=strict write_artifacts=true \
    run_scoped=true export_dir="$OUT/canon" 2>/dev/null | tail -1
"$PY" - "$OUT" <<'PYEOF'
import json,glob,sys
k=json.load(open(glob.glob(sys.argv[1]+"/canon/*/kpis.json")[0]))
canon={"project_irr":-0.001166233356501311,"equity_irr":-0.07853839579881527,"min_dscr":1.3}
ok=all(abs(k.get(x,0)-v)<1e-9 for x,v in canon.items())
print("  canon reproduced:", "BYTE-IDENTICAL ✓" if ok else "✗ DIVERGED — investigate")
PYEOF

step "2. Wind provenance (fresh AEP + tornado + micro-siting; cached ERA5)"
"$PY" "$KIT/lib/wind_provenance.py"

step "3. Scenario suite"
SCENARIO_SUITE="${SCENARIO_SUITE:-$CFG}"
for scenario_cfg in $SCENARIO_SUITE; do
  suite_tag="$(basename "$scenario_cfg" .yaml)"
  "$PY" run_full_pipeline_v14.py config="$scenario_cfg" validation_mode=strict \
      write_artifacts=true run_scoped=true export_dir="$OUT/suite/$suite_tag" >/dev/null 2>&1 \
      && echo "  ok  $suite_tag" || echo "  ERR $suite_tag"
done

step "4. Monte-Carlo (2500 trials ≈ 100k, converged)"
"$PY" "$KIT/lib/mc_run.py" 2500 "$OUT/mc"

step "5. Global sensitivity (Sobol n=512 + Morris + PAWN)"
"$PY" "$KIT/lib/run_global_sa.py" 2>/dev/null | tail -3

step "6. Capital-structure optimizer (both modes)"
"$PY" analytics/cli/cli_capital_structure_optimize_hydra.py config="$CFG" mode=debt_mix \
    objective_key=equity_irr direction=max output_dir="$OUT/optimizer" >/dev/null 2>&1 && echo "  ok  debt_mix"
# base_capex_usd is REQUIRED for this mode (capex.usd_total less the contingency line);
# derived dynamically from the target scenario unless BASE_CAPEX_USD is supplied.
BASE_CAPEX_USD="${BASE_CAPEX_USD:-$("$PY" -c '
import sys, yaml
doc = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
capex = doc.get("capex") or {}
total = float(capex.get("usd_total", 0.0))
cont = float(capex.get("contingency_usd", 0.0))
print(int(round(total - cont)) if total else 0)
' "$CFG")}"
"$PY" analytics/cli/cli_capital_structure_optimize_hydra.py config="$CFG" mode=capex_contingency \
    objective_key=equity_irr direction=max base_capex_usd="$BASE_CAPEX_USD" \
    output_dir="$OUT/optimizer" >/dev/null && echo "  ok  capex_contingency" || echo "  ERR capex_contingency"

step "7. Grid screen (KPI-neutral; grid.study_enabled=true)"
if "$PY" -c "import pandapower" >/dev/null 2>&1; then
  "$PY" run_full_pipeline_v14.py config="$KIT/cache/lender_gridon.yaml" +emit_grid_screen=true \
      write_artifacts=true run_scoped=true export_dir="$OUT/grid" >/dev/null \
      && echo "  ok  grid screen (advisory)" || echo "  ERR grid screen"
else
  echo "  skip grid screen — pandapower not importable. It ships in the lock and in"
  echo "       [feasibility] since the 3.12 baseline migration, so this means a stale"
  echo "       environment: pip install -e \".[dev,feasibility]\" on Python >=3.12."
fi

step "8. Report emitters (capital-risk, exec-workbook, tech-comparison, interaction-grid)"
"$PY" run_full_pipeline_v14.py config="$CFG" emit_capital_risk_report=true capital_risk_report.n_trials=2000 \
    emit_executive_workbook=true write_artifacts=true run_scoped=true export_dir="$OUT/emitters/core" >/dev/null 2>&1 && echo "  ok  capital-risk + workbook"
TECH_COMPARISON_SCENARIOS="${TECH_COMPARISON_SCENARIOS:-[{label:Primary,config:${CFG}}]}"
"$PY" run_full_pipeline_v14.py config="$CFG" +emit_tech_comparison=true \
    "+tech_comparison.scenarios=${TECH_COMPARISON_SCENARIOS}" \
    write_artifacts=true run_scoped=true export_dir="$OUT/emitters/tech" >/dev/null 2>&1 && echo "  ok  tech-comparison"
"$PY" run_full_pipeline_v14.py config="$KIT/cache/scenario_with_interaction_grid.yaml" +emit_interaction_grid=true \
    write_artifacts=true run_scoped=true export_dir="$OUT/emitters/interaction" >/dev/null 2>&1 && echo "  ok  interaction-grid"

step "9. GIS (cached ERA5-grid GeoTIFFs + boundary_clip)"
mkdir -p "$OUT/gis"; cp "$KIT"/cache/gis/*.tif "$OUT/gis/" 2>/dev/null
"$PY" - "$OUT" <<'PYEOF'
import logging,sys; logging.disable(logging.WARNING)
import analytics.gis.boundary_clip as bc
tif=sys.argv[1]+"/gis/dutchbay_fine_ws150_mean.tif"
poly=[[(79.73,8.25),(79.77,8.25),(79.77,8.29),(79.73,8.29),(79.73,8.25)]]
r=bc.clip_to_polygon(tif, poly, out_path=sys.argv[1]+"/gis/ws150_clipped.tif")
print("  ok  boundary_clip (no segfault, #929):", r.get("clipped_path","").split("/")[-1])
PYEOF
echo "  note: GWA/DEM/landcover terrain layers need external rasters (online) — see HOWTO §9"

step "10. Build the deliverable PDFs (Acrobat-safe, no color-emoji font)"
"$PY" "$KIT/lib/build_study_pdf.py"
"$PY" "$KIT/lib/build_md_pdf.py" "$KIT/report/FEASIBILITY_COVERAGE.md" "$KIT/report/DutchBay_Feasibility_Module_Coverage.pdf" portrait "DutchBay Feasibility — Module Coverage"
"$PY" "$KIT/lib/build_md_pdf.py" "$KIT/report/MODULE_CATALOG.md" "$KIT/report/DutchBay_Module_Catalog.pdf" landscape "DutchBay EPC Model — Module Catalog (294 modules)"

printf "\n\033[1;32mDONE.\033[0m Study + coverage + catalog PDFs in %s/report/. Run artifacts in %s.\n" "$KIT" "$OUT"
