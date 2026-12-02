"""Write Python command doubles that work with whitespace in interpreter paths."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path


def write_python_stub(path: Path, body: str) -> None:
    """Use a quoted shell launcher; a kernel shebang cannot quote its path."""
    path.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -c {shlex.quote(body)} "$@"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)
