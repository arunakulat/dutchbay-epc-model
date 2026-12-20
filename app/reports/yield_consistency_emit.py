"""Read-only post-run emitter for the cross-technology yield-consistency certificate (#2631)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from analytics.yield_consistency import (
    YieldConsistencyCertificate,
    YieldConsistencyError,
    build_yield_consistency_certificate,
)

DEFAULT_YIELD_CERTIFICATE_NAME = "yield_consistency.certificate.json"


def write_certificate_json(path: Path, cert: YieldConsistencyCertificate) -> Path:
    """Write canonical sorted-key JSON safely without following a target symlink."""
    if path.is_symlink():
        raise YieldConsistencyError(f"refusing to write through symlink: {path}")
    if path.exists() and not path.is_file():
        raise YieldConsistencyError(f"certificate target is not a regular file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        json.dumps(
            cert.model_dump(mode="json"), sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
    finally:
        if fd >= 0:
            os.close(fd)
    return path


def emit_yield_consistency_from_pipeline(
    result: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    output_path: Path,
    *,
    config_path: str | Path | None = None,
    wind_export_path: Path | None = None,
    solar_export_path: Path | None = None,
    strict_require_reference: bool = False,
) -> tuple[Path, YieldConsistencyCertificate]:
    """Emit ``yield_consistency.certificate.json`` from an already-computed pipeline result."""
    if type(strict_require_reference) is not bool:
        raise YieldConsistencyError("strict_require_reference must be a strict bool")
    if not isinstance(result, Mapping):
        raise YieldConsistencyError("pipeline result must be a mapping")
    if not isinstance(effective_config, Mapping):
        raise YieldConsistencyError("effective_config must be a mapping")

    cert = build_yield_consistency_certificate(
        effective_config,
        config_path=config_path,
        pipeline_result=result,
        wind_export_path=wind_export_path,
        solar_export_path=solar_export_path,
    )
    manifest = result.get("run_manifest")
    if isinstance(manifest, Mapping) and manifest.get("config_sha256") is not None:
        manifest_sha = manifest["config_sha256"]
        if cert.config_sha256 != manifest_sha:
            raise YieldConsistencyError(
                f"effective_config SHA-256 ({cert.config_sha256}) disagrees with "
                f"run_manifest.config_sha256 ({manifest_sha})"
            )
    if cert.overall_status == "FAILED":
        raise YieldConsistencyError(
            "yield-consistency certificate FAILED; refusing to emit"
        )
    if strict_require_reference and cert.overall_status != "VERIFIED":
        raise YieldConsistencyError(
            f"strict_require_reference=true requires VERIFIED status; got {cert.overall_status}"
        )
    written = write_certificate_json(Path(output_path), cert)
    return written, cert


__all__ = [
    "DEFAULT_YIELD_CERTIFICATE_NAME",
    "emit_yield_consistency_from_pipeline",
    "write_certificate_json",
]
