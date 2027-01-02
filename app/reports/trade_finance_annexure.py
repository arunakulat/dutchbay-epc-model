"""Opt-in trade-finance comparison and reproducible presentation outputs (#2060)."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import stat
from dataclasses import asdict
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any, Mapping

from jinja2 import Environment, FileSystemLoader

from analytics.loader.unique_keys import load_unique_json, load_unique_yaml
from analytics.reproducible_workbook import (
    freeze_workbook_reproducible,
    normalize_xlsx_reproducible,
)
from analytics.run_identity import HOLD_UNION
from analytics.trade_finance_assessment import assess, shipment_reference, simulate
from app.reports.dbpl.print_core import render_dbpl_pdf
from finance.trade_finance import load_synthetic_quote
from finance.trade_finance_procurement import (
    BACK_TO_BACK_SETTINGS,
    FUNDED_CREDIT_SETTINGS,
    back_to_back_amounts,
    equipment_line,
    funded_credit_amounts,
    size_placeholder,
)
from finance.trade_finance_quotations import (
    ASSUMED_TERMS,
    answers_from_record,
    resolve_quotations,
)
from finance.trade_finance_structures import (
    Structure,
    back_to_back,
    from_security,
    funded_credit,
)

NOTICE = (
    "OWNER_AUTHORIZED_SYNTHETIC — screening only; no authenticated bank offer. "
    "Fixed senior debt, construction-only trade settlement, unchanged operating tax and "
    f"depreciation. Not for lender, covenant, IC or Board reliance; {', '.join(HOLD_UNION)} HOLD unchanged."
)
SYNTHETIC = "OWNER_AUTHORIZED_SYNTHETIC"
#: At least one category uses a supplied quotation. The exchange rates, the other
#: structures and the stress ranges are still synthetic.
MIXED = "SUPPLIED_AND_SYNTHETIC"
MIXED_NOTICE = NOTICE.replace(
    "OWNER_AUTHORIZED_SYNTHETIC — screening only; no authenticated bank offer. ",
    "SUPPLIED_AND_SYNTHETIC — screening only; mixes supplied bank quotations that nobody "
    "has authenticated with synthetic terms. The bank quotations table shows which is which. ",
)


_MAX_INPUT_BYTES: int = 16 * 1024 * 1024  # arch01: trade-finance input file byte cap
_MAX_ARTIFACT_BYTES: int = (
    512 * 1024 * 1024
)  # arch01: emitted binary PDF/XLSX/JSON artifact streaming hash byte cap
_READ_CHUNK_BYTES: int = 65536  # arch01: POSIX os.read chunk buffer size
_DEFAULT_PREPARED_BY: str = "DutchBay EPC Model (automated)"
_ALLOWED_OPTIONAL_CFG_KEYS: frozenset[str] = frozenset(
    {"intake_record", "scenario", "prepared"}
)


def _is_bool_scalar(value: Any) -> bool:
    return isinstance(value, bool) or type(value).__name__ in ("bool", "bool_")


def _read_regular_file_bytes(
    path: Path, *, max_bytes: int = _MAX_INPUT_BYTES, label: str = "input"
) -> bytes:
    """Read a regular non-symlink file once via an O_NOFOLLOW|O_NONBLOCK fd."""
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


def _resolve_repo_contained_path(
    repo_root: Path,
    raw_path: Any,
    *,
    label: str,
    allow_external_regular_file: bool = False,
) -> Path:
    """Resolve ``raw_path`` safely within ``repo_root``, rejecting traversal and symlinks."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"{label} must be a non-empty file path string")
    if "\x00" in raw_path or "://" in raw_path or "\\" in raw_path:
        raise ValueError(f"unsafe {label} path: {raw_path!r}")
    root_resolved = repo_root.resolve(strict=True)
    candidate = Path(raw_path)
    if ".." in candidate.parts:
        raise ValueError(f"parent traversal refused in {label}: {raw_path!r}")
    if candidate.is_absolute():
        if candidate.is_symlink():
            raise ValueError(f"symlink refused in {label}: {raw_path!r}")
        for root_candidate in (repo_root, root_resolved):
            if candidate.is_relative_to(root_candidate):
                rel_unres = candidate.relative_to(root_candidate)
                cursor = root_resolved
                for part in rel_unres.parts:
                    cursor = cursor / part
                    if cursor.is_symlink():
                        raise ValueError(f"symlink refused in {label}: {raw_path!r}")
                resolved_in_root = cursor.resolve(strict=True)
                if not resolved_in_root.is_relative_to(root_resolved):
                    raise ValueError(f"{label} escapes repo_root: {raw_path!r}")
                return resolved_in_root
        if not allow_external_regular_file:
            raise ValueError(
                f"{label} must be a relative path within repo_root: {raw_path!r}"
            )
        # Verified regular non-symlink file for explicit external intake_record paths.
        _read_regular_file_bytes(candidate, label=label)
        return candidate.resolve(strict=True)
    if not candidate.parts:
        raise ValueError(f"{label} must name a file inside repo_root")
    cursor = root_resolved
    for part in candidate.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"symlink refused in {label}: {raw_path!r}")
    resolved = cursor.resolve(strict=True)
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"{label} escapes repo_root: {raw_path!r}")
    return resolved


