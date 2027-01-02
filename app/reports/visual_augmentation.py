"""Source-safe report visual augmentation; no model calculation or source admission."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import math
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Mapping, cast

from pydantic import Field, ValidationError, model_validator

if TYPE_CHECKING:
    from app.reports.report_model import ReportContext

from analytics.visual_settings import Digest, StrictRecord
from analytics.visual_settings import VisualSettings as VisualSettings

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")]
Volume = Literal["executive", "engineering", "energy_capital", "returns_risk", "esg"]
Chart = Literal["net_aep", "annual_dscr", "project_equity_irr"]
Diagram = Literal[
    "hub_height",
    "wake",
    "shadow_flicker",
    "shared_infrastructure",
    "esms",
    "bess_safety",
]
Kind = Literal[
    "evidence_figure",
    "evidence_map",
    "evidence_table",
    "photo_evidence",
    "engineering_graphic",
    "pr_graphic",
    "model_derived_chart",
    "generated_explanatory_graphic",
]
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
MAX_POLICY_BYTES = 8 * 1024 * 1024


class VisualAugmentationError(ValueError):
    """Fail-closed visual policy, provenance or placement failure."""


class FileRef(StrictRecord):
    """Authorized root-relative file and exact SHA-256."""

    path: str
    sha256: Digest


class SourceAsset(StrictRecord):
    """One candidate from an externally admitted EIA, engineering or PR catalogue."""

    visual_id: Identifier
    kind: Literal[
        "evidence_figure",
        "evidence_map",
        "evidence_table",
        "photo_evidence",
        "engineering_graphic",
        "pr_graphic",
    ]
    title: str
    alt_text: str
    source_id: Identifier
    source_version: str
    locator: str
    original: FileRef
    asset: FileRef
    reviewed_asset_sha256: Digest | None = None
    admission: Literal["admitted", "candidate", "rejected"]
    visual_review: Literal["verified", "unreviewed", "rejected"]
    rights: Literal["permitted", "denied", "unknown"]
    confidentiality: Literal["public", "private", "restricted"]
    sensitivity: Literal["clear", "personal_data", "unknown"]
    applicability: Literal["current", "historical_reference", "illustrative"]
    config_sha256: Digest | None = None
    crop_description: str | None = None
    tags: tuple[Identifier, ...] = ()
    priority: Annotated[int, Field(ge=0, le=100)] = 0


class Catalogue(StrictRecord):
    """Versioned normalized catalogue, not a source-admission authority."""

    schema_version: Literal["1.0"]
    assets: Annotated[tuple[SourceAsset, ...], Field(max_length=2048)]


class VisualRequest(StrictRecord):
    """Private policy maps canonical section IDs to actual document anchors."""

    document_id: Identifier
    section_id: Identifier
    volume: Volume
    slot: Identifier
    tags: tuple[Identifier, ...] = ()
    charts: tuple[Chart, ...] = ()
    diagrams: tuple[Diagram, ...] = ()
    max_figures: Annotated[int, Field(ge=1, le=8)] = 3
    required: bool = False


class VisualPolicy(StrictRecord):
    """Owner-supplied applicability and discovery policy, loaded by verified hash."""

    schema_version: Literal["1.0"]
    policy_id: Identifier
    config_sha256: Digest
    scenario_variant: str
    scope: str
    audience: Literal["public", "private"]
    catalogues: Annotated[tuple[FileRef, ...], Field(max_length=16)] = ()
    requests: Annotated[tuple[VisualRequest, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def unique_slots(self) -> VisualPolicy:
        """Require each document slot to have one unambiguous owner."""
        keys = [(r.document_id, r.slot) for r in self.requests]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate visual document slot")
        return self


class Decision(StrictRecord):
    """Candidate disposition or missing requirement, with explicit reason."""

    document_id: Identifier
    section_id: Identifier
    volume: Volume
    candidate_id: str
    status: Literal["selected", "omitted", "blocked", "failed", "not_applicable"]
    reason: str
    figure_id: str | None = None
    asset_sha256: Digest | None = None


class Figure(StrictRecord):
    """Exact figure provenance and placement; raw bytes remain in the asset package."""

    figure_id: Identifier
    candidate_id: str
    document_id: Identifier
    section_id: Identifier
    volume: Volume
    slot: Identifier
    kind: Kind
    caption: str
    alt_text: str
    source_id: str
    source_version: str
    locator: str
    source_sha256: Digest
    asset_sha256: Digest
    input_asset_sha256: Digest | None = None
    source_applicability: str
    confidentiality: str
    rights: str
    review: str
    asset_name: str
    mime: Literal["image/png", "image/svg+xml"]
    chart_values: tuple[tuple[str, float], ...] = ()
    chart_unit: str | None = None
    chart_basis: str | None = None
    chart_field: str | None = None
    generation_method: str | None = None
    crop_description: str | None = None


class VisualManifest(StrictRecord):
    """VIS-REG-01: exact computational provenance, separate assembly and dispositions."""

    schema_version: Literal["1.0"] = "1.0"
    policy_id: Identifier
    policy_sha256: Digest
    config_sha256: Digest
    run_manifest_sha256: Digest
    computed_at: str
    engine_version: str
    git_sha: str
    scenario_variant: str
    scope: str
    audience: str
    report_grade: str
    assembly_id: Digest
    input_document_sha256: tuple[tuple[str, Digest], ...]
    output_document_sha256: tuple[tuple[str, Digest], ...]
    figures: tuple[Figure, ...]
    decisions: tuple[Decision, ...]


@dataclass(frozen=True)
class VisualBundle:
    """Rendered documents and their immutable visual manifest."""

    documents: Mapping[str, str]
    manifest: VisualManifest
    manifest_path: Path

    def receipt(self) -> dict[str, Any]:
        """Return compact runtime status, never a lender acceptance claim."""
        issues = any(
            d.status == "failed"
            or d.reason in {"no eligible visual", "document or anchor not emitted"}
            for d in self.manifest.decisions
        )
        status = (
            "not_run"
            if not self.manifest.figures
            else "partial" if issues else "completed"
        )
        return {
            "status": status,
            "assembly_id": self.manifest.assembly_id,
            "manifest_path": str(self.manifest_path),
            "selected": len(self.manifest.figures),
            "omitted_or_blocked": sum(
                d.status != "selected" for d in self.manifest.decisions
            ),
            "placement_documents": sorted(
                {f.document_id for f in self.manifest.figures}
            ),
            "placement_volumes": sorted({f.volume for f in self.manifest.figures}),
            "manifest_sha256": sha(self.manifest_path.read_bytes()),
            "visual_review": "source-reviewed or generated candidate; report-object QA required",
        }


def sha(data: bytes) -> str:
    """Digest exact bytes."""
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> bytes:
    """Stable strict JSON representation; reject non-finite numbers."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def read_verified(root: Path, ref: FileRef, limit: int = MAX_FILE_BYTES) -> bytes:
    """Read a local regular file within an authorized root, verify its exact bytes."""
    rel = Path(ref.path)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts or "://" in ref.path:
        raise VisualAugmentationError("unsafe root-relative visual path")
    candidate = root / rel
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise VisualAugmentationError("visual symlink refused")
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
        if not resolved.is_file() or resolved.stat().st_size > limit:
            raise VisualAugmentationError("visual file absent or exceeds size limit")
        with resolved.open("rb") as stream:
            data = stream.read(limit + 1)
    except (OSError, ValueError) as exc:
        raise VisualAugmentationError(
            "visual source unavailable or outside authorized root"
        ) from exc
    if len(data) > limit or sha(data) != ref.sha256:
        raise VisualAugmentationError("visual source digest mismatch or size limit")
    return data


