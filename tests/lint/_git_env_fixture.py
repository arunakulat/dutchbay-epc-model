"""Shared Git environment fixture for GWTF lint tests."""

from __future__ import annotations

import os

import pytest


@pytest.fixture
def clean_host_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop Git config the host injects through ``GIT_CONFIG_COUNT/KEY_n/VALUE_n``.

    Cloud sessions configure their network proxy this way. The GWTF checkpoint and
    recovery scripts rightly refuse any such override ("execution environment override
    present"), so tests that exercise their ordinary path start without it. Tests that
    set an override on purpose still do so after this fixture runs.
    """
    for key in list(os.environ):
        if key == "GIT_CONFIG_COUNT" or key.startswith(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
        ):
            monkeypatch.delenv(key)
