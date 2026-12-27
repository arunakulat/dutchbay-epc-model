"""REM-07 (#2962) regression and negative-control suite for pipeline & intake wizard."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping

import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.run_intake import (
    build_intake_record,
    load_intake_catalog,
    render_intake_html,
    synthetic_submission,
)
from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT
from scripts.verify_native_artifact_receipt import (
    closed_native_expectation_from_summary,
    verify_closed_native,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = "dutchbay_lendercase_2025Q4.yaml"
LENDER_PATH = REPO_ROOT / "scenarios" / LENDER_SCENARIO
BESS_SCENARIO = "ceb_bess_10mw_capacity_charge.yaml"
BESS_PATH = REPO_ROOT / "scenarios" / BESS_SCENARIO


def _extract_intake_json(html: str) -> str:
    match = re.search(
        r'<script\s+type="application/json"\s+id="intake">(.*?)</script>',
        html,
        re.DOTALL,
    )
    assert match is not None, "render_intake_html() must embed #intake JSON"
    return match.group(1)


def _node_wizard_harness_prelude(intake_json: str) -> str:
    """Minimal Node DOM shim supporting full RUN_INTAKE_WIZARD_SCRIPT execution."""
    return f"""
const INTAKE_JSON = {json.dumps(intake_json)};
const fetchCalls = [];
let fetchMode = 'offline';
function makeClassList(el) {{
  return {{
    add: (...c) => {{
      const s = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      c.forEach(x => s.add(x));
      el.className = [...s].join(' ');
    }},
    remove: (...c) => {{
      const s = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      c.forEach(x => s.delete(x));
      el.className = [...s].join(' ');
    }},
    contains: c => (el.className || '').split(/\\s+/).filter(Boolean).includes(c),
  }};
}}
function parseSimpleHtml(html) {{
  const root = createEl('div');
  const stack = [root];
  const tagRe = /<(\\/?)([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
  const voidTags = new Set(['input', 'br', 'hr']);
  let m;
  while ((m = tagRe.exec(html)) !== null) {{
    if (m[4] !== undefined) {{
      if (m[4]) stack[stack.length - 1].children.push({{ nodeType: 3, textContent: m[4] }});
      continue;
    }}
    const closing = m[1] === '/';
    const tag = m[2].toLowerCase();
    const attrsRaw = m[3] || '';
    if (closing) {{
      if (stack.length > 1) stack.pop();
      continue;
    }}
    const el = createEl(tag);
    const attrRe = /([a-zA-Z0-9_-]+)=("([^"]*)"|'([^']*)')/g;
    let am;
    while ((am = attrRe.exec(attrsRaw)) !== null) {{
      const k = am[1];
      const v = am[3] !== undefined ? am[3] : (am[4] || '');
      if (k === 'class') el.className = v;
      else if (k === 'value') el.value = v;
      else if (k.startsWith('data-')) el.dataset[k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())] = v;
      else el.setAttribute(k, v);
    }}
    stack[stack.length - 1].appendChild(el);
    if (!voidTags.has(tag) && !attrsRaw.endsWith('/')) stack.push(el);
  }}
  return root.children;
}}
function matchesSimple(el, sel) {{
  if (!el || el.nodeType !== 1) return false;
  let s = sel.trim();
  let wantChecked = false;
  if (s.endsWith(':checked')) {{ wantChecked = true; s = s.slice(0, -8); }}
  const attrM = s.match(/\\[([^\\]=]+)="([^"]*)"\\]$/);
  let attrKey = null, attrVal = null;
  if (attrM) {{
    attrKey = attrM[1];
    attrVal = attrM[2];
    s = s.slice(0, attrM.index);
  }}
  const parts = s.split('.');
  const tagPart = parts[0];
  const clsParts = parts.slice(1);
  if (tagPart && el.tagName !== tagPart.toLowerCase()) return false;
  const classes = (el.className || '').split(/\\s+/).filter(Boolean);
  for (const c of clsParts) {{ if (!classes.includes(c)) return false; }}
  if (wantChecked && !el.checked) return false;
  if (attrKey !== null) {{
    if (attrKey === 'value' && String(el.value) !== attrVal) return false;
    if (attrKey.startsWith('data-') && String(el.dataset[attrKey.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())] || '') !== attrVal) return false;
  }}
  return true;
}}
function queryAll(root, selector) {{
  const out = [];
  for (const grp of selector.split(',')) {{
    const chain = grp.trim().split(/\\s+/).filter(Boolean);
    function walk(node, idx) {{
      for (const ch of (node.children || [])) {{
        if (ch.nodeType !== 1) continue;
        if (matchesSimple(ch, chain[idx])) {{
          if (idx === chain.length - 1) out.push(ch);
          else walk(ch, idx + 1);
        }}
        walk(ch, idx);
      }}
    }}
    if (chain.length) walk(root, 0);
  }}
  return out;
}}
function createEl(tagName) {{
  const el = {{
    nodeType: 1,
    tagName: tagName.toLowerCase(),
    id: '',
    className: '',
    children: [],
    parentElement: null,
    dataset: {{}},
    attrs: {{}},
    listeners: {{}},
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    _text: '',
    _innerHTML: '',
    style: {{}},
    setAttribute(k, v) {{ this.attrs[k] = String(v); if (k === 'id') this.id = String(v); }},
    getAttribute(k) {{ return k === 'id' ? this.id : (this.attrs[k] ?? null); }},
    appendChild(child) {{
      if (!child) return child;
      if (child.parentElement) {{
        const idx = child.parentElement.children.indexOf(child);
        if (idx >= 0) child.parentElement.children.splice(idx, 1);
      }}
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    append(...nodes) {{ nodes.forEach(n => this.appendChild(typeof n === 'string' ? {{ nodeType: 3, textContent: n }} : n)); }},
    insertBefore(newNode, refNode) {{
      const idx = refNode ? this.children.indexOf(refNode) : -1;
      newNode.parentElement = this;
      if (idx >= 0) this.children.splice(idx, 0, newNode);
      else this.children.push(newNode);
      return newNode;
    }},
    after(node) {{
      if (!this.parentElement) return;
      const idx = this.parentElement.children.indexOf(this);
      node.parentElement = this.parentElement;
      this.parentElement.children.splice(idx + 1, 0, node);
    }},
    addEventListener(ev, fn) {{ (this.listeners[ev] || (this.listeners[ev] = [])).push(fn); }},
    dispatchEvent(ev) {{
      const fns = this.listeners[ev.type || ev] || [];
      fns.forEach(fn => fn({{ target: this, currentTarget: this, type: ev.type || ev }}));
    }},
    querySelector(s) {{ return queryAll(this, s)[0] || null; }},
    querySelectorAll(s) {{ return queryAll(this, s); }},
    closest(s) {{
      let cur = this;
      while (cur) {{ if (matchesSimple(cur, s)) return cur; cur = cur.parentElement; }}
      return null;
    }},
  }};
  el.classList = makeClassList(el);
  Object.defineProperty(el, 'textContent', {{
    get() {{ return this._text; }},
    set(v) {{ this._text = String(v); this.children = []; }},
  }});
  Object.defineProperty(el, 'innerHTML', {{
    get() {{ return this._innerHTML; }},
    set(v) {{
      this._innerHTML = String(v);
      this.children = [];
      if (this._innerHTML) [...parseSimpleHtml(this._innerHTML)].forEach(c => this.appendChild(c));
    }},
  }});
  return el;
}}
const body = createEl('body');
const byId = new Map();
function reg(tag, id, extra = {{}}) {{
  const el = createEl(tag);
  el.id = id;
  Object.assign(el, extra);
  byId.set(id, el);
  body.appendChild(el);
  return el;
}}
reg('script', 'intake', {{ textContent: INTAKE_JSON }});
const sel = reg('select', 'scenario');
const D0 = JSON.parse(INTAKE_JSON);
(D0.scenarios || []).forEach((sc, i) => {{
  const opt = createEl('option');
  opt.value = sc.file;
  opt.textContent = sc.file;
  sel.appendChild(opt);
  if (i === 0) sel.value = sc.file;
}});
reg('div', 'chrome-storage', {{ hidden: true }});
reg('div', 'wizard');
reg('div', 'wizard-body');
reg('div', 'ann-storage', {{ hidden: true }});
reg('div', 'fields-root', {{ hidden: true }});
const sitePanel = reg('div', 'site-panel', {{ hidden: true }});
const siteLat = createEl('input'); siteLat.id = 'site-lat'; byId.set('site-lat', siteLat); sitePanel.appendChild(siteLat);
const siteLon = createEl('input'); siteLon.id = 'site-lon'; byId.set('site-lon', siteLon); sitePanel.appendChild(siteLon);
const finishPanel = reg('div', 'finish-panel', {{ hidden: true }});
const outTa = createEl('textarea'); outTa.id = 'out'; byId.set('out', outTa); finishPanel.appendChild(outTa);
reg('div', 'finish-status');
reg('button', 'download');
reg('div', 'delete-screen', {{ hidden: true }});
reg('div', 'delete-screen-body');
reg('button', 'confirm-delete');
reg('button', 'cancel-delete');
reg('h2', 'step-title');
reg('span', 'step-counter');
reg('button', 'prev');
reg('button', 'next');
reg('div', 'js-warn', {{ hidden: true }});
reg('div', 'evidence-notice-banner');
reg('div', 'evidence-acknowledgement');
reg('div', 'evidence-hold-union');
reg('ul', 'evidence-missing-list');
reg('div', 'evidence-submit-status');
const evSel = reg('select', 'evidence-guard-select'); evSel.value = 'g1';
reg('textarea', 'evidence-payload-input', {{ value: '{{}}' }});
reg('button', 'evidence-submit-btn');

globalThis.document = {{
  body,
  getElementById(id) {{
    if (byId.has(id)) return byId.get(id);
    const all = queryAll(body, '#'+id);
    return null;
  }},
  querySelector(s) {{
    if (s.startsWith('#') && !s.includes(' ') && !s.includes('.')) return byId.get(s.slice(1)) || null;
    if (s.startsWith('#')) {{
      const [head, ...rest] = s.split(/\\s+/);
      const root = byId.get(head.slice(1));
      return root ? root.querySelector(rest.join(' ')) : null;
    }}
    return body.querySelector(s);
  }},
  querySelectorAll(s) {{
    if (s.startsWith('#')) {{
      const [head, ...rest] = s.split(/\\s+/);
      const root = byId.get(head.slice(1));
      if (!root) return [];
      return rest.length ? root.querySelectorAll(rest.join(' ')) : [root];
    }}
    return body.querySelectorAll(s);
  }},
  createElement(tag) {{ return createEl(tag); }},
  createTextNode(t) {{ return {{ nodeType: 3, textContent: String(t) }}; }},
  addEventListener() {{}},
  dispatchEvent() {{}},
}};
globalThis.CSS = {{ escape: s => String(s) }};
globalThis.location = {{ protocol: 'http:' }};
globalThis.URL = {{ createObjectURL: () => 'blob:test' }};
globalThis.Blob = class {{ constructor(parts) {{ this.parts = parts; }} }};
globalThis.alert = () => {{}};
globalThis.fetch = async (url) => {{
  fetchCalls.push(url);
  if (fetchMode === 'online' && url === '/api/evidence/status') {{
    return {{ ok: true, json: async () => ({{ hold_applies: true, acknowledgement: 'ok', hold_union: ['HOLD_1'], missing_evidence: [] }}) }};
  }}
  throw new Error('offline');
}};
"""


def test_find_b04b_05_no_undeclared_assistant_available_in_wizard_script() -> None:
    """Static check: undeclared assistantAvailable must never appear in wizard JS."""
    assert "assistantAvailable" not in RUN_INTAKE_WIZARD_SCRIPT
    assert "if (!D.liveAssistant) return;" in RUN_INTAKE_WIZARD_SCRIPT
    assert "if (!D.liveAssistant) {" in RUN_INTAKE_WIZARD_SCRIPT
    # Bootstrap evidence-guard calls must not sit unguarded before buildFieldRoot().
    bootstrap_tail = RUN_INTAKE_WIZARD_SCRIPT[
        RUN_INTAKE_WIZARD_SCRIPT.index("probeAssistant();") :
    ]
    assert "refreshEvidenceGuardsStatus()" in bootstrap_tail
    try_idx = bootstrap_tail.index("try {")
    guard_idx = bootstrap_tail.index("await refreshEvidenceGuardsStatus()")
    assert try_idx < guard_idx


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_find_b04b_05_and_12_wizard_bootstrap_flush_and_scenario_reset(
    tmp_path: Path,
) -> None:
    """Execute full wizard JS in Node to verify startup, flush order, and scenario reset."""
    html = render_intake_html(selected=LENDER_SCENARIO)
    intake_json = _extract_intake_json(html)
    scenarios = json.loads(intake_json)["scenarios"]
    assert len(scenarios) >= 2
    alt_scenario = next(s["file"] for s in scenarios if s["file"] != LENDER_SCENARIO)

    driver = f"""
{_node_wizard_harness_prelude(intake_json)}
{RUN_INTAKE_WIZARD_SCRIPT}

(async () => {{
  await new Promise(r => setTimeout(r, 25));
  if (wizardReady !== true) throw new Error('wizardReady expected true');
  if (document.getElementById('next').disabled !== false) throw new Error('#next remained disabled');
  if (document.getElementById('js-warn').hidden !== true) throw new Error('#js-warn became visible');

  // Offline submitStep2Evidence() must use D.liveAssistant without ReferenceError.
  await submitStep2Evidence();
  const statusMsg = document.getElementById('evidence-submit-status').textContent;
  if (!statusMsg.includes('local intake assistant')) {{
    throw new Error('Unexpected offline evidence status: ' + statusMsg);
  }}

  // Online refreshEvidenceGuardsStatus() must query /api/evidence/status cleanly.
  fetchMode = 'online';
  D.liveAssistant = true;
  await refreshEvidenceGuardsStatus();
  if (!fetchCalls.includes('/api/evidence/status')) {{
    throw new Error('Expected /api/evidence/status fetch when D.liveAssistant=true');
  }}

  // FIND-B04B-12 (part 1): direct DOM edit without step navigation must be read on FIRST submission() call.
  const rows = document.querySelectorAll('#fields-root .row');
  let targetId = null;
  for (const r of rows) {{
    const valInp = r.querySelector('.val');
    const provRadio = r.querySelector('.choices input[value="provided"]');
    if (valInp && provRadio && valInp.tagName === 'input') {{
      targetId = r.dataset.id;
      r.querySelectorAll('.choices input').forEach(inp => {{ inp.checked = inp.value === 'provided'; }});
      valInp.value = '987.65';
      break;
    }}
  }}
  if (!targetId) throw new Error('Could not find an editable numeric/text field row');
  const firstSub = submission();
  if (firstSub.answers[targetId].status !== 'provided' || firstSub.answers[targetId].value !== 987.65) {{
    // Handle non-numeric string fields too:
    if (String(firstSub.answers[targetId].value) !== '987.65') {{
      throw new Error('submission() read stale fieldAnswers before flush: ' + JSON.stringify(firstSub.answers[targetId]));
    }}
  }}

  // FIND-B04B-12 (part 2): switching #scenario must clear siteCoordinatesMemory, #site-lat/#site-lon, and fieldAnswers.
  siteCoordinatesMemory = {{ latitude: '8.15', longitude: '79.77' }};
  document.getElementById('site-lat').value = '8.15';
  document.getElementById('site-lon').value = '79.77';
  const scEl = document.getElementById('scenario');
  scEl.value = {json.dumps(alt_scenario)};
  scEl.dispatchEvent({{ type: 'change' }});
  if (siteCoordinatesMemory !== null) throw new Error('siteCoordinatesMemory leaked across scenario switch');
  if (document.getElementById('site-lat').value !== '' || document.getElementById('site-lon').value !== '') {{
    throw new Error('Site coordinate DOM inputs leaked across scenario switch');
  }}
  if (fieldAnswers[targetId] && fieldAnswers[targetId].status === 'provided') {{
    throw new Error('fieldAnswers leaked provided status across scenario switch: ' + JSON.stringify(fieldAnswers[targetId]));
  }}
  const afterSub = submission();
  if (afterSub.answers[targetId] && afterSub.answers[targetId].status === 'provided') {{
    throw new Error('Provided answer leaked into switched scenario submission()');
  }}
  console.log(JSON.stringify({{
    ok: true,
    wizardReady,
    targetId,
    firstAnswer: firstSub.answers[targetId],
    afterSwitchScenario: afterSub.scenario.file,
  }}));
}})().catch(err => {{ console.error(err); process.exit(1); }});
"""
    driver_path = tmp_path / "wizard_driver.js"
    driver_path.write_text(driver, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(driver_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True
    assert payload["wizardReady"] is True
    assert payload["afterSwitchScenario"] == alt_scenario


def _install_fast_pipeline_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    scenario_cfg: Mapping[str, Any] | None = None,
) -> None:
    """Stub heavy pipeline evaluation & emitters so CLI ordering/guard tests run fast."""
    cfg_dict = (
        dict(scenario_cfg) if scenario_cfg is not None else {"scenario_name": "t"}
    )

    def _fake_run_v14(
        config: str,
        validation_mode: str = "strict",
        validation_modules: Any = None,
    ) -> dict[str, Any]:
        del config, validation_mode, validation_modules
        return {
            "status": "success",
            "scenario_result": {"config": cfg_dict},
            "kpis": {"equity_irr_pct": 12.5, "project_irr_pct": 9.8},
            "debt_result": {"min_dscr": 1.35},
            "equity_distribution": {"p50": 10.0},
            "annual_rows": [{"year": 1, "cfads_usd": 100.0}],
        }

    import app.reports.lender_report_emit as lre

    def _fake_workbook(*args: Any, **kwargs: Any) -> Path:
        out = Path(str(args[1] if len(args) > 1 else kwargs["output_path"]))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"stub-xlsx")
        return out

    monkeypatch.setattr(rfp, "run_v14_pipeline", _fake_run_v14)
    monkeypatch.setattr(
        rfp,
        "emit_executive_workbook_from_pipeline",
        _fake_workbook,
    )
    monkeypatch.setattr(
        lre,
        "emit_lender_report_from_pipeline",
        lambda _res, _cfg, out, **_kw: lre.LenderReportOutput(
            html_path=Path(out),
            pdf_path=None,
            pdf_not_written="stub",
            sections_not_run=(),
        ),
    )


def test_find_b04b_06_summary_json_and_native_receipt_include_blocks_and_feeder_before_feasibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """summary.json + native receipt carry intake/cost/BESS/feeder blocks & feasibility sees feeder_data."""
    scenario_cfg = yaml.safe_load(BESS_PATH.read_text(encoding="utf-8"))
    scenario_file = tmp_path / BESS_SCENARIO
    scenario_file.write_text(yaml.safe_dump(scenario_cfg), encoding="utf-8")

    # Build a valid intake record for BESS_SCENARIO
    cat = load_intake_catalog()
    sub = synthetic_submission(cat, BESS_SCENARIO)
    rec = build_intake_record(sub, catalog=cat, scenario_config=scenario_cfg)
    rec_path = tmp_path / "intake_record.json"
    rec_path.write_text(json.dumps(rec), encoding="utf-8")

    _install_fast_pipeline_stubs(monkeypatch, scenario_cfg=scenario_cfg)

    seen_feeder_in_feasibility: list[Any] = []
    stub_feeder = {"schema": "dutchbay.feeder_data.v1", "open_items": []}
    stub_cost_packages = {"schema": "dutchbay.cost_packages.v1", "packages": []}

    monkeypatch.setattr(
        rfp, "_run_cost_registers", lambda *_a, **_kw: (lambda _eff: stub_cost_packages)
    )
    monkeypatch.setattr(
        rfp, "_run_feeder_data", lambda *_a, **_kw: (lambda _eff: stub_feeder)
    )

    def _fake_feasibility(_run_intake: Any, _cfg_path: str) -> Any:
        def _report(_eff: str | None, result: Mapping[str, Any]) -> dict[str, Any]:
            seen_feeder_in_feasibility.append(result.get("feeder_data"))
            return {"grid": {"status": "real", "asked_under": "feeder_data"}}

        return _report

    monkeypatch.setattr(rfp, "_run_feasibility_inputs", _fake_feasibility)

    export_dir = tmp_path / "out"
    native_receipt = tmp_path / "native_receipt.json"
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(scenario_file),
                "export_dir": str(export_dir),
                "write_artifacts": True,
                "emit_all": False,
                "emit_executive_workbook": True,
                "validation_mode": "off",
                "run_intake": {"record": str(rec_path), "required": True},
                "native_receipt": {"path": str(native_receipt)},
            }
        )
    )
    stdout_result = json.loads(capsys.readouterr().out)
    summary_on_disk = json.loads(
        (export_dir / "summary.json").read_text(encoding="utf-8")
    )

    # feasibility_inputs received populated feeder_data on the main path (not None).
    assert seen_feeder_in_feasibility == [stub_feeder]

    # summary.json on disk contains all five previously late-mutated blocks.
    for key in (
        "run_intake",
        "cost_packages",
        "cost_package_statement",
        "bess_contract_terms",
        "feeder_data",
    ):
        assert key in summary_on_disk, f"summary.json missing {key}"
        assert summary_on_disk[key] == stdout_result[key]

    # Sealed native receipt verifies against the complete summary.json on disk.
    verified = verify_closed_native(
        export_dir.resolve(),
        native_receipt.read_bytes(),
        trusted_sha256=stdout_result["native_receipt"]["sha256"],
        expected=closed_native_expectation_from_summary(export_dir.resolve()),
    )
    assert verified.native.artifacts


def test_find_b04b_06_late_block_error_aborts_before_summary_or_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative control: an exception in feeder_data/cost_registers exits before summary/receipt."""
    scenario_file = tmp_path / "scen.yaml"
    scenario_file.write_text(yaml.safe_dump({"scenario_name": "t"}), encoding="utf-8")
    _install_fast_pipeline_stubs(monkeypatch)

    def _boom_feeder(_cfg: Any, _ri: Any, _c: str) -> Any:
        def _fail(_eff: str) -> dict[str, Any]:
            raise RuntimeError("feeder_data exploded")

        return _fail

    monkeypatch.setattr(rfp, "_run_feeder_data", _boom_feeder)

    export_dir = tmp_path / "out"
    native_receipt = tmp_path / "native_receipt.json"
    with pytest.raises(SystemExit) as exc_info:
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(scenario_file),
                    "export_dir": str(export_dir),
                    "write_artifacts": True,
                    "emit_all": False,
                    "validation_mode": "off",
                    "native_receipt": {"path": str(native_receipt)},
                }
            )
        )
    assert exc_info.value.code == 1
    assert not (export_dir / "summary.json").exists()
    assert not native_receipt.exists()


