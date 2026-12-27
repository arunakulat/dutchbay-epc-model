#!/usr/bin/env bash
set -euo pipefail

# ============================================================================
# Release Tagging Helper (requires explicit tag name and clean tree)
# ============================================================================

if [[ $# -lt 1 || -z "${1:-}" ]]; then
  echo "Usage: $0 <tag> [release-notes]" >&2
  exit 2
fi

TAG="$1"
NOTES="${2:-Release ${TAG} (see CHANGELOG.md).}"

if [[ -n "$(git status --porcelain)" ]]; then
  echo "ERROR: Working tree is dirty; commit or clean changes before tagging." >&2
  exit 1
fi

git tag -a "$TAG" -m "$NOTES"
gh repo view >/dev/null
git push origin "$TAG"
gh release create "$TAG" --title "$TAG" --notes "$NOTES"

echo "SUCCESS: Tagged and published release $TAG."