def _asset_reason(asset: SourceAsset, policy: VisualPolicy) -> str | None:
    if asset.admission != "admitted" or asset.visual_review != "verified":
        return "not admitted and visually verified"
    if asset.reviewed_asset_sha256 != asset.asset.sha256:
        return "review does not bind exact asset digest"
    if asset.rights != "permitted" or asset.sensitivity != "clear":
        return "rights or sensitivity not cleared"
    if asset.confidentiality == "restricted" or (
        policy.audience == "public" and asset.confidentiality != "public"
    ):
        return "confidentiality restriction"
    if asset.applicability == "current" and asset.config_sha256 != policy.config_sha256:
        return "asset not bound to current effective configuration"
    if (
        not asset.title.strip()
        or not asset.alt_text.strip()
        or not asset.locator.strip()
    ):
        return "missing meaningful caption, accessibility text or locator"
    return None


def _png(data: bytes) -> bytes:
    """Decode admitted raster data and strip ancillary metadata; never embed source SVG."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise VisualAugmentationError("Pillow required for raster evidence") from exc
    try:
        with Image.open(io.BytesIO(data)) as image:
            if (
                image.format not in {"PNG", "JPEG"}
                or image.width * image.height > MAX_IMAGE_PIXELS
            ):
                raise VisualAugmentationError("unsupported or oversized visual raster")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            output = io.BytesIO()
            image.convert("RGB").save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise VisualAugmentationError("invalid visual raster") from exc


def _svg(body: str, title: str) -> bytes:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 360" role="img">'
        f"<title>{html.escape(title)}</title>"
        '<rect width="720" height="360" fill="white"/>'
        '<g font-family="sans-serif" font-size="15" fill="#23374a">'
        f"{body}</g></svg>"
    ).encode("utf-8")


def _text(
    x: float, y: float, content: str, *, size: int = 15, anchor: str = "middle"
) -> str:
    return f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size}" text-anchor="{anchor}">{html.escape(content)}</text>'


def _diagram(name: Diagram) -> tuple[bytes, str]:
    labels = {
        "hub_height": "Hub height, rotor diameter and tip height",
        "wake": "Wind direction and mixed-height wake overlap",
        "shadow_flicker": "Shadow flicker: moving rotor shadow and receptor",
        "shared_infrastructure": "Conceptual shared storage and grid infrastructure",
        "esms": "Environmental and social management cycle",
        "bess_safety": "Battery safety management: prevention, detection, response",
    }
    title = labels[name]
    if name == "hub_height":
        body = (
            '<path d="M40 300H680 M352 300L358 145H362L368 300" stroke="#23374a" fill="#d1dce0"/>'
            '<circle cx="360" cy="145" r="90" fill="none" stroke="#40878b" stroke-dasharray="5 5"/>'
            '<path d="M360 145L360 55 M360 145L282 190 M360 145L438 190" stroke="#23374a" stroke-width="7"/>'
            '<path d="M210 145V300 M185 55V300 M510 55V235" stroke="#40878b" stroke-width="2"/>'
            + _text(125, 120, "Tip = H + D/2")
            + _text(140, 235, "Hub height H")
            + _text(580, 145, "Rotor D")
        )
    elif name == "wake":
        body = (
            '<path d="M35 300H685 M160 300V135 M450 300V205 M160 85V185 M450 165V245" stroke="#23374a" stroke-width="6"/>'
            '<path d="M160 90L690 25V255L160 180Z" fill="#80b9bc" opacity=".35"/>'
            '<path d="M160 135H675 M35 80H120L105 69 M120 80L105 91" stroke="#40878b" fill="none" stroke-width="3"/>'
            + _text(78, 62, "Wind")
            + _text(350, 95, "Wake expands")
            + _text(480, 275, "Partial rotor overlap")
        )
    elif name == "shadow_flicker":
        body = (
            '<circle cx="105" cy="78" r="31" fill="#e8b84a"/>'
            '<path d="M25 295H695 M350 295V120 M350 120V65 M350 120L300 150 M350 120L400 150" stroke="#23374a" stroke-width="6"/>'
            '<path d="M105 78L590 295 M105 78L470 295" stroke="#a68a3c" stroke-dasharray="6 5"/>'
            '<path d="M350 295L650 295L470 275Z" fill="#708795" opacity=".45"/>'
            '<rect x="560" y="245" width="65" height="50" fill="#d1dce0" stroke="#23374a"/>'
            + _text(105, 38, "Sun")
            + _text(350, 45, "Rotor")
            + _text(593, 235, "Receptor")
        )
    else:
        steps = {
            "shared_infrastructure": (
                "Wind SPV A",
                "Shared BESS / substation",
                "Grid interface",
            ),
            "esms": ("Identify risks", "Implement controls", "Monitor and improve"),
            "bess_safety": ("Prevent", "Detect / isolate", "Respond / recover"),
        }[name]
        body = ""
        for i, step in enumerate(steps):
            x = 25 + i * 235
            body += (
                f'<rect x="{x}" y="115" width="200" height="95" rx="10" fill="#e0efed" stroke="#40878b"/>'
                + _text(x + 100, 165, step, size=14)
            )
            if i < 2:
                body += f'<path d="M{x + 200} 162H{x + 235}l-9 -6m9 6l-9 6" stroke="#40878b" fill="none"/>'
        if name == "shared_infrastructure":
            body += (
                _text(125, 245, "Wind SPV B also connects")
                + '<path d="M125 225V215H360V210" fill="none" stroke="#40878b"/>'
            )
    body += _text(
        360, 342, "Illustrative only — not to scale or engineering-approved", size=13
    )
    return _svg(body, title), title


def _chart_data(
    context: ReportContext, name: Chart
) -> tuple[tuple[tuple[str, float], ...], str, str, str, str]:
    finance = context.finance
    if finance is None:
        raise VisualAugmentationError("canonical finance report block unavailable")
    raw: tuple[tuple[str, float | None], ...]
    if name == "net_aep":
        raw = (
            ("P50", finance.aep.net_p50_gwh),
            ("P75", finance.aep.net_p75_gwh),
            ("P90", finance.aep.net_p90_gwh),
        )
        title, unit, basis, field = (
            "Net AEP exceedance cases",
            "GWh",
            "Annual production estimates; not additive",
            "finance.aep.net_p50_gwh/net_p75_gwh/net_p90_gwh",
        )
    elif name == "project_equity_irr":
        raw = (
            ("Project IRR", finance.kpis.project_irr),
            ("Equity IRR", finance.kpis.equity_irr),
        )
        notes = ["Distinct project and equity cash-flow bases; not averaged"]
        if finance.kpis.project_irr_status:
            notes.append(f"Project IRR status: {finance.kpis.project_irr_status}")
        equity_caveat = context.equity_irr_caveat or finance.kpis.equity_irr_caveat
        if equity_caveat:
            notes.append(f"Equity IRR caveat: {equity_caveat}")
        title, unit, basis, field = (
            "Project and equity IRR",
            "ratio",
            "; ".join(notes),
            "finance.kpis.project_irr/equity_irr",
        )
    else:
        schedule = finance.debt.schedule
        years = [row.year for row in schedule]
        if years != sorted(set(years)):
            raise VisualAugmentationError("DSCR chronology ambiguous")
        excluded_phases: list[str] = []
        active_rows = []
        for row in schedule:
            is_non_debt_phase = row.phase in {"construction", "post_operating"}
            is_no_service_none = row.dscr is None and row.debt_service_usd in (
                None,
                0.0,
            )
            if is_non_debt_phase or is_no_service_none:
                excluded_phases.append(row.phase or "non_debt_service")
                continue
            active_rows.append(row)
        raw = tuple(
            (
                (
                    f"OpY {row.operating_year}"
                    if row.operating_year is not None
                    else str(row.year)
                ),
                row.dscr,
            )
            for row in active_rows
        )
        basis = "Per-period schedule; not fold-corrected covenant minimum"
        if excluded_phases:
            basis += (
                f"; excluded {len(excluded_phases)} non-debt-service row(s) "
                f"({', '.join(sorted(set(excluded_phases)))})"
            )
        title, unit, field = (
            "Published debt schedule DSCR profile",
            "x",
            "finance.debt.schedule.year/dscr",
        )
    if (
        not raw
        or len(raw) > 40
        or any(v is None or isinstance(v, bool) or not math.isfinite(v) for _, v in raw)
    ):
        raise VisualAugmentationError(
            "chart source missing, non-finite or too large; no zero substitution"
        )
    values = tuple((label, float(v)) for label, v in raw if v is not None)
    if any(abs(v) > 1e15 for _, v in values):
        raise VisualAugmentationError("chart value exceeds supported display range")
    return values, title, unit, basis, field


def _chart_svg(
    name: Chart, values: tuple[tuple[str, float], ...], title: str, unit: str
) -> bytes:
    low = min(0.0, *(v for _, v in values))
    high = max(0.0, *(v for _, v in values))
    span = high - low or 1.0

    def y(v: float) -> float:
        return 280 - (v - low) / span * 205

    body = '<path d="M85 75V280H695" stroke="#23374a" fill="none"/>'
    body += f'<path d="M85 {y(0):.2f}H695" stroke="#a4adb3"/>'
    body += _text(360, 30, title, size=20) + _text(42, 63, unit)
    for i in range(5):
        value = low + span * i / 4
        yy = y(value)
        body += f'<path d="M85 {yy:.2f}H695" stroke="#dce3e7"/>'
        body += _text(79, yy + 5, f"{value:.4g}", size=12, anchor="end")
    width = 600 / len(values)
    points: list[str] = []
    for i, (label, value) in enumerate(values):
        x = 90 + width * (i + 0.5)
        yy = y(value)
        if name == "annual_dscr":
            points.append(f"{x:.2f},{yy:.2f}")
            body += f'<circle cx="{x:.2f}" cy="{yy:.2f}" r="3" fill="#40878b"/>'
        else:
            body += f'<rect x="{x - width * 0.28:.2f}" y="{min(yy, y(0)):.2f}" width="{width * 0.56:.2f}" height="{abs(yy - y(0)):.2f}" fill="#40878b"/>'
            body += _text(x, yy - 8 if value >= 0 else yy + 16, f"{value:.4g}", size=12)
        if (
            len(values) <= 12
            or i % math.ceil(len(values) / 12) == 0
            or i == len(values) - 1
        ):
            body += _text(x, 302, label, size=11)
    if points:
        body += f'<polyline points="{" ".join(points)}" fill="none" stroke="#40878b" stroke-width="2"/>'
    return _svg(body, title)


def anchor(slot: str) -> str:
    """A canonical renderer's explicit visual insertion marker."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", slot):
        raise VisualAugmentationError("invalid visual anchor")
    return f"<!--VIS-01:{slot}-->"


