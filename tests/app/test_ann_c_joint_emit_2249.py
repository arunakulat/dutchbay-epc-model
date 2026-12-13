"""Actual native report bundle and cross-artifact population binding."""

import json
from pathlib import Path

import pytest

from app.reports.ann_c_joint_emit import emit_joint_ann_report, verify_joint_ann_report
from tests.analytics.test_ann_c_joint_mc_2249 import case


def test_actual_joint_report_native_binding(tmp_path: Path):
    import pymupdf
    from openpyxl import load_workbook

    cfg, p = case()
    out = tmp_path / "report"
    r = emit_joint_ann_report(cfg, p, out, n_trials=4, seed=2249)
    kwargs = {
        "trusted_receipt_sha256": r["receipt_sha256"],
        "expected_binding_sha256": r["input_binding_sha256"],
        "expected_cohort": r["canonical_cohort_content_id"],
    }
    assert verify_joint_ann_report(out, **kwargs)["n_trials"] == 4
    d = json.loads((out / "joint_ann.json").read_bytes())
    b = d["baseline"]
    w = load_workbook(out / "executive_workbook.xlsx", read_only=True, data_only=True)
    rows = dict(list(w["Joint ANN"].values)[2:])
    assert (
        rows["Canonical MC cohort"] == kwargs["expected_cohort"]
        and rows["Input binding SHA-256"] == kwargs["expected_binding_sha256"]
    )
    assert rows["Plant CAPEX USD"] == pytest.approx(b["plant_capex_usd"]) and rows[
        "Group project NPV USD"
    ] == pytest.approx(b["group_cash_projection"]["common_rate_project_npv_usd"])
    pop = list(w["Joint MC population"].values)[2:]
    assert len(pop) == 4
    for i, row in enumerate(pop):
        x = d["mc"]["joint_population"][i]
        assert (
            row[0] == i
            and row[1] == pytest.approx(x["plant_project_npv_usd"])
            and row[2] == pytest.approx(x["group_project_npv_usd"])
            and row[4] == x["input_binding_sha256"]
        )
    w.close()
    pdf = pymupdf.open(out / "joint_ann.pdf")
    text = "\n".join(x.get_text() for x in pdf)
    assert all("HOLD" in x.get_text() for x in pdf)
    assert (
        f'{b["plant_capex_usd"]:,.2f}' in text
        and f'{b["group_cash_projection"]["common_rate_project_npv_usd"]:,.2f}' in text
    )
    pdf.close()
    with pytest.raises(ValueError):
        verify_joint_ann_report(out, **(kwargs | {"expected_cohort": "wrong"}))
    extra = out / "extra"
    extra.write_text("unexpected")
    with pytest.raises(ValueError):
        verify_joint_ann_report(out, **kwargs)
    extra.unlink()
    f = out / "joint_ann.html"
    f.write_bytes(f.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        verify_joint_ann_report(out, **kwargs)
