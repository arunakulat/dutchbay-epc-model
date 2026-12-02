"""Explicit local WHALE preview collection: isolate the full-history grid receipt.

Load only with -p scripts.ci.whale_preview_collection. The required full
regression and full-history grid workflows are unaffected.
"""

from __future__ import annotations

from pathlib import Path

import pytest

FULL_HISTORY_RECEIPT = Path("tests/grid/test_base_candidate_physical_receipt.py")


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    if collection_path == config.rootpath / FULL_HISTORY_RECEIPT:
        return True
    return None  # leave every other collection decision to pytest