def _markup(figure: Figure, payload: bytes) -> str:
    encoded = base64.b64encode(payload).decode("ascii")
    return (
        f'<figure id="{html.escape(figure.figure_id)}" class="vis01-figure">'
        f'<img width="600" src="data:{figure.mime};base64,{encoded}" alt="{html.escape(figure.alt_text, quote=True)}"/>'
        f"<figcaption>{html.escape(figure.figure_id)} — {html.escape(figure.caption)}</figcaption>"
        "</figure>"
    )


def _load(
    settings: VisualSettings,
) -> tuple[Path, VisualPolicy, tuple[SourceAsset, ...]]:
    if not settings.root or not settings.policy_path or not settings.policy_sha256:
        raise VisualAugmentationError("visual policy reference unavailable")
    try:
        root = Path(settings.root).resolve(strict=True)
        if not root.is_dir():
            raise VisualAugmentationError("visual root must be a directory")
        policy = VisualPolicy.model_validate_json(
            read_verified(
                root,
                FileRef(path=settings.policy_path, sha256=settings.policy_sha256),
                MAX_POLICY_BYTES,
            )
        )
        assets: list[SourceAsset] = []
        for ref in policy.catalogues:
            assets.extend(
                Catalogue.model_validate_json(
                    read_verified(root, ref, MAX_POLICY_BYTES)
                ).assets
            )
        ids = [a.visual_id for a in assets]
        if len(assets) > 4096 or len(ids) != len(set(ids)):
            raise VisualAugmentationError("catalogue candidate limit or duplicate IDs")
        return root, policy, tuple(assets)
    except (OSError, ValidationError) as exc:
        raise VisualAugmentationError("invalid visual policy or catalogue") from exc


