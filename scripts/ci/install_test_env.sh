#!/usr/bin/env bash
# Install the Test Suite shard environment (#2183).
#
# The single install recipe shared by the `test` job in test-suite.yml and the
# test-env-cache.yml warm-up job. Its hash is part of the environment cache key, so any
# edit here rebuilds the cached environment.
#
#   install_test_env.sh            full install into the active interpreter
#   install_test_env.sh --refresh  cache hit: re-register this checkout only
set -euo pipefail

if [ "${1:-}" = "--refresh" ]; then
  # Every dependency is already installed; re-register this checkout so the package
  # metadata (version, entry points) matches the commit under test.
  python -m pip install --no-deps -e ".[wind,gis,solar]"
  exit 0
fi
if [ "$#" -ne 0 ]; then
  echo "usage: $0 [--refresh]" >&2
  exit 2
fi

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
# ".[wind]" pulls the xarray/netcdf4/cdsapi toolchain so the wind adapter + NetCDF/GIS
# xarray tests run in the gate (was opt-in only). "[solar]" brings pvlib (#1531).
python -m pip install -e ".[wind,gis,solar]"
python -m pip install pytest pytest-cov pytest-xdist pytest-split pytest-html
