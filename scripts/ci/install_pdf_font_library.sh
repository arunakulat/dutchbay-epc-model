#!/usr/bin/env bash
# Install libharfbuzz-subset0, the font library the product image uses for PDFs (#2041).
#
# WeasyPrint looks for it by name. Without it, WeasyPrint reduces each embedded font in
# Python instead, which the Dockerfile avoids and which took most of the time of the PDF
# tests. A mirror that is down must not block a merge: the tests still pass on the slow
# path, so this warns and carries on.
set -uo pipefail

PACKAGE=libharfbuzz-subset0
SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO=sudo
APT="apt-get -qq -o Acquire::Retries=3 -o Acquire::http::Timeout=20"

if ldconfig -p | grep -q 'libharfbuzz-subset\.so\.0'; then
  echo "$PACKAGE is already installed."
elif $SUDO $APT update && $SUDO $APT install -y --no-install-recommends "$PACKAGE"; then
  echo "$PACKAGE installed."
else
  echo "::warning::$PACKAGE could not be installed; PDF tests take the slow font path."
fi
