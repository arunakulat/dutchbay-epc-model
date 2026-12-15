"""Standalone read-only post-emission VIS-01 bundle provenance verifier (#2156).

Verifies an already-emitted ``visuals/<assembly_id>/`` bundle without running
any model calculations, mutating files, or granting lender acceptance.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from app.reports.visual_augmentation import (
    MAX_FILE_BYTES,
    MAX_POLICY_BYTES,
    VisualAugmentationError,
    VisualManifest,
    canonical_json,
    sha,
)

_UNREPLACED_ANCHOR_RE = re.compile(r"<!--VIS-01:[A-Za-z0-9_.-]+-->")
_EXPECTED_EXT = {
    "image/png": ".png",
    "image/svg+xml": ".svg",
}


class VisualProvenanceError(VisualAugmentationError):
    """Fail-closed post-emission VIS-01 bundle provenance verification failure."""


@dataclass(frozen=True)
class VisualProvenanceReceipt:
    """Read-only verification receipt; never a lender acceptance or QA waiver."""

    assembly_id: str
    manifest_sha256: str
    policy_id: str
    audience: str
    figure_count: int
    decision_count: int
    verified_assets: tuple[str, ...]
    documents_verified: bool
    report_qa_required: bool = True
    lender_acceptance_granted: bool = False


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise VisualProvenanceError(f"duplicate JSON key in manifest: {key}")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise VisualProvenanceError(f"non-finite JSON constant in manifest: {token}")


def _validate_child_name(name: str) -> None:
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise VisualProvenanceError(f"unsafe bundle entry name: {name!r}")


def _open_bundle_dir(bundle_or_manifest: Path) -> tuple[Path, int]:
    """Resolve input to a non-symlink bundle directory and open its dir_fd."""
    if not isinstance(bundle_or_manifest, Path):
        raise VisualProvenanceError("bundle_path must be a Path")
    if bundle_or_manifest.is_symlink():
        raise VisualProvenanceError("bundle or manifest path must not be a symlink")
    if bundle_or_manifest.name == "manifest.json":
        bundle_dir = bundle_or_manifest.parent
        if bundle_dir.is_symlink():
            raise VisualProvenanceError("bundle directory must not be a symlink")
    else:
        bundle_dir = bundle_or_manifest
    open_flags = (
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        dir_fd = os.open(bundle_dir, open_flags)
    except OSError as exc:
        raise VisualProvenanceError(
            f"cannot open non-symlink bundle directory: {bundle_dir}"
        ) from exc
    return bundle_dir, dir_fd


def _read_regular_child(dir_fd: int, name: str, *, limit: int) -> bytes:
    """Read a regular non-symlink file inside dir_fd with a strict byte limit."""
    _validate_child_name(name)
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(name, open_flags, dir_fd=dir_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise VisualProvenanceError(f"bundle entry is not a regular file: {name}")
        if st.st_size > limit:
            raise VisualProvenanceError(f"bundle entry exceeds size limit: {name}")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            data = handle.read(limit + 1)
    except VisualProvenanceError:
        if fd is not None:
            os.close(fd)
        raise
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        raise VisualProvenanceError(
            f"cannot read regular non-symlink bundle entry: {name}"
        ) from exc
    if len(data) > limit:
        raise VisualProvenanceError(f"bundle entry exceeds size limit: {name}")
    return data


def _expected_assembly_id(manifest: VisualManifest) -> str:
    return sha(
        canonical_json(
            {
                "run": manifest.run_manifest_sha256,
                "policy": manifest.policy_sha256,
                "input_documents": manifest.input_document_sha256,
                "documents": manifest.output_document_sha256,
                "figures": [f.model_dump(mode="json") for f in manifest.figures],
                "decisions": [d.model_dump(mode="json") for d in manifest.decisions],
            }
        )
    )


def verify_visual_bundle(
    bundle_path: Path,
    *,
    documents: Mapping[str, str] | None = None,
) -> VisualProvenanceReceipt:
    """Verify an emitted VIS-01 bundle directory or manifest.json fail-closed.

    Checks:
    - Bundle directory and every member are regular non-symlink files within limits.
    - ``manifest.json`` parses with no duplicate keys or non-finite numbers and
      satisfies strict ``VisualManifest`` schema validation.
    - Recomputed ``assembly_id`` matches ``manifest.assembly_id`` and the bundle
      directory name.
    - No figure carries ``restricted`` confidentiality, and public-audience
      manifests contain only ``public`` figures.
    - Every ``Figure.asset_name`` is unique, matches its ``figure_id``/``mime``,
      exists on disk with exact ``asset_sha256``, and no orphan/extra entries
      exist in the bundle directory.
    - If ``documents`` are supplied, their UTF-8 SHA-256 digests match
      ``manifest.output_document_sha256``, no unreplaced ``<!--VIS-01:...-->``
      markers remain, and each figure ID appears in its target document.
    """
    bundle_dir, dir_fd = _open_bundle_dir(bundle_path)
    try:
        raw_manifest = _read_regular_child(
            dir_fd, "manifest.json", limit=MAX_POLICY_BYTES
        )
        try:
            decoded = raw_manifest.decode("utf-8")
            json.loads(
                decoded,
                object_pairs_hook=_strict_object_pairs,
                parse_constant=_reject_nonfinite,
            )
            manifest = VisualManifest.model_validate_json(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
            raise VisualProvenanceError(
                "invalid VIS-01 manifest JSON or schema"
            ) from exc

        recomputed_assembly_id = _expected_assembly_id(manifest)
        if manifest.assembly_id != recomputed_assembly_id:
            raise VisualProvenanceError("VIS-01 manifest assembly_id digest mismatch")
        if bundle_dir.name != manifest.assembly_id:
            raise VisualProvenanceError(
                "VIS-01 bundle directory name does not match assembly_id"
            )
        if manifest.audience not in {"public", "private"}:
            raise VisualProvenanceError(
                f"unsupported VIS-01 audience: {manifest.audience!r}"
            )

        seen_figure_ids: set[str] = set()
        seen_asset_names: set[str] = set()
        for fig in manifest.figures:
            if fig.figure_id in seen_figure_ids:
                raise VisualProvenanceError(f"duplicate figure_id: {fig.figure_id}")
            seen_figure_ids.add(fig.figure_id)
            expected_name = f"{fig.figure_id}{_EXPECTED_EXT[fig.mime]}"
            if fig.asset_name != expected_name:
                raise VisualProvenanceError(
                    f"figure asset_name {fig.asset_name!r} does not match {expected_name!r}"
                )
            if fig.asset_name in seen_asset_names:
                raise VisualProvenanceError(f"duplicate asset_name: {fig.asset_name}")
            seen_asset_names.add(fig.asset_name)
            if fig.confidentiality == "restricted":
                raise VisualProvenanceError(
                    f"restricted figure forbidden in emitted bundle: {fig.figure_id}"
                )
            if manifest.audience == "public" and fig.confidentiality != "public":
                raise VisualProvenanceError(
                    f"non-public figure forbidden in public bundle: {fig.figure_id}"
                )

        actual_entries = set(os.listdir(dir_fd))
        expected_entries = {"manifest.json"} | seen_asset_names
        if actual_entries != expected_entries:
            missing = sorted(expected_entries - actual_entries)
            extra = sorted(actual_entries - expected_entries)
            raise VisualProvenanceError(
                f"VIS-01 bundle inventory mismatch (missing={missing}, extra={extra})"
            )

        verified_assets: list[str] = []
        for fig in manifest.figures:
            payload = _read_regular_child(dir_fd, fig.asset_name, limit=MAX_FILE_BYTES)
            if sha(payload) != fig.asset_sha256:
                raise VisualProvenanceError(
                    f"VIS-01 asset SHA-256 mismatch for {fig.asset_name}"
                )
            verified_assets.append(fig.asset_name)

        documents_verified = False
        if documents is not None:
            actual_doc_digests = tuple(
                (doc_id, sha(content.encode("utf-8")))
                for doc_id, content in sorted(documents.items())
            )
            if actual_doc_digests != manifest.output_document_sha256:
                raise VisualProvenanceError(
                    "VIS-01 output document SHA-256 mismatch against manifest"
                )
            for doc_id, content in documents.items():
                if _UNREPLACED_ANCHOR_RE.search(content):
                    raise VisualProvenanceError(
                        f"unreplaced VIS-01 anchor marker in document {doc_id}"
                    )
            for fig in manifest.figures:
                doc_html = documents.get(fig.document_id)
                if doc_html is None or f'id="{fig.figure_id}"' not in doc_html:
                    raise VisualProvenanceError(
                        f"figure {fig.figure_id} missing from emitted document {fig.document_id}"
                    )
            documents_verified = True

        return VisualProvenanceReceipt(
            assembly_id=manifest.assembly_id,
            manifest_sha256=sha(raw_manifest),
            policy_id=manifest.policy_id,
            audience=manifest.audience,
            figure_count=len(manifest.figures),
            decision_count=len(manifest.decisions),
            verified_assets=tuple(verified_assets),
            documents_verified=documents_verified,
            report_qa_required=True,
            lender_acceptance_granted=False,
        )
    finally:
        os.close(dir_fd)
