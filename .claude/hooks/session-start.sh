#!/bin/bash
# =============================================================================
# SessionStart hook — provision the environment for Claude Code on the web.
#
# The remote container is ephemeral: it is cloned fresh and reclaimed on
# inactivity, so a .venv cannot be persisted between sessions. What CAN be
# persisted is the recipe — this hook — so every web session boots with an
# environment that can actually run the tests and the linters.
#
# Local sessions are left alone (see CLAUDE_CODE_REMOTE below); on your own
# machine `make setup` / `setup_venv.sh` remain the canonical bootstrap and this
# hook deliberately does not second-guess them.
# =============================================================================
set -euo pipefail

# Web/remote only. A local session keeps whatever venv the developer has.
if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

REPO="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
cd "$REPO"

VENV="$REPO/.venv"
PY="$VENV/bin/python"
STAMP="$VENV/.session-start-stamp"

# Idempotence: re-installing costs several minutes, so skip when the venv
# already matches the current dependency manifests. Any edit to the lock or to
# pyproject changes the hash and forces a refresh.
manifest_hash() {
  cat requirements.txt pyproject.toml 2>/dev/null | sha256sum | cut -d' ' -f1
}

# --- 1. Interpreter -----------------------------------------------------------
# 3.12 is the CI baseline. Pick it explicitly rather than trusting `python3`, and
# do not silently promote a fresh session to an unqualified later minor release.
PYTHON_CMD=""
for c in python3.12 python3 python; do
  if command -v "$c" >/dev/null 2>&1 \
     && "$c" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))' \
       >/dev/null 2>&1; then
    PYTHON_CMD="$c"; break
  fi
done
if [ -z "$PYTHON_CMD" ]; then
  echo "session-start: Python 3.12 not found; cannot provision" >&2
  exit 1
fi

# --- 2. Virtualenv ------------------------------------------------------------
# A REAL venv is required, not a --user install into the system interpreter:
# Debian's patched setuptools raises `AttributeError: install_layout` when pip
# builds the legacy sdists in the lock (antlr4-python3-runtime, odfpy), which
# fails the whole install. A fresh venv ships clean build tooling and avoids it.
if [ -x "$PY" ] \
   && ! "$PY" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))' \
     >/dev/null 2>&1; then
  echo "session-start: existing .venv is not Python 3.12; recreate it before continuing" >&2
  exit 1
fi

if [ ! -x "$PY" ]; then
  echo "session-start: creating $VENV"
  "$PYTHON_CMD" -m venv "$VENV"
  "$PY" -m pip install --quiet --upgrade pip setuptools wheel
fi

# --- 3. Dependencies ----------------------------------------------------------
# requirements.txt is the fully-pinned reproducibility lock; [dev] is the gate
# toolchain (ruff/black/isort, mypy + stubs, pytest + xdist/cov/split, bandit,
# pip-audit). Together these are exactly what the tests and linters need.
# Extras are selectable so a session can be provisioned for the work it will do.
# DUTCHBAY_EXTRAS is a comma-separated extras list. It is normally supplied by the
# `env` block in .claude/settings.json, which the harness injects before this hook
# runs, so a web session provisions FULLY without anyone having to remember a flag.
#
# The fallback below is the same full set rather than a bare `dev`: relying on the
# env alone would mean a silently under-provisioned session if the injection ever
# failed, and an under-provisioned session fails LATE (a missing import halfway
# through a run) instead of loudly at start. Set DUTCHBAY_EXTRAS=dev explicitly
# for the fast tests-and-linters-only path.
#
#   dev                             tests + linters only (fastest)
#   dev,feasibility                 + the reproduce kit: wind/micrositing/gis/
#                                     report/grid — PyWake, TopFarm, WeasyPrint,
#                                     rasterio, pandapower/andes/OpenDSS
#   dev,feasibility,jobs            + redis/arq (async job path)
#   dev,feasibility,jobs,solar,pareto   everything (pvlib, pymoo)
#
# NOTE: several capabilities are CORE and need no extra at all — the BESS stack
# (finance.bess_revenue / bess_lcos / bess_project_economics,
# analytics.grid.capabilities.bess_soc) is always available.
#
# The full set adds roughly a gigabyte (JAX/numba/openmdao/jupyterlab via TopFarm)
# and a few minutes to session start. That cost is paid deliberately: the repo's
# work needs grid, micro-siting and the job path far more often than it needs a
# fast start, and a half-provisioned environment is the more expensive failure.
DUTCHBAY_EXTRAS_DEFAULT="dev,feasibility,jobs,solar,pareto"
DUTCHBAY_EXTRAS="${DUTCHBAY_EXTRAS:-${DUTCHBAY_INSTALL_FEASIBILITY:+dev,feasibility}}"
DUTCHBAY_EXTRAS="${DUTCHBAY_EXTRAS:-$DUTCHBAY_EXTRAS_DEFAULT}"