def _is_trusted_os_symlink_ancestor(ancestor: Path) -> bool:
    if sys.platform != "darwin":  # pragma: no cover - host OS platform branch
        return False
    resolved = ancestor.resolve(strict=False)
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    home = Path.home()
    return ancestor.parent in (home, home.resolve()) and resolved.is_relative_to(
        Path("/Volumes")
    )


def _verify_visual_output_root_no_symlinks(output_root: Path, root: Path) -> None:
    if output_root.is_symlink() or root.is_symlink():
        raise VisualAugmentationError("visual output root symlink refused")
    ancestor = output_root.parent
    while ancestor != ancestor.parent:
        if ancestor.is_symlink() and not _is_trusted_os_symlink_ancestor(ancestor):
            raise VisualAugmentationError("visual output root symlink refused")
        ancestor = ancestor.parent


def _persist(
    output_root: Path, manifest: VisualManifest, payloads: Mapping[str, bytes]
) -> Path:
    root = output_root / "visuals"
    _verify_visual_output_root_no_symlinks(output_root, root)
    root.mkdir(parents=True, exist_ok=True)
    dest = root / manifest.assembly_id
    data = canonical_json(manifest.model_dump(mode="json"))
    if dest.exists():
        if (
            dest.is_symlink()
            or (dest / "manifest.json").is_symlink()
            or (dest / "manifest.json").read_bytes() != data
        ):
            raise VisualAugmentationError("existing visual assembly is not identical")
        for name, payload in payloads.items():
            candidate = dest / name
            if candidate.is_symlink() or candidate.read_bytes() != payload:
                raise VisualAugmentationError("existing visual asset differs")
        return dest / "manifest.json"
    with tempfile.TemporaryDirectory(dir=root) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        for name, payload in payloads.items():
            (staging / name).write_bytes(payload)
        (staging / "manifest.json").write_bytes(data)
        staging.rename(dest)
    return dest / "manifest.json"


