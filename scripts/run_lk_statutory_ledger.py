"""Explicit internal Sri Lanka statutory ledger runner; never reprices scenarios."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from finance.lk_statutory_ledger import run_request


def main() -> None:
    """CLI entrypoint reading a JSON request file and writing a new receipt file.

    Raises:
        FileExistsError: If the target receipt path already exists.
        ValueError: If the request payload fails strict validation.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("request", type=Path)
    p.add_argument("receipt", type=Path)
    args = p.parse_args()
    result = run_request(args.request.read_bytes())
    with args.receipt.open("x", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