# The project itself is NOT installed, editable or otherwise. The environment
# contract (dutchbay_environment.py) refuses an editable DutchBay installation, so
# this hook installs only the DEPENDENCIES of the selected extras and the checkout is
# imported through PYTHONPATH (step 4), the same as the shared environment on the
# owner's machine (scripts/development_environment.sh). A container that an earlier
# version of this hook provisioned with `pip install -e` has that install and its
# checkout egg-info removed; the "|no-project" stamp suffix forces that once (#1376).
STAMP_VALUE="$(manifest_hash)|$DUTCHBAY_EXTRAS|no-project"
if [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$STAMP_VALUE" ]; then
  echo "session-start: dependencies already current — skipping install"
else
  echo "session-start: installing pinned lock + [$DUTCHBAY_EXTRAS] dependencies (a few minutes)"
  "$PY" -m pip install --quiet -r requirements.txt
  EXTRA_REQS="$VENV/.session-start-extras.txt"
  # Expand the extras from pyproject, following self-references such as
  # "dutchbay-epc-model[wind,grid]", and fail loudly on an unknown extra.
  "$PY" - "$DUTCHBAY_EXTRAS" > "$EXTRA_REQS" <<'PYEOF'
import sys
import tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

project = tomllib.load(open("pyproject.toml", "rb"))["project"]
own_name = canonicalize_name(project["name"])
optional = project.get("optional-dependencies", {})
lines = list(project.get("dependencies", []))
pending = [extra.strip() for extra in sys.argv[1].split(",") if extra.strip()]
seen = set()
while pending:
    extra = pending.pop()
    if extra in seen:
        continue
    if extra not in optional:
        sys.exit(f"session-start: unknown extra {extra!r} in DUTCHBAY_EXTRAS")
    seen.add(extra)
    for line in optional[extra]:
        requirement = Requirement(line)
        if canonicalize_name(requirement.name) == own_name:
            pending.extend(requirement.extras)
        else:
            lines.append(line)
print("\n".join(dict.fromkeys(lines)))
PYEOF
  "$PY" -m pip install --quiet -r "$EXTRA_REQS"
  if "$PY" -m pip show --quiet dutchbay-epc-model >/dev/null 2>&1; then
    "$PY" -m pip uninstall --quiet --yes dutchbay-epc-model
  fi
  rm -rf "$REPO/dutchbay_epc_model.egg-info"
  printf '%s' "$STAMP_VALUE" > "$STAMP"
fi

# Redis is needed by the async job path ([jobs]). The server binary ships in the
# image; start it only when the extra was actually requested, and never fail the
# session if it cannot start — the job path is opt-in, not load-bearing.
case ",$DUTCHBAY_EXTRAS," in
  *,jobs,*)
    if command -v redis-server >/dev/null 2>&1; then
      if redis-cli ping >/dev/null 2>&1; then
        echo "session-start: redis already running"
      else
        redis-server --daemonize yes --port 6379 --save '' --appendonly no >/dev/null 2>&1 \
          && echo "session-start: redis started on :6379" \
          || echo "session-start: WARNING redis-server failed to start (job path unavailable)"
      fi
    else
      echo "session-start: WARNING redis-server not on PATH (job path unavailable)"
    fi
    ;;
esac

# The [report] extra makes PDFs with the font library that the product image and CI use.
# The script warns and carries on when the package cannot be downloaded.
case ",$DUTCHBAY_EXTRAS," in
  *,feasibility,* | *,report,*) bash scripts/ci/install_pdf_font_library.sh ;;
esac

# --- 4. Session environment ---------------------------------------------------
# The checkout must import from ANY working directory, not only the repository root.
# The env-file exports below cannot deliver that: a hook is a subprocess and cannot
# export into the shell that started it, and CLAUDE.md's manual invocation sets no
# CLAUDE_ENV_FILE at all, so a hand-run hook left `import analytics` working only
# from the checkout root (#1377, assurance O-1).
#
# A path-only .pth naming THIS checkout is not an installation. It writes no
# dist-info, no direct_url.json and no checkout egg-info, so dutchbay_environment.py
# still reports editable_project_install false and project_install_url null; that
# contract collects a .pth into foreign_checkout_paths only when the path names a
# DIFFERENT checkout, so naming this one is exactly what it permits. Written with
# `>`, never `>>`: one path, one line, rewritten on every start, so it cannot
# accumulate the way the appended PATH export once did, and a moved or renamed
# checkout self-corrects on the next session.
CHECKOUT_PTH="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/dutchbay-checkout.pth"
printf '%s\n' "$REPO" > "$CHECKOUT_PTH"

# Put the venv first on PATH so `python`, `pytest` and `ruff` resolve to it
# without every command needing an explicit .venv/bin/ prefix.
if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
  {
    echo "export VIRTUAL_ENV=\"$VENV\""
    # The checkout is not installed into the venv (step 3), so it is imported from
    # PYTHONPATH, prepended only when absent for the same reason as PATH below.
    printf 'case ":${PYTHONPATH:-}:" in *":%s:"*) ;; *) export PYTHONPATH="%s${PYTHONPATH:+:$PYTHONPATH}" ;; esac\n' "$REPO" "$REPO"
    # Prepend only when absent. This file is APPENDED to on every session start
    # and re-sourced by every shell, so an unconditional prepend accumulates one
    # duplicate per resume -- PATH was observed carrying 18 copies of .venv/bin
    # (32 entries, 15 unique) before this guard. First match wins either way, so
    # the duplicates were harmless but unbounded. The manifest-hash stamp above
    # makes the INSTALL idempotent; it never guarded this export.
    printf 'case ":$PATH:" in *":%s/bin:"*) ;; *) export PATH="%s/bin:$PATH" ;; esac\n' "$VENV" "$VENV"
  } >> "$CLAUDE_ENV_FILE"
fi

echo "session-start: ready — $("$PY" -V)"