def _validate_multiplier_bounds(raw: Any, *, label: str) -> tuple[float, float]:
    if not isinstance(raw, list) or len(raw) != 2:  # noqa: PLR2004
        raise ValueError(f"two {label} bounds required")
    low_raw, high_raw = raw
    if _is_bool_scalar(low_raw) or not isinstance(low_raw, (int, float)):
        raise ValueError(f"{label} bounds must be finite real numbers")
    if _is_bool_scalar(high_raw) or not isinstance(high_raw, (int, float)):
        raise ValueError(f"{label} bounds must be finite real numbers")
    low = float(low_raw)
    high = float(high_raw)
    if not (math.isfinite(low) and math.isfinite(high)):
        raise ValueError(f"{label} bounds must be finite real numbers")
    if low < 0.0 or low > high:
        raise ValueError(f"{label} bounds must satisfy 0 <= low <= high")
    return (low, high)


def _quantile(values: list[float], p: float) -> float:
    """Linearly interpolated quantile in ``[0, 1]`` over a non-empty finite sample."""
    if not values:
        raise ValueError("cannot compute quantile of empty sample")
    if _is_bool_scalar(p) or not isinstance(p, (int, float)):
        raise ValueError(f"quantile probability must be in [0, 1], got {p!r}")
    prob = float(p)
    if not math.isfinite(prob) or prob < 0.0 or prob > 1.0:
        raise ValueError(f"quantile probability must be in [0, 1], got {p!r}")
    ordered = sorted(values)
    pos = (len(ordered) - 1) * prob
    low = int(pos)
    return ordered[low] + (ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * (
        pos - low
    )


def _sha(
    path: Path, *, max_bytes: int = _MAX_ARTIFACT_BYTES, label: str = "artifact"
) -> str:
    """Stream-hash a regular non-symlink file via an O_NOFOLLOW|O_NONBLOCK fd."""
    if not isinstance(path, Path):
        raise ValueError(f"{label} path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    digest = hashlib.sha256()
    total = 0
    try:
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"{label} exceeds {max_bytes} byte limit")
        while total <= max_bytes:
            part = os.read(fd, min(_READ_CHUNK_BYTES, max_bytes + 1 - total))
            if not part:
                break
            total += len(part)
            if total > max_bytes:
                raise ValueError(f"{label} exceeds {max_bytes} byte limit")
            digest.update(part)
        return digest.hexdigest()
    except OSError as exc:
        raise ValueError(f"cannot read regular non-symlink {label}: {path}") from exc
    finally:
        if fd is not None:
            os.close(fd)


def _strict(raw: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError(f"unexpected config fields; expected {sorted(keys)}")
    return dict(raw)


#: Why the back-to-back LC is left out beside a supplied quotation. Its two bank charges
#: and its margin are fixed synthetic settings that no quotation covers, so a quoted fee
#: would move the other options and leave this one still.
BACK_TO_BACK_NOT_QUOTED = (
    "its two bank charges and its extra margin are synthetic and no quotation covers "
    "them, so it cannot be compared with quoted terms"
)


def _quotation_summary(
    categories: tuple[Mapping[str, Any], ...], *, any_supplied: bool
) -> str:
    """One line that names the source of every category, shown beside each result."""
    line = "Bank terms: " + "; ".join(
        f"{row['name']}: {row['label']}" for row in categories
    )
    if any_supplied:
        line += "; Funded credit's loan amount, rate and fee: SYNTHETIC, not quoted"
    return line


def scenario_to_assess(given: str | None, named: Any) -> str:
    """Return the one scenario file named by the caller or by the settings file."""
    if named is not None and (not isinstance(named, str) or not named.strip()):
        raise ValueError("scenario must be the path of a scenario file")
    if given is not None and named is not None and given != named:
        raise ValueError(
            f"the settings file names scenario {named!r}, but the caller asks for "
            f"{given!r}"
        )
    scenario = named if given is None else given
    if scenario is None:
        raise ValueError(
            "no scenario is named: pass one, or add a scenario line to the settings"
        )
    return str(scenario)


def compute(
    config_path: Path,
    *,
    repo_root: Path,
    scenario: str | None = None,
    intake_record: Mapping[str, Any] | None = None,
    record_scenario: str | None = None,
    checked_on: date | None = None,
) -> dict[str, Any]:
    """Run an explicit comparison; the canonical config remains unchanged.

    ``scenario`` is the scenario file to assess, relative to ``repo_root``. The settings
    file may name it instead. The placeholder amounts follow that scenario's own equipment
    cost, and a scenario that does not state one is refused.

    ``intake_record`` holds the questionnaire's answers on the three bank quotations. The
    config may name the record's file under ``intake_record`` instead. With neither, all
    three questions are reported as open and the synthetic quote is used. ``checked_on`` is
    the day on which each supplied quotation must be valid, today unless given.
    ``record_scenario`` is given with a pipeline run's own record: the file name of the
    scenario being run, which may be evaluated from a patched copy. That record may also
    have been made for a new scenario.
    """
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.run_manifest import git_sha
    from finance.debt_v14 import (
        placeholder_construction_schedule,
        placeholder_debt_drawdown_pct,
    )

    raw_cfg = load_unique_yaml(
        _read_regular_file_bytes(config_path, label="config").decode("utf-8")
    )
    if not isinstance(raw_cfg, dict):
        raise ValueError("trade-finance config must be a YAML mapping")
    raw_cfg = dict(raw_cfg)
    record_path = raw_cfg.pop("intake_record", None)
    named = raw_cfg.pop("scenario", None)
    prepared_raw = raw_cfg.pop("prepared", None)
    if prepared_raw is None:
        prepared_by = _DEFAULT_PREPARED_BY
    elif (
        isinstance(prepared_raw, str)
        and prepared_raw.strip()
        and "\r" not in prepared_raw
        and "\n" not in prepared_raw
    ):
        prepared_by = prepared_raw.strip()
    else:
        raise ValueError("prepared must be a single-line non-empty string")
    scenario_file = scenario_to_assess(scenario, named)
    cfg = _strict(
        raw_cfg,
        {
            "quote",
            "as_of",
            "wbs_key",
            "shipment_pct_of_line",
            "existing_fee_overlap_usd",
            "back_to_back",
            "funded_credit",
            "monte_carlo",
        },
    )
    bt = _strict(cfg["back_to_back"], set(BACK_TO_BACK_SETTINGS))
    fc = _strict(cfg["funded_credit"], set(FUNDED_CREDIT_SETTINGS))
    mc = _strict(
        cfg["monte_carlo"],
        {"trials", "seed", "fee_multiplier_bounds", "interest_multiplier_bounds"},
    )
    trials_raw = mc["trials"]
    if _is_bool_scalar(trials_raw) or not isinstance(trials_raw, int) or trials_raw < 1:
        raise ValueError("monte_carlo.trials must be an integer >= 1")
    seed_raw = mc["seed"]
    if _is_bool_scalar(seed_raw) or not isinstance(seed_raw, int):
        raise ValueError("monte_carlo.seed must be an integer")
    bounds = _validate_multiplier_bounds(mc["fee_multiplier_bounds"], label="fee")
    ibounds = _validate_multiplier_bounds(
        mc["interest_multiplier_bounds"], label="interest"
    )
    scenario_path = _resolve_repo_contained_path(
        repo_root, scenario_file, label="scenario"
    )
    quote_path = _resolve_repo_contained_path(repo_root, cfg["quote"], label="quote")
    placeholder = load_synthetic_quote(quote_path)
    if record_path is not None:
        if intake_record is not None:
            raise ValueError("give the intake record once: in the config or as a value")
        if not isinstance(record_path, str) or not record_path.strip():
            raise ValueError("intake_record must be the path of a record file")
        resolved_record = _resolve_repo_contained_path(
            repo_root,
            record_path,
            label="intake_record",
            allow_external_regular_file=True,
        )
        intake_record = load_unique_json(
            _read_regular_file_bytes(resolved_record, label="intake_record").decode(
                "utf-8"
            )
        )
        if not isinstance(intake_record, dict):
            raise ValueError("intake_record must hold a JSON object")
    intake_record_sha: str | None = None
    if intake_record is not None:
        raw_sha = intake_record.get("record_sha256")
        if not isinstance(raw_sha, str) or not raw_sha.strip():
            raise ValueError("intake_record must carry a non-empty record_sha256")
        intake_record_sha = raw_sha
    answers = (
        {}
        if intake_record is None
        else answers_from_record(
            intake_record,
            record_scenario or scenario_path.name,
            runs_own=record_scenario is not None,
        )
    )
    warnings: list[str] = []

    class WarningCapture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            warnings.append(record.name + ": " + record.getMessage())

    handler = WarningCapture(level=logging.WARNING)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        result: Any = evaluate_with_overrides(scenario_path, return_full_result=True)
    finally:
        root_logger.removeHandler(handler)
    warnings.extend(
        str(v) for v in result.get("metrics", {}).get("validation_warnings", [])
    )
    # Placeholder warnings are process-deduplicated by the canonical engine.
    # Record per-run absence from the resolved input, not from log frequency.
    resolved = result["scenario_result"]["config"]
    line = equipment_line(resolved, cfg["wbs_key"])
    quote = size_placeholder(placeholder, line, cfg["shipment_pct_of_line"])
    today = checked_on or date.today()
    quotations = resolve_quotations(
        answers,
        quote,
        as_of=date.fromisoformat(cfg["as_of"]),
        checked_on=today,
        repo_root=repo_root,
    )
    base = from_security(quotations.screen)
    shipment_day = quotations.terms.shipment_day
    amounts = {
        "back_to_back": back_to_back_amounts(bt, base.principal_usd),
        "funded_credit": funded_credit_amounts(fc, base.principal_usd),
    }
    sections = {str(k).lower(): v for k, v in resolved.items()}
    debt_cfg = (
        sections.get("financing_terms")
        or sections.get("financing")
        or sections.get("debt")
        or {}
    )
    periods = int(result["debt_result"]["construction_periods"])
    # Replace the canonical warn-once messages with equivalent per-run evidence.
    warnings = [
        w
        for w in warnings
        if not (
            "placeholder" in w
            and ("construction_schedule absent" in w or "debt_drawdown_pct" in w)
        )
    ]
    fallbacks = {
        "construction_schedule": placeholder_construction_schedule(periods),
        "debt_drawdown_pct": placeholder_debt_drawdown_pct(periods),
    }
    for key, label in (
        ("construction_schedule", "CAPEX phasing"),
        ("debt_drawdown_pct", "debt draw schedule"),
    ):
        if debt_cfg.get(key) is None and not (
            key == "debt_drawdown_pct" and debt_cfg.get("drawdown_pct") is not None
        ):
            warnings.append(
                f"Canonical {label}: missing explicit {key}; placeholder substitution {fallbacks[key]}; not lender-grade."
            )
    warnings = sorted(set(warnings))
    common = {
        "wbs_key": cfg["wbs_key"],
        "existing_fee_overlap_usd": cfg["existing_fee_overlap_usd"],
    }
    baseline = assess(result, None, **common)
    reference = shipment_reference(
        result, base, **common, shipment_reference_day=shipment_day
    )
    alternatives: list[Structure] = [base]
    cases = [assess(result, base, **common, shipment_reference_day=shipment_day)]
    not_run: dict[str, str] = {}
    # A supplied quotation leaves the back-to-back LC out. It can also rule out the funded
    # credit, whose LC fees follow the quotation. Say so and keep the rest.
    for name, build in (
        ("back_to_back_lc", partial(back_to_back, base, **amounts["back_to_back"])),
        ("funded_credit", partial(funded_credit, base, **amounts["funded_credit"])),
    ):
        if name == "back_to_back_lc" and quotations.any_supplied:
            not_run[name] = BACK_TO_BACK_NOT_QUOTED
            continue
        try:
            option = build()
            case = assess(result, option, **common, shipment_reference_day=shipment_day)
        except ValueError as exc:
            if not quotations.any_supplied:
                raise
            not_run[name] = str(exc)
            continue
        alternatives.append(option)
        cases.append(case)
    populations = {
        option.name: simulate(
            result,
            option,
            **common,
            trials=mc["trials"],
            seed=mc["seed"],
            fee_multiplier_bounds=bounds,
            interest_multiplier_bounds=ibounds,
            shipment_reference_day=shipment_day,
        )
        for option in alternatives
    }

    q = _quantile

    summaries: dict[str, Any] = {}
    for name, population in populations.items():
        costs = [v.incremental_buyer_cost_usd for v in population]
        summaries[name] = {
            "count": len(costs),
            "requested": mc["trials"],
            "below_baseline_overlap_count": sum(
                v.economic_fees_usd < v.existing_fee_overlap_usd for v in population
            ),
            "cost_p10_usd": q(costs, 0.1),
            "cost_p50_usd": q(costs, 0.5),
            "cost_p90_usd": q(costs, 0.9),
        }
        for metric in ("project_irr", "equity_irr", "project_npv_usd"):
            defined = [
                float(v) for a in population if (v := getattr(a, metric)) is not None
            ]
            key = metric.removesuffix("_usd")
            summaries[name][key + "_effective_count"] = len(defined)
            summaries[name][key + "_undefined_count"] = len(population) - len(defined)
            for suffix, p in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9)):
                summaries[name][
                    key + "_" + suffix + ("_usd" if metric.endswith("_usd") else "")
                ] = (q(defined, p) if defined else None)
    return {
        "schema": "dutchbay.trade_finance_assessment.v2",
        "shipment_reference": asdict(reference),
        "canonical_warnings": warnings,
        "notice": MIXED_NOTICE if quotations.any_supplied else NOTICE,
        "evidence_kind": MIXED if quotations.any_supplied else SYNTHETIC,
        "eligibility_verified": False,
        "bank_quotations": [dict(row) for row in quotations.categories],
        "bank_quotation_summary": _quotation_summary(
            quotations.categories, any_supplied=quotations.any_supplied
        ),
        "quotations_checked_on": today.isoformat() if quotations.any_supplied else None,
        "synthetic_terms": {
            name: getattr(quotations.terms, name) for name in ASSUMED_TERMS
        },
        "intake_record_sha256": intake_record_sha,
        "alternatives_not_run": not_run,
        "bankable": quotations.guard.bankable,
        "quote_id": quotations.terms.evidence_ref,
        "placeholder_quote_id": quote.quote_id,
        "as_of": cfg["as_of"],
        "prepared": prepared_by,
        "scenario": scenario_file,
        "equipment_line": asdict(line),
        "shipment_usd": base.principal_usd,
        "amounts": amounts,
        "config_sha256": _sha(config_path),
        "quote_sha256": _sha(quote_path),
        "scenario_sha256": _sha(scenario_path),
        "git_sha": git_sha(),
        "settings": cfg,
        "baseline": asdict(baseline),
        "cases": [asdict(case) for case in cases],
        "transfers": {s.name: [asdict(t) for t in s.transfers] for s in alternatives},
        "contingent_faces_usd": {s.name: s.contingent_faces_usd for s in alternatives},
        "monte_carlo": {
            "seed": mc["seed"],
            "requested": mc["trials"],
            "distribution": "independent uniform fee and interest multipliers; common random numbers across alternatives; fixed baseline overlap",
            "bounds": list(bounds),
            "interest_multiplier_bounds": list(ibounds),
            "summary": summaries,
            "population": {
                name: [asdict(v) for v in pop] for name, pop in populations.items()
            },
        },
    }