def test_find_b04b_07_rejects_npv_metric_traversal_and_symlinks_without_unlinking_victim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Negative controls: traversal npv_metric and symlinked default outputs must never unlink targets."""
    scenario_file = tmp_path / "scen.yaml"
    scenario_file.write_text(yaml.safe_dump({"scenario_name": "t"}), encoding="utf-8")
    _install_fast_pipeline_stubs(monkeypatch)

    victim_dir = tmp_path / "victim_dir"
    victim_dir.mkdir()
    victim = victim_dir / "victim.png"
    victim.write_bytes(b"do-not-delete")

    export_dir = tmp_path / "run_out"
    # Case 1: path traversal npv_metric value.
    with pytest.raises(SystemExit) as exc_info:
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(scenario_file),
                    "export_dir": str(export_dir),
                    "write_artifacts": True,
                    "emit_all": True,
                    "validation_mode": "off",
                    "capital_risk_report": {"npv_metric": "x/../../victim_dir/victim"},
                }
            )
        )
    assert exc_info.value.code == 1
    err_json = json.loads(capsys.readouterr().out)
    assert "capital_risk_report.npv_metric" in err_json["error"]
    assert victim.is_file() and victim.read_bytes() == b"do-not-delete"

    # Case 2: symlink at a default PNG path pointing to an outside file.
    export_dir.mkdir(parents=True, exist_ok=True)
    symlink_png = export_dir / "npv_distribution_equity_npv.png"
    symlink_png.symlink_to(victim)
    with pytest.raises(SystemExit) as sym_exc:
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(scenario_file),
                    "export_dir": str(export_dir),
                    "write_artifacts": True,
                    "emit_all": True,
                    "validation_mode": "off",
                    "capital_risk_report": {"npv_metric": "equity_npv"},
                }
            )
        )
    assert sym_exc.value.code == 1
    sym_err = json.loads(capsys.readouterr().out)
    assert "symlink" in sym_err["error"].lower()
    assert symlink_png.is_symlink()
    assert victim.is_file() and victim.read_bytes() == b"do-not-delete"

    # Case 3 (positive control): regular stale PNG inside export_dir with valid project_npv is cleared.
    symlink_png.unlink()
    stale_png = export_dir / "npv_distribution_project_npv.png"
    stale_png.write_bytes(b"stale-chart")
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(scenario_file),
                "export_dir": str(export_dir),
                "write_artifacts": True,
                "emit_all": True,
                "validation_mode": "off",
                "capital_risk_report": {"npv_metric": "project_npv"},
            }
        )
    )
    assert not stale_png.exists()


def test_find_b04b_17_wind_failure_cleans_temp_patched_scenarios_and_resource_assurance_widens_catch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Wind ingestion failures unlink earlier patched YAML; resource_assurance survives non-OSError re-read."""
    # Part 1: Wind failure after resource_overrides created a temp .patched.yaml file.
    scenario_file = tmp_path / "lender.yaml"
    scenario_file.write_text(LENDER_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    minted_temp = tmp_path / "resource_override.patched.yaml"
    minted_temp.write_text(scenario_file.read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setattr(
        rfp,
        "_apply_resource_overrides_to_scenario",
        lambda **_kw: minted_temp,
    )
    with pytest.raises(SystemExit) as exc_info:
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(scenario_file),
                    "export_dir": str(tmp_path / "out"),
                    "write_artifacts": False,
                    "emit_all": False,
                    "validation_mode": "off",
                    "resource_overrides": {"uncertainty": {"p50_haircut_pct": 0.05}},
                    "wind_assessment_json": str(tmp_path / "does_not_exist.json"),
                }
            )
        )
    assert exc_info.value.code == 1
    assert not minted_temp.exists(), "Wind ingestion failure leaked temp patched YAML"
    capsys.readouterr()

    # Also cover WindAdapterDriftError branch cleanup.
    from wind_resource.cashflow_adapter import WindAdapterDriftError

    minted_drift = tmp_path / "drift_override.patched.yaml"
    minted_drift.write_text(scenario_file.read_text(encoding="utf-8"), encoding="utf-8")
    wind_json = tmp_path / "wind.json"
    wind_json.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        rfp,
        "_apply_resource_overrides_to_scenario",
        lambda **_kw: minted_drift,
    )

    def _raise_drift(**_kw: Any) -> Path:
        raise WindAdapterDriftError(
            field="net_aep_mwh",
            wind_value=100.0,
            scenario_value=120.0,
            drift_pct=20.0,
            tolerance_pct=5.0,
            mode="strict",
        )

    monkeypatch.setattr(rfp, "_apply_wind_to_scenario", _raise_drift)
    with pytest.raises(SystemExit) as drift_exc:
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(scenario_file),
                    "export_dir": str(tmp_path / "out2"),
                    "write_artifacts": False,
                    "emit_all": False,
                    "validation_mode": "off",
                    "resource_overrides": {"uncertainty": {"p50_haircut_pct": 0.05}},
                    "wind_assessment_json": str(wind_json),
                }
            )
        )
    assert drift_exc.value.code == 1
    assert not minted_drift.exists(), "WindAdapterDriftError leaked temp patched YAML"
    capsys.readouterr()

    # Part 2: Non-OSError (yaml.YAMLError) during resource_assurance re-read does not abort after figures.
    _install_fast_pipeline_stubs(monkeypatch)
    monkeypatch.setattr(
        rfp,
        "load_scenario_config",
        lambda _path: (_ for _ in ()).throw(yaml.YAMLError("corrupt yaml on re-read")),
    )
    export_dir = tmp_path / "ra_out"
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(scenario_file),
                "export_dir": str(export_dir),
                "write_artifacts": True,
                "emit_all": True,
                "validation_mode": "off",
            }
        )
    )
    out = json.loads(capsys.readouterr().out)
    assert (export_dir / "kpis.json").is_file()
    assert (export_dir / "summary.json").is_file()
    ra = out["resource_assurance"]
    assert ra["status"] == "unavailable"
    assert "YAMLError" in ra["reason"]
    assert ra["lender_reliance_granted"] is False