def augment_documents(
    documents: Mapping[str, str],
    context: ReportContext,
    settings: VisualSettings,
    output_root: Path,
    *,
    run_manifest: Mapping[str, Any],
) -> VisualBundle:
    """Select, generate and place visuals across supplied canonical report documents.

    Only the caller's actual documents and exact context are used. No model run, external
    fetch, or inferred source admission occurs. The caller retains report-object review.
    """
    root, policy, assets = _load(settings)
    if not settings.policy_sha256:
        raise VisualAugmentationError("policy digest unavailable")
    if (
        dict(context.manifest) != dict(run_manifest)
        or run_manifest.get("config_sha256") != policy.config_sha256
        or context.scenario_variant != policy.scenario_variant
    ):
        raise VisualAugmentationError(
            "visual policy, report context and run manifest disagree"
        )
    identity = tuple(
        run_manifest.get(k) for k in ("generated_at", "engine_version", "git_sha")
    )
    if any(not isinstance(x, str) or not x.strip() or x == "unknown" for x in identity):
        raise VisualAugmentationError("incomplete originating run identity")
    computed_at, version, git_sha = (str(x) for x in identity)
    run_sha = sha(canonical_json(dict(run_manifest)))
    input_digests = tuple(
        (k, sha(v.encode("utf-8"))) for k, v in sorted(documents.items())
    )
    updated = dict(documents)
    figures: list[Figure] = []
    decisions: list[Decision] = []
    payloads: dict[str, bytes] = {}
    seen_messages: dict[str, Figure] = {}
    for req in policy.requests:

        def record(
            candidate_id: str,
            status: Literal[
                "selected", "omitted", "blocked", "failed", "not_applicable"
            ],
            reason: str,
            figure: Figure | None = None,
            request: VisualRequest = req,
        ) -> None:
            decisions.append(
                Decision(
                    document_id=request.document_id,
                    section_id=request.section_id,
                    volume=request.volume,
                    candidate_id=candidate_id,
                    status=status,
                    reason=reason,
                    figure_id=figure.figure_id if figure else None,
                    asset_sha256=figure.asset_sha256 if figure else None,
                )
            )

        marker = anchor(req.slot)
        document = updated.get(req.document_id)
        if document is None or document.count(marker) == 0:
            record(req.slot, "not_applicable", "document or anchor not emitted")
            if req.required:
                raise VisualAugmentationError(
                    "required visual document or anchor absent"
                )
            continue
        if document.count(marker) != 1:
            raise VisualAugmentationError("ambiguous visual placement marker")
        blocks: list[str] = []
        candidates = sorted(
            (a for a in assets if set(a.tags) & set(req.tags)),
            key=lambda a: (-a.priority, a.visual_id),
        )
        jobs: list[tuple[str, SourceAsset | Chart | Diagram, str]] = [
            (a.visual_id, a, "source") for a in candidates
        ]
        jobs.extend((f"chart-{c}", c, "chart") for c in req.charts)
        jobs.extend((f"diagram-{d}", d, "diagram") for d in req.diagrams)
        for candidate_id, candidate, category in jobs:
            if len(blocks) >= req.max_figures:
                record(candidate_id, "omitted", "section visual budget")
                continue
            try:
                chart_values: tuple[tuple[str, float], ...] = ()
                unit = basis = field = method = input_asset_sha = crop_description = (
                    None
                )
                applicability: str
                rights: str
                if isinstance(candidate, SourceAsset):
                    reason = _asset_reason(candidate, policy)
                    if reason:
                        record(candidate_id, "blocked", reason)
                        continue
                    read_verified(root, candidate.original)
                    data = _png(read_verified(root, candidate.asset))
                    source_id, source_version, locator = (
                        candidate.source_id,
                        candidate.source_version,
                        candidate.locator,
                    )
                    crop_description = candidate.crop_description
                    source_sha, input_asset_sha = (
                        candidate.original.sha256,
                        candidate.asset.sha256,
                    )
                    kind: Kind = candidate.kind
                    mime: Literal["image/png", "image/svg+xml"] = "image/png"
                    applicability, confidentiality, rights, review = (
                        candidate.applicability,
                        candidate.confidentiality,
                        candidate.rights,
                        "exact admitted source asset reviewed; rendered derivative pending QA",
                    )
                    title, alt = candidate.title, candidate.alt_text
                    qualifier = {
                        "current": "Current configuration",
                        "historical_reference": "HISTORICAL REFERENCE ONLY",
                        "illustrative": "ILLUSTRATIVE ONLY",
                    }[applicability]
                    caption = f"{title}. {qualifier}. Source: {source_id}, {source_version}, {locator}."
                elif category == "chart":
                    chart = cast(Chart, candidate)
                    if chart not in ("net_aep", "annual_dscr", "project_equity_irr"):
                        raise VisualAugmentationError("unsupported chart")
                    chart_values, title, unit, basis, field = _chart_data(
                        context, chart
                    )
                    data = _chart_svg(chart, chart_values, title, unit)
                    source_id, source_version, locator = (
                        "canonical-report-context",
                        version,
                        field,
                    )
                    source_sha = sha(
                        canonical_json(
                            {
                                "run": run_sha,
                                "field": field,
                                "unit": unit,
                                "basis": basis,
                                "values": chart_values,
                            }
                        )
                    )
                    kind, mime = "model_derived_chart", "image/svg+xml"
                    applicability, confidentiality, rights, review = (
                        "same-run",
                        policy.audience,
                        "generated from supplied report",
                        "generated; independent chart/report QA pending",
                    )
                    method = "deterministic-svg-chart-v1"
                    alt = (
                        title
                        + "; "
                        + "; ".join(
                            f"{label}: {value} {unit}" for label, value in chart_values
                        )
                    )
                    if chart == "project_equity_irr":
                        alt = f"{alt}; {basis}"
                    caption = f"{title} ({unit}). {basis}. Declared scope: {policy.scope}. Grade: {context.report_grade or 'not declared'}. Source: canonical report run {run_sha[:12]}."
                else:
                    diagram = cast(Diagram, candidate)
                    if diagram not in (
                        "hub_height",
                        "wake",
                        "shadow_flicker",
                        "shared_infrastructure",
                        "esms",
                        "bess_safety",
                    ):
                        raise VisualAugmentationError("unsupported diagram")
                    data, title = _diagram(diagram)
                    source_id, source_version, locator = (
                        "original-concept-graphic",
                        "1.0",
                        str(diagram),
                    )
                    source_sha = sha(
                        canonical_json(
                            {
                                "method": "deterministic-svg-diagram-v1",
                                "concept": diagram,
                            }
                        )
                    )
                    kind, mime = "generated_explanatory_graphic", "image/svg+xml"
                    applicability, confidentiality, rights, review = (
                        "illustrative_only",
                        policy.audience,
                        "original generated schematic",
                        "generated; report QA pending",
                    )
                    method = "deterministic-svg-diagram-v1"
                    alt = title + ". Conceptual illustration, not to scale."
                    caption = f"{title}. ILLUSTRATIVE ONLY — not to scale, not an issued engineering drawing."
                digest = sha(data)
                message = digest if category == "source" else source_sha
                if message in seen_messages:
                    prior = seen_messages[message]
                    record(
                        candidate_id,
                        "omitted",
                        "duplicate visual; cross-reference existing figure",
                        prior,
                    )
                    blocks.append(
                        f"<p>See {html.escape(prior.figure_id)} in {html.escape(prior.document_id)}.</p>"
                    )
                    continue
                figure_id = f"VIS-{len(figures) + 1:03d}"
                name = figure_id + (".png" if mime == "image/png" else ".svg")
                f = Figure(
                    figure_id=figure_id,
                    candidate_id=candidate_id,
                    document_id=req.document_id,
                    section_id=req.section_id,
                    volume=req.volume,
                    slot=req.slot,
                    kind=kind,
                    caption=caption,
                    alt_text=alt,
                    source_id=source_id,
                    source_version=source_version,
                    locator=locator,
                    source_sha256=source_sha,
                    asset_sha256=digest,
                    input_asset_sha256=input_asset_sha,
                    source_applicability=applicability,
                    confidentiality=confidentiality,
                    rights=rights,
                    review=review,
                    asset_name=name,
                    mime=mime,
                    chart_values=chart_values,
                    chart_unit=unit,
                    chart_basis=basis,
                    chart_field=field,
                    generation_method=method,
                    crop_description=crop_description,
                )
                figures.append(f)
                seen_messages[message] = f
                payloads[name] = data
                blocks.append(_markup(f, data))
                record(
                    candidate_id,
                    "selected",
                    "admissible relevant visual; report QA pending",
                    f,
                )
            except VisualAugmentationError as exc:
                record(candidate_id, "failed", str(exc))
        if not blocks:
            record(req.slot, "omitted", "no eligible visual")
            if req.required:
                raise VisualAugmentationError("required section has no eligible visual")
        updated[req.document_id] = document.replace(marker, "".join(blocks), 1)
    for key, document in updated.items():
        updated[key] = re.sub(r"<!--VIS-01:[A-Za-z0-9_.-]+-->", "", document)
    output_digests = tuple(
        (k, sha(v.encode("utf-8"))) for k, v in sorted(updated.items())
    )
    assembly_id = sha(
        canonical_json(
            {
                "run": run_sha,
                "policy": settings.policy_sha256,
                "input_documents": input_digests,
                "documents": output_digests,
                "figures": [f.model_dump(mode="json") for f in figures],
                "decisions": [d.model_dump(mode="json") for d in decisions],
            }
        )
    )
    manifest = VisualManifest(
        policy_id=policy.policy_id,
        policy_sha256=settings.policy_sha256,
        config_sha256=policy.config_sha256,
        run_manifest_sha256=run_sha,
        computed_at=computed_at,
        engine_version=version,
        git_sha=git_sha,
        scenario_variant=policy.scenario_variant,
        scope=policy.scope,
        audience=policy.audience,
        report_grade=context.report_grade or "not_declared",
        assembly_id=assembly_id,
        input_document_sha256=input_digests,
        output_document_sha256=output_digests,
        figures=tuple(figures),
        decisions=tuple(decisions),
    )
    return VisualBundle(updated, manifest, _persist(output_root, manifest, payloads))