_METRICS = (
    ("project_irr", "Project IRR", "%"),
    ("equity_irr", "Equity IRR", "%"),
    ("min_dscr", "Fixed senior min DSCR", "x"),
    ("project_npv_usd", "Project NPV", "USD"),
    ("project_npv_delta_vs_shipment_usd", "NPV delta vs shipment", "USD"),
    ("project_irr_delta_vs_shipment", "Project IRR delta vs shipment", "%"),
    ("equity_irr_delta_vs_shipment", "Equity IRR delta vs shipment", "%"),
    ("economic_fees_usd", "Economic fees", "USD"),
    ("financing_cost_usd", "Funding charges (equity only)", "USD"),
    ("gross_contingent_faces_usd", "Gross contingent faces (not debt)", "USD"),
    ("incremental_buyer_cost_usd", "Incremental buyer cost", "USD"),
    ("peak_transaction_liquidity_usd", "Gross transaction liquidity", "USD"),
    ("peak_incremental_liquidity_usd", "Incremental liquidity vs baseline", "USD"),
    ("peak_refundable_margin_usd", "Refundable margin", "USD"),
)


_SHORT_NAMES = {
    "disabled": "Canonical",
    "shipment_reference": "Shipment",
    "confirmed_lc": "Confirmed LC",
    "back_to_back_lc": "Back-to-back",
    "funded_credit": "Funded credit",
}


