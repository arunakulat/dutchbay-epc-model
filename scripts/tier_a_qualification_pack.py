#!/usr/bin/env python3
"""Hydra CLI for the Tier-A platform qualification pack (#2663).

``mode=verify`` checks the pack, ``mode=render`` writes the dossier from a valid
manifest, and ``mode=freshness`` lists bound files that have changed since the
subject commit. Each mode prints one JSON receipt.

Run it from the repository root as a module, so that this checkout is imported::

    python -m scripts.tier_a_qualification_pack mode=verify

``verify`` exits 0 only when everything was checked and holds. It exits 1 when a check
fails, and also when a shallow clone left the subject commit, the landing commits, any
file digest or the gate mapping unchecked; ``complete`` is then false and the receipt
says which. ``render`` needs full history for the same reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import hydra
from omegaconf import DictConfig, OmegaConf

from analysis_tools.tier_a_qualification_pack import (
    QualificationPackError,
    freshness_report,
    load_manifest,
    parse_policy,
    render_dossier,
    verify_bindings,
    verify_gate_mapping,
    verify_pack,
    write_dossier,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def run(mode: str, raw_policy: Any, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Run one mode and return its receipt."""
    policy = parse_policy(raw_policy)
    if mode == "verify":
        return verify_pack(repo_root, policy)
    if mode == "freshness":
        return freshness_report(repo_root, policy)
    if mode != "render":
        raise QualificationPackError(f"unknown mode {mode!r}")
    manifest, digest = load_manifest(repo_root, policy)
    report = verify_bindings(manifest, repo_root)
    if (
        not verify_gate_mapping(manifest, policy, report.verified)
        or not report.complete
    ):
        raise QualificationPackError("rendering needs the subject commit's history")
    write_dossier(repo_root, policy, render_dossier(manifest, digest))
    return {"rendered": policy.dossier_path, "manifest_sha256": digest}


@hydra.main(
    version_base="1.3", config_path="../conf", config_name="tier_a_qualification_pack"
)
def main(cfg: DictConfig) -> None:
    """Print one JSON receipt for the selected mode."""
    try:
        receipt = run(str(cfg.mode), OmegaConf.to_container(cfg.policy, resolve=True))
    except QualificationPackError as exc:
        print(json.dumps({"complete": False, "error": str(exc)}, sort_keys=True))
        raise SystemExit(1) from exc
    print(json.dumps(receipt, sort_keys=True))
    if receipt.get("complete") is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
