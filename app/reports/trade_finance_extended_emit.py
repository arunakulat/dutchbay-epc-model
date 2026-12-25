"""Companion JSON, workbook and DBPL extension for #2060.

Kept opt-in, without mutating existing canonical emit-all dispatch.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

import yaml
from jinja2 import Environment, FileSystemLoader

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.reproducible_workbook import (
    freeze_workbook_reproducible,
    normalize_xlsx_reproducible,
)
from analytics.run_identity import HOLD_UNION
from analytics.run_manifest import git_sha
from analytics.scenario_loader import load_scenario_config
from analytics.trade_finance_postcod import replay
from app.reports.dbpl.print_core import render_dbpl_pdf
from app.reports.trade_finance_annexure import equipment_text, scenario_to_assess
from finance.trade_finance import (
    MAX_SYNTHETIC_QUOTE_BYTES,
    _parse_strict_iso_date,
    _reject_nonfinite,
    _strict_json_object,
    evaluate_synthetic_quote,
    parse_synthetic_quote_bytes,
)
from finance.trade_finance_extended import (
    RiskSpec,
    commercial_evidence_status,
    instrument_cases,
    joint_population,
    joint_structure_population,
    summarize,
)
from finance.trade_finance_procurement import (
    back_to_back_amounts,
    equipment_line,
    funded_credit_amounts,
    size_placeholder,
)
from finance.trade_finance_structures import from_security, funded_credit

NOTICE = (
    "OWNER_AUTHORIZED_SYNTHETIC; NO commercial, lender, covenant or Board reliance. "
    f"{', '.join(HOLD_UNION)} HOLD unchanged. Annual fixed-senior replay, no legal tax "
    "determination or new lender commitment."
)
_EXPECTED_CFG_KEYS = frozenset(
    {
        "quote",
        "as_of",
        "wbs_key",
        "shipment_pct_of_line",
        "vendor_rate_pct",
        "vendor_days",
        "back_to_back",
        "funded_credit",
        "tax_policy",
        "risk",
        "trials",
        "seed",
    }
)


_MAX_INPUT_BYTES: int = 16 * 1024 * 1024
_READ_CHUNK_BYTES: int = 65536  # arch01: POSIX os.read chunk buffer size
_EXPECTED_REGISTRY_KEYS = frozenset(
    {
        "as_of",
        "status",
        "transaction_eligibility_verified",
        "authenticated_quotation",
        "providers",
        "issuing_bank",
        "confirming_bank",
        "quotation",
        "required_documents",
    }
)


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that refuses duplicate or unhashable mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            if key in mapping:
                raise ValueError(f"duplicate YAML key: {key!r}")
        except TypeError as exc:
            raise ValueError(f"unhashable YAML key: {key!r}") from exc
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_regular_bytes(
    path: Path, *, max_bytes: int = _MAX_INPUT_BYTES, label: str = "input"
) -> bytes:
    """Read a regular non-symlink file once via a single O_NOFOLLOW|O_NONBLOCK fd."""
    if not isinstance(path, Path):
        raise ValueError(f"{label} path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"{label} exceeds {max_bytes} byte limit")
        chunks = bytearray()
        while len(chunks) <= max_bytes:
            part = os.read(fd, min(_READ_CHUNK_BYTES, max_bytes + 1 - len(chunks)))
            if not part:
                break
            chunks.extend(part)
        if len(chunks) > max_bytes:
            raise ValueError(f"{label} exceeds {max_bytes} byte limit")
        return bytes(chunks)
    except OSError as exc:
        raise ValueError(f"cannot read regular non-symlink {label}: {path}") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _validate_provider_registry(registry: Any) -> None:
    if not isinstance(registry, Mapping) or set(registry) != _EXPECTED_REGISTRY_KEYS:
        raise ValueError("unexpected provider registry fields")
    if (
        registry["status"] != "PUBLIC_CAPABILITY_ONLY"
        or registry["transaction_eligibility_verified"] is not False
        or registry["authenticated_quotation"] is not False
    ):
        raise ValueError("extension admits public capabilities only")


def _contained_regular_file(repo_root: Path, rel_path: str, label: str) -> Path:
    if type(rel_path) is not str or not rel_path.strip():
        raise ValueError(f"{label} must be a non-empty string")
    root = repo_root.resolve()
    raw = Path(rel_path)
    if raw.is_absolute():
        raise ValueError(f"{label} must be relative to repo_root")
    current = root
    for segment in raw.parts:
        current = current / segment
        if current.is_symlink():
            raise ValueError(f"{label} must not traverse a symlink")
    resolved = current.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"{label} escapes repo_root")
    if not resolved.is_file():
        raise ValueError(f"{label} not found: {rel_path}")
    return resolved


def compute_extension(
    path: Path, *, repo_root: Path, scenario: str | None = None
) -> dict[str, Any]:
    """Compute the opt-in #2060 post-COD replay and joint-risk payload.

    ``scenario`` names the scenario file, unless the settings file does. The placeholder
    amounts follow that scenario's own equipment cost (#2698).
    """
    cfg_raw = _read_regular_bytes(path, label="extension config")
    cfg = yaml.load(  # noqa: S506  # nosec B506
        cfg_raw.decode("utf-8"), Loader=_UniqueKeySafeLoader
    )
    named = cfg.pop("scenario", None) if isinstance(cfg, dict) else None
    if not isinstance(cfg, Mapping) or set(cfg) != _EXPECTED_CFG_KEYS:
        raise ValueError("unexpected extension config fields")
    as_of_raw = cfg["as_of"]
    if type(as_of_raw) is not str:
        raise ValueError("as_of must be a strict YYYY-MM-DD string")
    as_of_date = _parse_strict_iso_date(as_of_raw, "as_of")
    for str_key in ("quote", "wbs_key"):
        if type(cfg[str_key]) is not str:
            raise ValueError(f"{str_key} must be a string")
    scenario_file = scenario_to_assess(scenario, named)
    quote_path = _contained_regular_file(repo_root, cfg["quote"], "quote")
    quote_raw = _read_regular_bytes(
        quote_path, max_bytes=MAX_SYNTHETIC_QUOTE_BYTES, label="quote"
    )
    placeholder = parse_synthetic_quote_bytes(quote_raw)
    scenario_path = _contained_regular_file(repo_root, scenario_file, "scenario")
    scenario_raw = _read_regular_bytes(scenario_path, label="scenario")
    scenario_cfg = load_scenario_config(scenario_path, verified_bytes=scenario_raw)
    result: Any = evaluate_with_overrides(
        raw_config=scenario_cfg, return_full_result=True
    )
    line = equipment_line(result["scenario_result"]["config"], cfg["wbs_key"])
    quote = size_placeholder(placeholder, line, cfg["shipment_pct_of_line"])
    shipment = quote.terms.principal_usd
    amounts = {
        "back_to_back_lc": back_to_back_amounts(cfg["back_to_back"], shipment),
        "funded_credit": funded_credit_amounts(cfg["funded_credit"], shipment),
    }
    screen = evaluate_synthetic_quote(quote, as_of=as_of_date)
    base = from_security(screen)
    funded = funded_credit(base, **amounts["funded_credit"])
    post = replay(result, funded, wbs_key=cfg["wbs_key"], **cfg["tax_policy"])
    spec = RiskSpec(**cfg["risk"])
    cases = instrument_cases(
        quote.terms,
        vendor_rate_pct=cfg["vendor_rate_pct"],
        vendor_days=cfg["vendor_days"],
    )
    populations = {
        t.instrument.value: joint_population(
            t, spec, trials=cfg["trials"], seed=cfg["seed"]
        )
        for t in cases
    }
    for name, params in amounts.items():
        populations[name] = joint_structure_population(
            quote.terms,
            spec,
            trials=cfg["trials"],
            seed=cfg["seed"],
            structure_name=name,
            params=params,
        )
    registry_path = _contained_regular_file(
        repo_root, "conf/trade_finance_provider_evidence_2060.json", "registry"
    )
    registry_raw = _read_regular_bytes(registry_path, label="registry")
    registry = json.loads(
        registry_raw.decode("utf-8"),
        object_pairs_hook=_strict_json_object,
        parse_constant=_reject_nonfinite,
    )
    _validate_provider_registry(registry)
    return {
        "schema": "dutchbay.trade_finance_extension.v1",
        "notice": NOTICE,
        "quote_id": quote.quote_id,
        "as_of": cfg["as_of"],
        "git_sha": git_sha(),
        "config_sha256": _sha_bytes(cfg_raw),
        "quote_sha256": _sha_bytes(quote_raw),
        "scenario_sha256": _sha_bytes(scenario_raw),
        "registry_sha256": _sha_bytes(registry_raw),
        "settings": dict(cfg),
        "scenario": scenario_file,
        "equipment_line": asdict(line),
        "shipment_usd": shipment,
        "amounts": amounts,
        "commercial_evidence": commercial_evidence_status(),
        "provider_registry": registry,
        "postcod": post,
        "risk": {
            "distribution": "bounded common-factor uniform shocks, not calibrated; one shared cohort across instruments",
            "requested_per_instrument": cfg["trials"],
            "requested_total": cfg["trials"] * len(populations),
            "effective_total": sum(len(p) for p in populations.values()),
            "summary": {name: summarize(p) for name, p in populations.items()},
            "population": {
                name: [asdict(x) for x in p] for name, p in populations.items()
            },
        },
    }


def emit_extension(data: Mapping[str, Any], output_dir: Path) -> dict[str, str]:
    """Emit reproducible JSON, XLSX, and DBPL PDF extension artifacts into a new dir."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    if (
        data["commercial_evidence"]["execution_eligible"] is not False
        or data["commercial_evidence"]["authenticated_bank_evidence"] is not False
    ):
        raise ValueError("extension cannot emit commercial admission")
    _validate_provider_registry(data["provider_registry"])
    output_dir.mkdir(parents=True, exist_ok=False)
    j = output_dir / "trade_finance_extension.json"
    j_bytes = (
        json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")
    j.write_bytes(j_bytes)
    j_sha = _sha_bytes(j_bytes)
    p = data["postcod"]
    risk = data["risk"]
    wb = freeze_workbook_reproducible(Workbook())
    control = wb.active
    assert control is not None
    control.title = "Control"
    for row in (
        ("Field", "Value"),
        ("Notice", data["notice"]),
        ("Scenario", data["scenario"]),
        ("Equipment cost", equipment_text(data)),
        ("Candidate", data["git_sha"]),
        ("JSON SHA-256", j_sha),
        ("Senior schedule", p["senior_schedule_sha256"]),
        ("Combined coverage", p["minimum_annual_combined_coverage"]),
        ("Canonical min DSCR", p["canonical_min_dscr"]),
        ("Project NPV", p["project_npv_usd"]),
        ("Equity NPV", p["equity_npv_usd"]),
        ("Risk population", risk["effective_total"]),
        ("Actual bank eligibility", False),
    ):
        control.append(row)
    for limit in p["limitations"]:
        control.append(["Limit", limit])

    def records(title: str, values: list[dict[str, Any]]) -> None:
        if not values:
            raise ValueError(f"empty table records for {title}")
        ws = wb.create_sheet(title)
        keys = list(values[0])
        ws.append(keys)
        for x in values:
            ws.append([x[k] for k in keys])

    records("Operating replay", p["operating_rows"])
    records("Trade payments", p["payments"])
    records("Equity waterfall", p["equity_distributions"])
    records(
        "Risk summary", [{"instrument": k, **v} for k, v in risk["summary"].items()]
    )
    records(
        "Joint population",
        [{"instrument": k, **v} for k, pop in risk["population"].items() for v in pop],
    )
    records("Providers", data["provider_registry"]["providers"])
    for ws in wb.worksheets:
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="244361")
        for i in range(1, ws.max_column + 1):
            ws.column_dimensions[get_column_letter(i)].width = 30 if i == 1 else 24
    control.column_dimensions["B"].width = 100
    x = output_dir / "trade_finance_extension.xlsx"
    wb.save(x)
    normalize_xlsx_reproducible(x)
    x_sha = _sha_bytes(x.read_bytes())

    def fmt_amount(v: float) -> str:
        return f"{v:,.0f}"

    sections = [
        {
            "heading": "Post-COD financing and canonical tax replay",
            "intro": (
                "Explicit synthetic accounting assumptions: capitalize eligible security and funding fees as configured. "
                "The canonical tax engine replays project, sizing and equity bases; original senior obligations remain frozen. "
                "Combined senior and trade-credit debt service (with DSCR recomputed) drives the modeled Year 1 DSRA target "
                "(reserve_required_usd), DSRA draws, and senior equity lock-up test (covenant_locked), affecting Year 1/Year 2 "
                "equity distributions, equity_irr, and equity_npv_usd."
            ),
            "table": {
                "columns": ["Metric", "Value"],
                "rows": [
                    {"cells": [k, v]}
                    for k, v in [
                        ("Canonical minimum DSCR", f"{p['canonical_min_dscr']:.3f}x"),
                        (
                            "Combined annual minimum coverage",
                            f"{p['minimum_annual_combined_coverage']:.3f}x",
                        ),
                        (
                            "Capitalized project fees USD",
                            fmt_amount(p["capitalized_project_fee_usd"]),
                        ),
                        (
                            "Capitalized equity fees USD",
                            fmt_amount(p["capitalized_equity_fee_usd"]),
                        ),
                        ("Project NPV USD", fmt_amount(p["project_npv_usd"])),
                        ("Equity NPV USD", fmt_amount(p["equity_npv_usd"])),
                        (
                            "Equity IRR",
                            (
                                "Undefined"
                                if p["equity_irr"] is None
                                else f"{p['equity_irr']:.3%}"
                            ),
                        ),
                    ]
                ],
            },
            "points": p["limitations"],
        },
        {
            "heading": "Joint instrument risk population",
            "intro": risk["distribution"]
            + f"; {risk['effective_total']} trials. Common illustrative fees do not establish actual provider pricing.",
            "table": {
                "columns": [
                    "Instrument",
                    "Trials",
                    "USD P50 cost",
                    "LKR P90 peak cash",
                ],
                "rows": [
                    {
                        "cells": [
                            name,
                            str(v["effective"]),
                            fmt_amount(v["cost_usd_p50"]),
                            fmt_amount(v["peak_cash_lkr_p90"]),
                        ]
                    }
                    for name, v in risk["summary"].items()
                ],
            },
        },
        {
            "heading": "Commercial evidence gate",
            "intro": "Public program and platform capabilities only. No identified bank pair or transaction-specific authenticated quotation.",
            "points": [
                f"{v['name']}: {v['role']}"
                for v in data["provider_registry"]["providers"]
            ]
            + data["commercial_evidence"]["required"],
        },
    ]
    doc = {
        "title": "Trade finance — post-COD and joint-risk extension",
        "language": "en",
        "banner": "DUTCHBAY | ENGINEERING SCREENING",
        "document_id": data["quote_id"],
        "version": "Draft",
        "issue_date": data["as_of"],
        "status": "For technical review only",
        "headline_caveat": NOTICE,
        "section_caveat": "Synthetic only; no lender reliance or HOLD exit.",
        "control": [
            ("Scenario", data["scenario"]),
            ("Equipment cost", equipment_text(data)),
            ("Engine commit", data["git_sha"]),
            ("JSON SHA-256", j_sha),
            ("Senior schedule", p["senior_schedule_sha256"]),
        ],
        "revisions": [
            {
                "rev": "0",
                "date": data["as_of"],
                "status": "Draft for R2",
                "prepared": "Automated screening draft",
                "checked": "Pending",
                "reviewed": "Pending",
                "approved": "Not approved",
            }
        ],
        "first_section_number": 1,
        "sections": sections,
    }
    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent / "dbpl/templates"),
        autoescape=True,
    )
    pdf = render_dbpl_pdf(
        env.get_template("dbpl_base.html.j2").render(doc=doc),
        extra_css="h2.dbpl-section:nth-of-type(2), h2.dbpl-section:nth-of-type(3), h2.dbpl-section:nth-of-type(4) { break-before: page; }",
    )
    f = output_dir / "trade_finance_extension_dbpl.pdf"
    f.write_bytes(pdf.pdf)
    return {
        "json_sha256": j_sha,
        "xlsx_sha256": x_sha,
        "pdf_sha256": _sha_bytes(pdf.pdf),
    }