def equipment_text(data: Mapping[str, Any]) -> str:
    """The scenario's own cost line, and the shipment priced against it."""
    line = data["equipment_line"]
    shipment = data["shipment_usd"]
    return (
        f"capex.breakdown.{line['key']}: USD {line['usd']:,.0f}; "
        f"shipment assessed: USD {shipment:,.0f}"
    )


def _quotation_rows(data: Mapping[str, Any]) -> list[list[str]]:
    """One row for each quotation: its source, its document and the terms used."""
    rows = []
    for row in data["bank_quotations"]:
        document = (
            f"{row['issuer']}, issued {row['issue_date']}, valid until {row['valid_until']}"
            if row["issuer"]
            else "None"
        )
        terms = "; ".join(
            f"{row['term_labels'][name]}: {value:,}"
            for name, value in row["terms"].items()
        )
        rows.append(
            [
                f"{row['name']} ({row['question_id']})",
                row["label"],
                document,
                terms,
            ]
        )
    return rows


def _display(value: Any, unit: str) -> str:
    if (
        value is None
        or _is_bool_scalar(value)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        return "Undefined"
    num = float(value)
    if abs(num) < 1e-9:
        num = 0.0
    if unit == "%":
        return f"{num:.3%}"
    if unit == "x":
        return f"{num:.3f}"
    return f"{num:,.0f}"


def emit(data: Mapping[str, Any], output_dir: Path) -> dict[str, str]:
    """Emit JSON-first, DBPL PDF and engine-valued XLSX from one result."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    if (
        data["evidence_kind"] not in (SYNTHETIC, MIXED)
        or data["eligibility_verified"] is not False
    ):
        raise ValueError("only unauthenticated screening assessments supported")
    mixed = data["evidence_kind"] == MIXED
    source_line = data["bank_quotation_summary"]
    checked = (
        [("Quotations checked on", data["quotations_checked_on"])] if mixed else []
    )
    prepared_raw = data.get("prepared")
    if prepared_raw is None:
        prepared_label = _DEFAULT_PREPARED_BY
    elif (
        isinstance(prepared_raw, str)
        and prepared_raw.strip()
        and "\r" not in prepared_raw
        and "\n" not in prepared_raw
    ):
        prepared_label = prepared_raw.strip()
    else:
        raise ValueError("data['prepared'] must be a single-line non-empty string")
    if output_dir.is_symlink():
        raise ValueError(f"symlink output_dir refused: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=False)
    json_path = output_dir / "trade_finance.json"
    json_path.write_text(
        json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    records = [data["baseline"], data["shipment_reference"], *data["cases"]]
    names = [r["name"] for r in records]
    # Beside quoted terms, the funded credit's own column says that its loan is not quoted.
    shown = _SHORT_NAMES | (
        {"funded_credit": "Funded credit (synthetic loan)"} if mixed else {}
    )
    short_names = [shown[name] for name in names]
    rows = [
        {
            "cells": [
                label + " (" + unit + ")",
                *[_display(r[key], unit) for r in records],
            ]
        }
        for key, label, unit in _METRICS
    ]
    mc = data["monte_carlo"]
    sections = [
        {
            "heading": "Fixed-financing alternatives",
            "table": {
                "caption": (
                    "Common baseline and alternatives on supplied and synthetic terms"
                    if mixed
                    else "Common baseline and synthetic alternatives"
                ),
                "columns": ["Metric", *short_names],
                "rows": rows,
                "numeric_indices": list(range(1, len(names) + 1)),
                "notes": [
                    source_line,
                    *(
                        f"{_SHORT_NAMES[name]} not run: {reason}."
                        for name, reason in data["alternatives_not_run"].items()
                    ),
                    "ACT/365 dated valuation; annual vectors reconcile only; undefined IRRs are not zero.",
                    "Compare instruments against ordinary shipment-date payment; canonical time-zero baseline is separate.",
                    "USD-only cost excludes margin LKR FX drift and collateral opportunity cost. Funding interest/fees affect equity only; unchanged canonical CAPEX retains other financing charges.",
                    "Gross liquidity is not incremental cost. Collateral is refundable.",
                    "Senior DSCR is unchanged by construction-only events.",
                ],
                "source": "Engine-computed; quote " + data["quote_id"],
            },
        },
        {
            "heading": "Synthetic Monte Carlo fee and interest stress",
            "intro": f"{source_line}. Seed {mc['seed']}; {mc['requested']} draws per alternative. Independent fee and credit-interest multipliers; no calibrated market distribution.",
            "table": {
                "columns": ["Alternative", "P10 USD", "P50 USD", "P90 USD"],
                "rows": [
                    {
                        "cells": [
                            shown[name] if mixed else name,
                            *[
                                _display(s[k], "USD")
                                for k in (
                                    "cost_p10_usd",
                                    "cost_p50_usd",
                                    "cost_p90_usd",
                                )
                            ],
                        ]
                    }
                    for name, s in mc["summary"].items()
                ],
                "numeric_indices": [1, 2, 3],
            },
        },
        {
            "heading": "Population and KPI quantiles",
            "intro": source_line + ".",
            "table": {
                "columns": [
                    "Alternative",
                    "Metric",
                    "Effective / undefined",
                    "P10",
                    "P50",
                    "P90",
                ],
                "rows": [
                    {
                        "cells": [
                            shown[name] if mixed else name,
                            metric,
                            str(v[metric + "_effective_count"])
                            + " / "
                            + str(v[metric + "_undefined_count"]),
                            *[
                                _display(
                                    v[
                                        metric
                                        + "_"
                                        + q
                                        + ("_usd" if metric == "project_npv" else "")
                                    ],
                                    "USD" if metric == "project_npv" else "%",
                                )
                                for q in ("p10", "p50", "p90")
                            ],
                        ]
                    }
                    for name, v in mc["summary"].items()
                    for metric in ("project_npv", "project_irr", "equity_irr")
                ],
            },
        },
        {
            "heading": "Bank quotations",
            "table": {
                "columns": ["Quotation", "Source", "Document", "Terms used"],
                "rows": [{"cells": cells} for cells in _quotation_rows(data)],
                "notes": [
                    "A supplied document's SHA-256 was matched to its file. That does not "
                    "show who wrote it.",
                    "Exchange rates, the back-to-back and funded-credit settings and the "
                    "stress ranges are always synthetic.",
                    *(
                        f"Each supplied quotation was valid on {day}, the day of this check, "
                        "not on the assessment's own date."
                        for _, day in checked
                    ),
                ],
            },
        },
        {
            "heading": "Canonical model warnings",
            "points": data["canonical_warnings"]
            or ["No captured warnings; not proof of lender-grade evidence."],
        },
        {
            "heading": "Reliance boundary",
            "points": [
                "No post-COD credit or tax/levy recalculation.",
                "No actual bank commitment. No default or legal-structure modelling.",
                "Full transfer and trial populations are available in JSON and workbook.",
            ],
        },
    ]
    doc = {
        "title": "Trade finance alternatives — "
        + ("part-quoted assessment" if mixed else "synthetic assessment"),
        "language": "en",
        "banner": "DUTCHBAY | ENGINEERING SCREENING",
        "document_id": data["quote_id"],
        "version": "Draft",
        "issue_date": data["as_of"],
        "status": "For technical review only",
        "headline_caveat": data["notice"],
        "section_caveat": (
            ("Part-quoted" if mixed else "Synthetic")
            + " screening only — fixed senior debt; no bank commitment, "
            "lender reliance or HOLD exit."
        ),
        "control": [
            ("Scenario", data["scenario"]),
            ("Equipment cost", equipment_text(data)),
            ("Bank terms", source_line),
            *checked,
            ("Synthetic quote SHA-256", data["quote_sha256"]),
            ("Engine commit", str(data["git_sha"])),
            ("JSON SHA-256", _sha(json_path)),
        ],
        "revisions": [
            {
                "rev": "0",
                "date": data["as_of"],
                "status": "Draft for R3 review",
                "prepared": prepared_label,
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
    html = env.get_template("dbpl_base.html.j2").render(doc=doc)
    # Keep the first comparison heading with its table on the next page,
    # rather than orphaning it at the foot of document control.
    pdf = render_dbpl_pdf(
        html,
        extra_css="h2.dbpl-section:nth-of-type(2), h2.dbpl-section:nth-of-type(3), h2.dbpl-section:nth-of-type(5) { break-before: page; } li { hyphens: none; }",
    )
    pdf_path = output_dir / "trade_finance_dbpl.pdf"
    pdf_path.write_bytes(pdf.pdf)
    wb = freeze_workbook_reproducible(Workbook())
    control = wb.active
    assert control is not None
    control.title = "Control"
    control.append(["Field", "Value"])
    for key, value in [
        ("Notice", data["notice"]),
        ("Bank terms", source_line),
        *checked,
        ("Quote", data["quote_id"]),
        ("Scenario", data["scenario"]),
        ("Equipment cost", equipment_text(data)),
        ("As of", data["as_of"]),
        ("Engine commit", str(data["git_sha"])),
        ("JSON SHA-256", _sha(json_path)),
        ("MC seed", mc["seed"]),
        ("Trials per case", mc["requested"]),
        ("Distribution", mc["distribution"]),
        (
            "Cost basis",
            "USD-only; excludes margin LKR FX drift and collateral opportunity cost.",
        ),
        (
            "Financing treatment",
            "Funding fees and interest are equity cash flows; no tax or debt resizing.",
        ),
    ]:
        control.append([key, value])
    for name, reason in data["alternatives_not_run"].items():
        control.append([f"{name} not run", reason])
    for warning in data["canonical_warnings"]:
        control.append(["Canonical warning", warning])
    summary = wb.create_sheet("Comparison")
    summary.append(["Metric", "Unit", *names])
    for key, label, unit in _METRICS:
        summary.append([label, unit, *[r[key] for r in records]])
        for cell in summary[summary.max_row][2:]:
            cell.number_format = (
                "0.000%" if unit == "%" else "0.000" if unit == "x" else "#,##0.00"
            )
    summary.append(["Bank terms", source_line])
    quoted = wb.create_sheet("Bank quotations")
    quoted.append(["Quotation", "Source", "Document", "Terms used"])
    for cells in _quotation_rows(data):
        quoted.append(cells)
    quantiles = wb.create_sheet("MC summary")
    keys = list(next(iter(mc["summary"].values())))
    quantiles.append(["Alternative", *keys])
    for name, v in mc["summary"].items():
        quantiles.append([name, *[v[k] for k in keys]])
    quantiles.append(["Bank terms", source_line])
    dated = wb.create_sheet("Dated cashflows")
    dated.append(["Alternative", "Day", "Cashflow type", "USD"])
    for r in records:
        for key in ("dated_project", "dated_equity"):
            for day, value in r[key]:
                dated.append([r["name"], day, key, value])
    transfers = wb.create_sheet("Transfers")
    transfers.append(["Alternative", "Day", "Payer", "Payee", "Type", "USD"])
    for name, items in data["transfers"].items():
        for item in items:
            transfers.append(
                [name, *[item[k] for k in ("day", "payer", "payee", "kind", "usd")]]
            )
    annual = wb.create_sheet("Annual cashflows")
    annual.append(["Alternative", "Annual bucket", "Project USD", "Equity USD"])
    for r in records:
        for i, (p, e) in enumerate(
            zip(r["project_cashflows_usd"], r["equity_cashflows_usd"], strict=True)
        ):
            annual.append([r["name"], i, p, e])
    trials = wb.create_sheet("MC population")
    trials.append(
        [
            "Alternative",
            "Trial",
            "Incremental cost USD",
            "Project IRR",
            "Equity IRR",
            "Gross liquidity USD",
            "Project NPV USD",
            "Fee multiplier",
            "Interest multiplier",
        ]
    )
    for name, items in mc["population"].items():
        for i, r in enumerate(items):
            trials.append(
                [
                    name,
                    i,
                    r["incremental_buyer_cost_usd"],
                    r["project_irr"],
                    r["equity_irr"],
                    r["peak_transaction_liquidity_usd"],
                    r["project_npv_usd"],
                    r["fee_multiplier"],
                    r["interest_multiplier"],
                ]
            )
    for ws in wb.worksheets:
        ws.freeze_panes = "C2"
        ws.auto_filter.ref = ws.dimensions
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="244361")
        for col in range(1, ws.max_column + 1):
            ws.column_dimensions[get_column_letter(col)].width = 30 if col == 1 else 23
    control.column_dimensions["B"].width = 90
    control["B2"].alignment = Alignment(wrap_text=True)
    control.row_dimensions[2].height = 70
    for row in trials.iter_rows(min_row=2, min_col=4, max_col=5):
        for c in row:
            c.number_format = "0.000%"
    xlsx_path = output_dir / "trade_finance.xlsx"
    wb.save(xlsx_path)
    normalize_xlsx_reproducible(xlsx_path)
    return {
        "json_sha256": _sha(json_path),
        "pdf_sha256": _sha(pdf_path),
        "xlsx_sha256": _sha(xlsx_path),
        "pdf_font_provenance": str(pdf.provenance_lines()),
    }
