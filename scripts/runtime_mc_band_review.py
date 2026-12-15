"""Held Monte Carlo authored-band review of a pinned native summary.

No samples, range changes, calibration, or model evaluation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from analytics.mc.covenant import resolve_config_value, resolve_mc_section
from analytics.mc.engine import MonteCarloEngine
from analytics.run_manifest import config_sha256

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import ArtifactReceiptError, _json
else:
    from verify_native_artifact_receipt import ArtifactReceiptError, _json

_LIMIT = 64 * 1024 * 1024


class ReviewPins(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    summary_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    resolved_config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactReceiptError(message)


def _object(value: Any) -> dict[str, Any]:
    _require(isinstance(value, dict), "invalid mapping")
    return dict(value)


def _numeric(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _raw_value(cfg: dict[str, Any], name: str) -> Any:
    node: Any = cfg
    for segment in name.split("."):
        if not isinstance(node, dict) or segment not in node:
            return None
        node = node[segment]
    return node


def review_mc_bands(summary: Path, *, pins: ReviewPins) -> dict[str, Any]:
    """Audit authored bands only, reusing the canonical engine extractor.

    A match does not establish distribution adequacy, economic coherence or
    effective runtime approval. The calibrated FX unit domain is not a spot band.
    """
    with summary.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(0 < len(raw) <= _LIMIT, "summary byte bound")
    _require(
        hashlib.sha256(raw).hexdigest() == pins.summary_sha256,
        "summary digest mismatch",
    )
    s = _object(_json(raw))
    _require(s.get("status") == "success", "unsuccessful native summary")
    cfg = _object(_object(s.get("scenario_result")).get("config"))
    manifest = _object(s.get("run_manifest"))
    _require(
        config_sha256(cfg)
        == pins.resolved_config_sha256
        == manifest.get("config_sha256"),
        "resolved config digest mismatch",
    )
    mc = resolve_mc_section(cfg)
    params = mc.get("parameters")
    _require(
        isinstance(params, list) and 0 < len(params) <= 1000 and "params" not in mc,
        "explicit parameter list required",
    )
    assert isinstance(params, list)
    names_seen: set[str] = set()
    for raw_param in params:
        p = _object(raw_param)
        name = p.get("name")
        _require(type(name) is str and bool(name.strip()), "invalid parameter name")
        assert isinstance(name, str)
        _require(
            name not in names_seen and all(name.split(".")),
            "duplicate or invalid parameter name",
        )
        names_seen.add(name)
        kind = p.get("distribution", p.get("kind", "uniform"))
        _require(
            type(kind) is str and ("distribution" not in p or "kind" not in p),
            "ambiguous distribution",
        )
        if kind != "fx_calibrated":
            _require(
                "low" in p
                and "high" in p
                and "min" not in p
                and "max" not in p
                and _numeric(p["low"])
                and _numeric(p["high"]),
                "explicit finite numeric bounds required",
            )
        else:
            _require(
                not set(p).intersection({"low", "high", "min", "max"}),
                "FX transform is not an authored scalar band",
            )
    # Canonical extraction validates shape names, ordering and source requirement,
    # and supplies authoritative dead-key and base-outside classifications.
    names, bounds, kinds, dead, outside = MonteCarloEngine._extract_param_definitions(
        cfg
    )
    _require(
        len(names) == len(bounds) == len(kinds) == len(params),
        "canonical parameter census mismatch",
    )
    rows: list[dict[str, Any]] = []
    for name, (low, high), kind in zip(names, bounds, kinds, strict=True):
        base_raw = _raw_value(cfg, name)
        if kind == "fx_calibrated":
            disposition = "FX_TRANSFORM_REQUIRES_SEPARATE_QUALIFICATION"
            base = None
            band = None
        elif name in dead:
            disposition = "UNRESOLVED_DRIVER"
            base = None
            band = [low, high]
        elif not _numeric(base_raw):
            disposition = "NONNUMERIC_BASE"
            base = None
            band = [low, high]
        else:
            base = resolve_config_value(cfg, name)
            _require(
                base is not None and math.isfinite(base),
                "canonical base resolution mismatch",
            )
            disposition = (
                "REVISE_RECONFIRM" if name in outside else "WITHIN_AUTHORED_BAND"
            )
            band = [low, high]
        rows.append(
            {
                "name": name,
                "distribution": kind,
                "base": base,
                "authored_band": band,
                "disposition": disposition,
            }
        )
    _require(
        config_sha256(cfg) == pins.resolved_config_sha256,
        "configuration changed during review",
    )
    return {
        "schema": "dutchbay.runtime-mc-band-review.v1",
        "resolved_config_sha256": pins.resolved_config_sha256,
        "parameters": rows,
        "base_outside_bounds": list(outside),
        "dead_param_names": list(dead),
        "configured_trial_count": mc.get("n_scenarios"),
        "trial_execution_established": False,
        "fx_population_binding_established": False,
        "range_changes": 0,
        "calibration_performed": False,
        "effective_values_admitted": 0,
        "release": "HOLD",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--summary-sha256", required=True)
    parser.add_argument("--resolved-config-sha256", required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            review_mc_bands(
                args.summary,
                pins=ReviewPins(
                    summary_sha256=args.summary_sha256,
                    resolved_config_sha256=args.resolved_config_sha256,
                ),
            ),
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
