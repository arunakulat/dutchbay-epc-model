"""Client script for the guided run intake wizard (#2541)."""

RUN_INTAKE_WIZARD_SCRIPT = r"""
const D = JSON.parse(document.getElementById('intake').textContent);
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const fmt = v => Array.isArray(v) ? v.join(', ') :
  (v && typeof v === 'object' && v.path) ? v.path : String(v);

let stepIndex = 0;
let steps = [];
let wizardReady = false;
let pendingDeletePlan = null;
let selectedScenarioFile = '';
const yamlFieldValues = {};
const evidenceRowValues = {};
const annGateAnswers = {};
const fieldAnswers = {};
const stepDrafts = Object.create(null);
let siteCoordinatesMemory = null;
const housekeepingSelected = new Set();
D.liveAssistant = !!D.intake_assistant_mode;

function scenarioSelect() {
  return document.getElementById('scenario');
}

function currentScenarioFile() {
  const sel = scenarioSelect();
  if (sel && sel.value) return sel.value;
  return selectedScenarioFile;
}

function scenario() {
  const file = currentScenarioFile();
  if (!file || file === '__new__') return null;
  return D.scenarios.find(s => s.file === file) || null;
}

function glossaryHtml(keys) {
  const g = D.glossary || {};
  return (keys || []).map(k => g[k] ? `<dt>${esc(k)}</dt><dd>${esc(g[k])}</dd>` : '').join('');
}

function contractQuestion(f) {
  return (D.contract_questions[currentScenarioFile()] || {})[f.id];
}

function isAsked(f) {
  return !f.by_contract || Boolean(contractQuestion(f));
}

function buildSteps() {
  const s = scenario();
  const list = [{ id: 'welcome', title: 'Before you start', kind: 'welcome' }];
  list.push({ id: 'scenario', title: 'Choose your project file', kind: 'scenario' });
  if (s) {
    (s.yaml_full_sections || []).forEach((sec, i) => {
      list.push({
        id: 'yaml-' + i,
        title: 'Project data: ' + sec.title,
        kind: 'yaml',
        yamlIndex: i,
      });
    });
    if (s.needs_site_coordinates) {
      list.push({ id: 'site', title: 'Site map coordinates', kind: 'site' });
    }
    list.push({ id: 'ann', title: 'Cost and compliance evidence', kind: 'ann' });
    for (const sec of D.sections) {
      if (!D.fields.some(f => f.section === sec.id && isAsked(f))) continue;
      list.push({
        id: 'fields-' + sec.id,
        title: 'Your inputs: ' + sec.label,
        kind: 'fields',
        sectionId: sec.id,
      });
    }
  }
  list.push({ id: 'housekeeping', title: 'Remove old scenario files (optional)', kind: 'housekeeping' });
  list.push({ id: 'finish', title: 'Save your completed form', kind: 'finish' });
  return list;
}

function esc(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function cssEscape(s) {
  if (typeof window !== 'undefined' && window.CSS && typeof window.CSS.escape === 'function') {
    return window.CSS.escape(String(s));
  }
  return String(s).replace(/[^a-zA-Z0-9_-]/g, ch => '\\' + ch);
}

function csrfHeaders() {
  const meta = document.querySelector('meta[name="run-intake-csrf"]');
  const headers = { 'Content-Type': 'application/json' };
  if (meta && meta.content) headers['X-Run-Intake-Token'] = meta.content;
  return headers;
}

function plainFmt(s) {
  return esc(s).replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

function draftRowValueAnywhere(id) {
  if (!id) return undefined;
  for (const bag of Object.values(stepDrafts)) {
    if (bag && bag.rows && Object.prototype.hasOwnProperty.call(bag.rows, id)) {
      return bag.rows[id];
    }
  }
  return undefined;
}

function savedRowValue(id, cur, cache, draft) {
  if (id && draft && Object.prototype.hasOwnProperty.call(draft, id)) return draft[id];
  const any = draftRowValueAnywhere(id);
  if (any !== undefined) return any;
  if (id && cache && Object.prototype.hasOwnProperty.call(cache, id)) return cache[id];
  return cur;
}

function mergedFieldOverrides() {
  const yaml = { ...yamlFieldValues };
  const evidence = { ...evidenceRowValues };
  for (const bag of Object.values(stepDrafts)) {
    if (!bag || !bag.rows) continue;
    for (const [k, v] of Object.entries(bag.rows)) {
      if (/^RT-\d+\|/.test(k) || k.includes('|RT-')) evidence[k] = v;
      else yaml[k] = v;
    }
  }
  return { yaml, evidence };
}

function gridPoiControl(id, saved, inputClass) {
  const options = D.grid_poi_options || [];
  let html = '<select class="row-val-input grid-poi ' + inputClass + '" data-row-id="' + esc(id) + '">';
  const known = options.some(o => o.label === saved || o.display === saved);
  if (saved && !known) {
    html += '<option value="' + esc(saved) + '" selected>Current file: ' + esc(saved) + '</option>';
  }
  for (const o of options) {
    const val = o.label;
    const sel = (saved === o.label || saved === o.display) ? ' selected' : '';
    html += '<option value="' + esc(val) + '"' + sel + '>' + esc(o.display || o.label) + '</option>';
  }
  html += '<option value="__new_grid_poi__">Add a grid POI…</option>';
  html += '</select>';
  html += '<div class="grid-poi-adder" hidden></div>';
  return html;
}

function turbineModelControl(id, saved, inputClass) {
  const curves = D.power_curves || [];
  let html = '<select class="row-val-input turbine-model ' + inputClass + '" data-row-id="' + esc(id) + '">';
  const known = curves.some(c => c.label === saved || c.key === saved || c.model === saved);
  if (saved && !known) {
    html += '<option value="' + esc(saved) + '" selected>Current file: ' + esc(saved) + '</option>';
  }
  for (const c of curves) {
    const sel = (saved === c.label || saved === c.model || saved === c.key) ? ' selected' : '';
    html += '<option value="' + esc(c.key) + '"' + sel + '>' + esc(c.label) + '</option>';
  }
  html += '<option value="__new_power_curve__">Add a power curve (upload or library search)…</option>';
  html += '</select>';
  html += '<div class="curve-adder" hidden></div>';
  return html;
}

function curveAdderHtml() {
  return '<p class="muted">Upload points from a spec sheet, fetch a named turbine from the open library, '
    + 'or pick an existing entry (including external-only entries from the private OEM extract).</p>'
    + '<label>How to add it <select class="curve-mode"><option value="upload">Upload wind speed and power (CSV)</option>'
    + '<option value="library">Search the open turbine library</option></select></label>'
    + '<label>Key <input class="curve-key" placeholder="custom_turbine_10mw"></label>'
    + '<label>Manufacturer <input class="curve-mfr" placeholder="Manufacturer"></label>'
    + '<label>Model <input class="curve-model" placeholder="Model 10.0"></label>'
    + '<label>Rated kW <input class="curve-rated" type="number" placeholder="10000"></label>'
    + '<label class="curve-upload">CSV (wind_speed_ms,power_kw[,thrust_coefficient])<br><input class="curve-file" type="file" accept=".csv,text/csv"></label>'
    + '<label class="curve-library" hidden>Library turbine type <input class="curve-type" placeholder="E-141/4200"></label>'
    + '<label class="curve-library" hidden>Hub height (m) <input class="curve-hub-height" type="number" placeholder="120"></label>'
    + '<button type="button" class="curve-save">Save curve and select it</button>'
    + '<p class="curve-status muted"></p>';
}

function parseCurveCsv(text) {
  const ws = [];
  const power = [];
  const ct = [];
  let hasCt = null;
  for (const line of String(text).split(/\r?\n/)) {
    const t = line.trim();
    if (!t || t.startsWith('#') || t.toLowerCase().startsWith('wind')) continue;
    const parts = t.split(/[,;\s]+/);
    if (parts.length < 2 || parts.length > 3) {
      throw new Error('Malformed curve CSV row: ' + t);
    }
    const a = Number(parts[0]);
    const b = Number(parts[1]);
    if (!Number.isFinite(a) || !Number.isFinite(b)) {
      throw new Error('Non-numeric curve CSV row: ' + t);
    }
    const rowHasCt = parts.length === 3;
    if (hasCt === null) hasCt = rowHasCt;
    else if (hasCt !== rowHasCt) throw new Error('Inconsistent column count in curve CSV: ' + t);
    ws.push(a);
    power.push(b);
    if (rowHasCt) {
      const c = Number(parts[2]);
      if (!Number.isFinite(c)) throw new Error('Non-numeric thrust coefficient row: ' + t);
      ct.push(c);
    }
  }
  const out = { wind_speeds_ms: ws, power_kw: power };
  if (hasCt) out.thrust_coeffs = ct;
  return out;
}

function gridPoiAdderHtml() {
  return '<p class="muted">Add a connection point label (stored in outputs/run_intake/grid_poi_user.yaml).</p>'
    + '<label>Label <input class="grid-poi-label" placeholder="220 kV Grid Substation"></label>'
    + '<label>Voltage kV (optional) <input class="grid-poi-kv" type="number" placeholder="220"></label>'
    + '<button type="button" class="grid-poi-save">Save POI and select it</button>'
    + '<p class="grid-poi-status muted"></p>';
}

function wireGridPoiAdders(root) {
  $$('.grid-poi', root).forEach(sel => {
    const box = sel.parentElement.querySelector('.grid-poi-adder');
    const sync = () => {
      if (!box) return;
      if (sel.value === '__new_grid_poi__') {
        if (!box.dataset.ready) {
          box.innerHTML = gridPoiAdderHtml();
          box.dataset.ready = '1';
          box.querySelector('.grid-poi-save').addEventListener('click', () => saveNewGridPoi(sel, box));
        }
        box.hidden = false;
      } else {
        box.hidden = true;
      }
    };
    sel.addEventListener('change', sync);
    sync();
  });
}

async function saveNewGridPoi(sel, box) {
  const status = box.querySelector('.grid-poi-status');
  const label = box.querySelector('.grid-poi-label').value.trim();
  const kvRaw = box.querySelector('.grid-poi-kv').value.trim();
  if (!label) { status.textContent = 'Enter a label first.'; return; }
  const body = { label };
  if (kvRaw) body.voltage_kv = Number(kvRaw);
  status.textContent = 'Saving…';
  try {
    const res = await fetch('/api/grid-poi/add', {
      method: 'POST',
      headers: csrfHeaders(),
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not save grid POI');
    D.grid_poi_options = D.grid_poi_options || [];
    D.grid_poi_options.push({ key: data.key, label: data.label, display: data.display });
    const opt = document.createElement('option');
    opt.value = data.label;
    opt.textContent = data.display || data.label;
    sel.insertBefore(opt, sel.querySelector('option[value="__new_grid_poi__"]'));
    sel.value = data.label;
    sel.dispatchEvent(new Event('input', { bubbles: true }));
    box.hidden = true;
    status.textContent = 'Saved as ' + data.key + '.';
  } catch (err) {
    status.textContent = err.message;
  }
}

function wireCurveAdders(root) {
  $$('.turbine-model', root).forEach(sel => {
    const box = sel.parentElement.querySelector('.curve-adder');
    const sync = () => {
      if (!box) return;
      if (sel.value === '__new_power_curve__') {
        if (!box.dataset.ready) {
          box.innerHTML = curveAdderHtml();
          box.dataset.ready = '1';
          box.querySelector('.curve-mode').addEventListener('change', () => {
            const lib = box.querySelector('.curve-mode').value === 'library';
            box.querySelectorAll('.curve-library').forEach(el => { el.hidden = !lib; });
            box.querySelector('.curve-upload').hidden = lib;
          });
          box.querySelector('.curve-save').addEventListener('click', () => saveNewCurve(sel, box));
        }
        box.hidden = false;
      } else {
        box.hidden = true;
      }
    };
    sel.addEventListener('change', sync);
    sync();
  });
}

async function saveNewCurve(sel, box) {
  const status = box.querySelector('.curve-status');
  const mode = box.querySelector('.curve-mode').value;
  const body = {
    mode,
    key: box.querySelector('.curve-key').value.trim(),
    manufacturer: box.querySelector('.curve-mfr').value.trim(),
    model: box.querySelector('.curve-model').value.trim(),
    rated_capacity_kw: Number(box.querySelector('.curve-rated').value),
  };
  if (mode === 'library') {
    body.turbine_type = box.querySelector('.curve-type').value.trim();
    const hhRaw = box.querySelector('.curve-hub-height').value.trim();
    if (!body.turbine_type) {
      status.textContent = 'Enter the library turbine type (e.g. E-141/4200) first.';
      return;
    }
    if (!hhRaw) {
      status.textContent = 'Enter the hub height (m) first.';
      return;
    }
    body.hub_height_m = Number(hhRaw);
  } else {
    const file = box.querySelector('.curve-file').files[0];
    if (!file) { status.textContent = 'Choose a CSV file first.'; return; }
    let parsed;
    try {
      parsed = parseCurveCsv(await file.text());
    } catch (err) {
      status.textContent = err.message;
      return;
    }
    body.wind_speeds_ms = parsed.wind_speeds_ms;
    body.power_kw = parsed.power_kw;
    if (parsed.thrust_coeffs) body.thrust_coeffs = parsed.thrust_coeffs;
  }
  status.textContent = 'Saving…';
  try {
    const res = await fetch('/api/power-curve/add', {
      method: 'POST',
      headers: csrfHeaders(),
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not save the curve');
    D.power_curves = D.power_curves || [];
    D.power_curves.push({ key: data.key, label: data.label, model: body.model, manufacturer: body.manufacturer });
    const opt = document.createElement('option');
    opt.value = data.key;
    opt.textContent = data.label;
    sel.insertBefore(opt, sel.querySelector('option[value="__new_power_curve__"]'));
    sel.value = data.key;
    sel.dispatchEvent(new Event('input', { bubbles: true }));
    box.hidden = true;
    status.textContent = 'Saved as ' + data.key + '.';
  } catch (err) {
    status.textContent = err.message;
  }
}

function renderValueCell(row, cache, inputClass, draft) {
  const kind = row.value_class || 'real';
  const editable = row.editable !== false && kind !== 'calculated';
  const cur = row.current_value != null ? String(row.current_value) : '';
  if (!editable) {
    return '<td><code>' + esc(cur) + '</code></td><td>' + esc(kind) + '</td>'
      + '<td class="provenance">' + plainFmt(row.provenance || '') + '</td>'
      + '<td class="muted">Calculated — cannot edit</td>';
  }
  const id = row.row_id || '';
  const saved = savedRowValue(id, cur, cache, draft);
  if ((row.path || '').endsWith('project.grid_poi') || (row.yaml_path || '').endsWith('project.grid_poi')) {
    return '<td><code>' + esc(cur) + '</code></td><td>' + esc(kind) + '</td>'
      + '<td class="provenance">' + plainFmt(row.provenance || '') + '</td><td>'
      + gridPoiControl(id, saved, inputClass)
      + '</td>';
  }
  if ((row.path || '').endsWith('turbine.model') || (row.yaml_path || '').endsWith('turbine.model')) {
    return '<td><code>' + esc(cur) + '</code></td><td>' + esc(kind) + '</td>'
      + '<td class="provenance">' + plainFmt(row.provenance || '') + '</td><td>'
      + turbineModelControl(id, saved, inputClass)
      + '</td>';
  }
  return '<td><code>' + esc(cur) + '</code></td><td>' + esc(kind) + '</td>'
    + '<td class="provenance">' + plainFmt(row.provenance || '') + '</td><td>'
    + '<input class="row-val-input ' + inputClass + '" data-row-id="' + esc(id) + '" value="' + esc(saved) + '">'
    + '</td>';
}

function renderEditableRowsTable(rows, inputClass, draft) {
  if (!rows || !rows.length) return '';
  let html = '<div class="table-wrap"><table class="checklist editable-grid"><thead><tr>'
    + '<th>Where</th><th>What this field means</th><th>Current in file</th><th>Kind</th>'
    + '<th>How this value is set</th><th>Your value</th>'
    + '</tr></thead><tbody>';
  const cache = inputClass === 'yaml-row-input' ? yamlFieldValues : evidenceRowValues;
  for (const row of rows) {
    html += '<tr><td>' + esc((row.member ? row.member + ' — ' : '') + (row.where || row.path || ''))
      + '</td><td class="explain">' + plainFmt(row.explanation || row.what_it_is || '')
      + '</td>';
    html += renderValueCell(row, cache, inputClass, draft);
    html += '</tr>';
  }
  return html + '</tbody></table></div>';
}

function renderYamlSection(sec, stepId) {
  const draft = stepId ? (stepDrafts[stepId] || null) : null;
  let html = '<p class="muted">Change <strong>real</strong> or <strong>synthetic</strong> values in the table. '
    + '<strong>Calculated</strong> rows are read-only. Raw YAML is below for reference.</p>';
  html += renderEditableRowsTable(sec.editable_rows || [], 'yaml-row-input', draft);
  const text = (sec.pages || []).join('');
  html += '<details><summary>Raw YAML text</summary><pre class="yaml-src">' + esc(text) + '</pre></details>';
  return html;
}

function renderAnnGate(q, annDraft) {
  const mem = annGateAnswers[q.decision_id] || {};
  const draft = annDraft && annDraft.gates && annDraft.gates[q.decision_id] ? annDraft.gates[q.decision_id] : mem;
  let html = '<div class="row ann-gate" data-decision-id="' + esc(q.decision_id) + '">';
  html += '<h3 class="gate-title">' + esc(q.title_plain || '') + '</h3>';
  html += '<p class="muted">' + plainFmt(q.plain_intro || '') + '</p>';
  html += '<p class="asks"><strong>Summary question:</strong> ' + esc(q.decision_question || '') + '</p>';
  if ((q.evidence_checklist || []).length) {
    html += renderEditableRowsTable(q.evidence_checklist, 'evidence-row-input', annDraft && annDraft.rows);
  }
  if (q.glossary_refs && q.glossary_refs.length) {
    html += '<details><summary>Terms explained</summary><dl>' + glossaryHtml(q.glossary_refs) + '</dl></details>';
  }
  html += '<p class="muted"><strong>Gate-level note</strong> (overall evidence location or comment)</p>';
  html += '<textarea class="ans" rows="2" placeholder="Overall note for this gate">' + esc(draft.answer || '') + '</textarea>';
  html += '<input class="path" placeholder="Optional: main evidence file path" value="' + esc(draft.path || '') + '">';
  html += '<input class="sha" placeholder="Optional: SHA-256 fingerprint (64 characters)" value="' + esc(draft.sha256 || '') + '">';
  html += '</div>';
  return html;
}

function mountScenarioSelect(host) {
  const sel = scenarioSelect();
  if (sel) {
    sel.hidden = false;
    host.appendChild(sel);
  }
}

function parkChrome() {
  const cs = $('#chrome-storage');
  for (const id of ['scenario', 'ann-storage', 'fields-root', 'site-panel', 'finish-panel']) {
    const el = document.getElementById(id);
    if (el && el.parentElement !== cs) cs.appendChild(el);
    if (el && id !== 'scenario') el.hidden = true;
    if (el && id === 'scenario') el.hidden = true;
  }
}

function readDocument(row) {
  const parts = {};
  $$('.doc', row).forEach(inp => { parts[inp.dataset.part] = inp.value; });
  return parts;
}

function documentAnswer(parts) {
  const answer = { terms: {} };
  for (const [part, raw] of Object.entries(parts)) {
    const text = String(raw).trim();
    if (part.startsWith('terms.')) {
      answer.terms[part.slice(6)] = text === '' ? null : Number(text);
    } else answer[part] = text;
  }
  return answer;
}

function flushAllCatalogFields() {
  const root = $('#fields-root');
  if (!root) return;
  for (const row of $$('.row', root)) {
    const fid = row.dataset.id;
    if (!fid) continue;
    const st = $('.choices input:checked', row)?.value || 'synthetic';
    fieldAnswers[fid] = {
      status: st,
      val: $('.val', row) ? $('.val', row).value : '',
      path: $('.path', row) ? $('.path', row).value : '',
      sha: $('.sha', row) ? $('.sha', row).value : '',
      doc: readDocument(row),
    };
  }
}

function applyCatalogFieldMemory() {
  const root = $('#fields-root');
  if (!root) return;
  for (const row of $$('.row', root)) {
    const mem = fieldAnswers[row.dataset.id];
    if (!mem) continue;
    const radio = row.querySelector('.choices input[value="' + cssEscape(mem.status) + '"]');
    if (radio) radio.checked = true;
    if (mem.val !== undefined && $('.val', row)) $('.val', row).value = mem.val;
    if (mem.path !== undefined && $('.path', row)) $('.path', row).value = mem.path;
    if (mem.sha !== undefined && $('.sha', row)) $('.sha', row).value = mem.sha;
    $$('.doc', row).forEach(inp => {
      if (mem.doc && mem.doc[inp.dataset.part] !== undefined) inp.value = mem.doc[inp.dataset.part];
    });
    const f = D.fields.find(x => x.id === row.dataset.id);
    if (f) {
      const ch = $('.choices', row);
      const prov = ch && ch.querySelector('input[value="provided"]')?.checked;
      const ctl = $('.ctl', row);
      if (f.kind === 'choice' || f.kind === 'bool') {
        const sel = $('.val', ctl);
        if (sel) sel.disabled = !prov;
      } else if (ctl) ctl.hidden = !prov;
    }
  }
}

function captureRowInputs(root, selector, into) {
  if (!root) return;
  $$(selector, root).forEach(inp => {
    const id = inp.getAttribute('data-row-id') || inp.dataset.rowId;
    if (id) into[id] = inp.value;
  });
}

function rememberRowDraft(stepId, root, selector, globalCache) {
  if (!stepId) return;
  const bag = stepDrafts[stepId] || (stepDrafts[stepId] = {});
  const rows = bag.rows || (bag.rows = {});
  captureRowInputs(root, selector, rows);
  for (const [k, v] of Object.entries(rows)) globalCache[k] = v;
}

function rememberAnnDraft(stepId, store) {
  if (!stepId || !store) return;
  const bag = stepDrafts[stepId] || (stepDrafts[stepId] = {});
  const gates = bag.gates || (bag.gates = {});
  $$('.ann-gate', store).forEach(block => {
    const id = block.dataset.decisionId;
    if (!id) return;
    const entry = {
      answer: $('.ans', block) ? $('.ans', block).value : '',
      path: $('.path', block) ? $('.path', block).value : '',
      sha256: $('.sha', block) ? $('.sha', block).value : '',
    };
    gates[id] = entry;
    annGateAnswers[id] = entry;
  });
  rememberRowDraft(stepId, store, '.evidence-row-input', evidenceRowValues);
}

function fieldRowById(fid) {
  for (const row of $$('#fields-root .row')) {
    if (row.dataset.id === fid) return row;
  }
  return null;
}

function flushCurrentStep() {
  if (!steps.length) return;
  const step = steps[stepIndex];
  if (!step) return;
  const host = $('#wizard-body');
  if (step.kind === 'yaml') {
    rememberRowDraft(step.id, host, '.yaml-row-input', yamlFieldValues);
  }
  if (step.kind === 'ann') {
    const store = $('#ann-storage');
    rememberAnnDraft(step.id, store);
  }
  if (step.kind === 'site') {
    const lat = $('#site-lat');
    const lon = $('#site-lon');
    if (lat && lon) {
      siteCoordinatesMemory = { latitude: lat.value, longitude: lon.value };
    }
  }
  if (step.kind === 'housekeeping') {
    housekeepingSelected.clear();
    $$('.del-scenario:checked', host).forEach(cb => housekeepingSelected.add(cb.value));
  }
  if (step.kind === 'scenario') {
    const sel = scenarioSelect();
    if (sel && sel.value) selectedScenarioFile = sel.value;
  }
  flushAllCatalogFields();
}

function navigateStep(delta) {
  try {
    const leaving = steps[stepIndex];
    flushCurrentStep();
    const curId = leaving && leaving.id;
    steps = buildSteps();
    let base = stepIndex;
    if (curId) {
      const at = steps.findIndex(s => s.id === curId);
      if (at >= 0) base = at;
    }
    stepIndex = Math.max(0, Math.min(base + delta, steps.length - 1));
    paintStep();
    safeUpdate();
  } catch (err) {
    const w = document.getElementById('js-warn');
    if (w) { w.hidden = false; w.textContent = 'Could not change step: ' + err.message; }
    console.error(err);
  }
}

function safeUpdate() {
  try {
    update();
  } catch (err) {
    console.error('update failed', err);
  }
}

function paintStep() {
  if (!steps.length) {
    steps = buildSteps();
  }
  if (stepIndex >= steps.length) stepIndex = steps.length - 1;
  if (stepIndex < 0) stepIndex = 0;
  const step = steps[stepIndex];
  if (!step) return;
  $('#step-title').textContent = step.title;
  $('#step-counter').textContent = 'Step ' + (stepIndex + 1) + ' of ' + steps.length;
  const prevBtn = $('#prev');
  if (prevBtn) prevBtn.disabled = stepIndex === 0;
  const nextBtn = $('#next');
  if (nextBtn) {
    nextBtn.textContent = stepIndex === steps.length - 1 ? 'Finish (save)' : 'Continue';
    nextBtn.disabled = !wizardReady;
  }
  renderStepContent(step);
}

function renderStepContent(step) {
  parkChrome();
  const host = $('#wizard-body');
  host.innerHTML = '';
  const s = scenario();
  if (step.kind === 'welcome') {
    host.innerHTML = '<p>This form collects <strong>your project choices</strong> and <strong>evidence notes</strong> '
      + 'before a technical run. No programming knowledge is required.</p><ul class="muted">'
      + '<li>Use <strong>Continue</strong> and <strong>Back</strong> to move through every section in order.</li>'
      + '<li>&ldquo;Placeholder test value&rdquo; means software testing data — not a real project number.</li>'
      + '<li>Filling this form does not make outputs bankable or lender-ready.</li></ul>'
      + '<details><summary>Glossary of abbreviations</summary><dl>'
      + glossaryHtml(Object.keys(D.glossary || {})) + '</dl></details>';
    return;
  }
  if (step.kind === 'scenario') {
    host.innerHTML = '<p class="muted">Pick the scenario that matches this run. The '
      + 'Integrated multi-SPV bundle line includes all member files in the following steps.</p>';
    mountScenarioSelect(host);
    if (s) {
      const p = document.createElement('p');
      p.innerHTML = '<strong>' + esc(s.name || '') + '</strong><br><span class="muted">' + esc(s.location || '') + '</span>';
      host.appendChild(p);
    }
    return;
  }
  if (step.kind === 'yaml') {
    if (!s) {
      host.innerHTML = '<p class="warn">No scenario selected. Go <strong>Back</strong> to '
        + '&ldquo;Choose your project file&rdquo; and pick a file from the list.</p>';
      return;
    }
    const sec = s.yaml_full_sections[step.yamlIndex];
    if (!sec) {
      host.innerHTML = '<p class="warn">This YAML section is missing from the saved page data. '
        + 'Restart the intake assistant and try again.</p>';
      return;
    }
    host.innerHTML = renderYamlSection(sec, step.id);
    wireCurveAdders(host);
    wireGridPoiAdders(host);
    return;
  }
  if (step.kind === 'site') {
    $('#site-panel').hidden = false;
    host.appendChild($('#site-panel'));
    if (siteCoordinatesMemory) {
      const lat = $('#site-lat');
      const lon = $('#site-lon');
      if (lat) lat.value = siteCoordinatesMemory.latitude || '';
      if (lon) lon.value = siteCoordinatesMemory.longitude || '';
    }
    return;
  }
  if (step.kind === 'ann') {
    const store = $('#ann-storage');
    const qs = D.questions[currentScenarioFile()] || [];
    if (!qs.length) {
      host.innerHTML = '<p>All evidence gates are already marked complete on this scenario file.</p>';
      return;
    }
    const annDraft = stepDrafts[step.id] || null;
    if (!store.dataset.builtFor || store.dataset.builtFor !== currentScenarioFile()) {
      store.innerHTML = qs.map(q => renderAnnGate(q, annDraft)).join('');
      store.dataset.builtFor = currentScenarioFile();
    }
    store.hidden = false;
    host.appendChild(store);
    return;
  }
  if (step.kind === 'fields') {
    const sec = D.sections.find(x => x.id === step.sectionId);
    if (sec) {
      const intro = document.createElement('p');
      intro.className = 'muted';
      intro.textContent = sec.help || '';
      host.appendChild(intro);
    }
    const root = $('#fields-root');
    root.hidden = false;
    $$('.row', root).forEach(row => {
      row.hidden = row.dataset.section !== step.sectionId;
    });
    applyCatalogFieldMemory();
    host.appendChild(root);
    return;
  }
  if (step.kind === 'housekeeping') {
    host.innerHTML = '<p class="warn"><strong>Careful:</strong> only tick obsolete copies you are sure you do not need. '
      + 'Protected scenarios cannot be selected. This changes files on this computer only — not GitHub until you commit.</p>'
      + '<p class="muted">Review the list on the next screen before confirming.</p>';
    const box = document.createElement('div');
    box.className = 'delete-checks';
    const prot = new Set(D.protected_scenarios || []);
    for (const name of (D.scenario_order || [])) {
      const label = document.createElement('label');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'del-scenario';
      cb.value = name;
      if (prot.has(name)) { cb.disabled = true; label.className = 'muted'; }
      if (housekeepingSelected.has(name)) cb.checked = true;
      label.append(cb, document.createTextNode(' ' + name + (prot.has(name) ? ' (protected)' : '')));
      box.appendChild(label);
    }
    host.appendChild(box);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'btn-remove-selected';
    btn.textContent = 'Review removal…';
    btn.disabled = true;
    host.appendChild(btn);
    box.addEventListener('change', () => {
      btn.disabled = !$$('.del-scenario:checked', box).length;
    });
    btn.addEventListener('click', startDeleteReview);
    if (!D.liveAssistant) {
      const p = document.createElement('p');
      p.className = 'warn';
      p.innerHTML = 'To remove files with confirm buttons (no JSON files), run: '
        + '<code>bash scripts/serve_run_intake.sh</code>';
      host.appendChild(p);
    }
    return;
  }
  if (step.kind === 'finish') {
    const panel = $('#finish-panel');
    panel.hidden = false;
    host.appendChild(panel);
    safeUpdate();
    return;
  }
}

function showStep() {
  steps = buildSteps();
  paintStep();
}

function parse(f, raw) {
  const t = (raw || '').trim();
  if (f.kind === 'number' || f.kind === 'rate') return t === '' ? null : Number(t);
  if (f.kind === 'integer') return t === '' ? null : (Number.isInteger(Number(t)) ? Number(t) : t);
  if (f.kind === 'bool') return t === 'true' ? true : (t === 'false' ? false : null);
  if (f.kind === 'range') return t.split(',').map(x => Number(x.trim()));
  return t;
}

function submission() {
  flushAllCatalogFields();
  const merged = mergedFieldOverrides();
  const s = scenario();
  const pre = s ? (D.prefill[s.file] || {}) : {};
  const answers = {};
  for (const f of D.fields) {
    const mem = isAsked(f) ? fieldAnswers[f.id] : null;
    const row = isAsked(f) ? fieldRowById(f.id) : null;
    const st = mem ? mem.status : ((row && $('.choices input:checked', row)?.value) || 'synthetic');
    let value = f.synthetic;
    if (st === 'from_scenario') value = pre[f.id];
    if (st === 'not_available') value = 'not_available';
    if (st === 'provided') {
      const pathVal = mem ? mem.path : ($('.path', row) ? $('.path', row).value : '');
      const shaVal = mem ? mem.sha : ($('.sha', row) ? $('.sha', row).value : '');
      const rawVal = mem ? mem.val : ($('.val', row) ? $('.val', row).value : '');
      if (f.kind === 'document') value = documentAnswer((mem && mem.doc) || readDocument(row));
      else value = f.kind === 'evidence'
        ? { path: String(pathVal).trim(), sha256: String(shaVal).trim() }
        : parse(f, rawVal);
    }
    answers[f.id] = { status: st, value };
  }
  const ann = {};
  const qs = D.questions[currentScenarioFile()] || [];
  const annRoot = $('#ann-storage') || document;
  for (const q of qs) {
    const mem = annGateAnswers[q.decision_id];
    const block = $('.ann-gate[data-decision-id="' + cssEscape(q.decision_id) + '"]', annRoot);
    const fromDom = block ? {
      answer: ($('.ans', block) && $('.ans', block).value.trim()) || '',
      path: ($('.path', block) && $('.path', block).value.trim()) || '',
      sha256: ($('.sha', block) && $('.sha', block).value.trim()) || '',
    } : { answer: '', path: '', sha256: '' };
    const e = mem ? {
      answer: (mem.answer || '').trim(),
      path: (mem.path || '').trim(),
      sha256: (mem.sha256 || '').trim(),
    } : fromDom;
    if (e.answer || e.path || e.sha256) ann[q.decision_id] = e;
  }
  let site_coordinates = null;
  if (s && s.needs_site_coordinates) {
    let latRaw = $('#site-lat') ? $('#site-lat').value : '';
    let lonRaw = $('#site-lon') ? $('#site-lon').value : '';
    if (siteCoordinatesMemory) {
      latRaw = latRaw || siteCoordinatesMemory.latitude;
      lonRaw = lonRaw || siteCoordinatesMemory.longitude;
    }
    const lat = Number(latRaw);
    const lon = Number(lonRaw);
    if (Number.isFinite(lat) && Number.isFinite(lon)) site_coordinates = { latitude: lat, longitude: lon };
  }
  return {
    schema: D.submission_schema,
    catalog_sha256: D.catalog_sha256,
    scenario: s ? { mode: 'existing', file: s.file } : { mode: 'new' },
    answers,
    ann_answers: ann,
    site_coordinates,
    evidence_row_values: merged.evidence,
    yaml_field_values: merged.yaml,
    step_drafts: { ...stepDrafts },
  };
}

function update() {
  const ta = $('#out');
  if (ta) ta.value = JSON.stringify(submission(), null, 2);
}

function download() {
  flushCurrentStep();
  update();
  const blob = new Blob([$('#out').value + '\n'], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'run_intake.submission.json';
  a.click();
}

async function finishIntake() {
  flushCurrentStep();
  update();
  download();
  const status = document.getElementById('finish-status');
  const nextBtn = document.getElementById('next');
  if (!D.liveAssistant) {
    if (status) {
      status.textContent = 'Downloaded. To save on this computer automatically, restart using '
        + 'bash scripts/serve_run_intake.sh and press Finish again.';
    }
    return;
  }
  if (status) status.textContent = 'Saving on this computer and building the intake record…';
  if (nextBtn) nextBtn.disabled = true;
  try {
    const res = await fetch('/api/intake/finish', {
      method: 'POST',
      headers: csrfHeaders(),
      body: $('#out').value,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Could not save');
    if (status) {
      status.innerHTML = '<strong>Saved on this computer.</strong><ul><li>Submission: <code>'
        + esc(data.submission_latest || '') + '</code></li><li>Record: <code>' + esc(data.record_latest || '')
        + '</code></li><li>Archive copies under <code>outputs/run_intake/</code></li></ul>';
    }
    if (nextBtn) nextBtn.textContent = 'Done';
  } catch (err) {
    if (status) status.textContent = 'Could not save: ' + err.message;
    if (nextBtn) nextBtn.disabled = false;
  }
}

async function probeAssistant() {
  if (D.liveAssistant) return;
  try {
    const r = await fetch('/api/health');
    if (r.ok) D.liveAssistant = true;
  } catch (e) { }
}

function plainDeleteList(plan) {
  let html = '<p class="muted">' + esc(plan.remote_main_note || '') + '</p>';
  if (plan.scenario_files && plan.scenario_files.length) {
    html += '<h3>Scenario files on disk</h3><ul>';
    for (const f of plan.scenario_files) html += '<li>scenarios/' + esc(f) + '</li>';
    html += '</ul>';
  }
  if (plan.worktrees && plan.worktrees.length) {
    html += '<h3>Extra working copies</h3><ul>';
    for (const w of plan.worktrees) html += '<li>' + esc(w.path || '') + '</li>';
    html += '</ul>';
  }
  if (plan.local_branches && plan.local_branches.length) {
    html += '<h3>Local git branches</h3><ul>';
    for (const b of plan.local_branches) html += '<li>' + esc(b) + '</li>';
    html += '</ul>';
  }
  if (plan.local_venvs && plan.local_venvs.length) {
    html += '<h3>Python environments in those folders</h3><ul>';
    for (const v of plan.local_venvs) html += '<li>' + esc(v) + '</li>';
    html += '</ul>';
  }
  if (plan.bundle_dependents && plan.bundle_dependents.length) {
    html += '<p class="warn">Cannot delete: bundle scenario(s) still need these files: '
      + plan.bundle_dependents.map(esc).join(', ') + '</p>';
  }
  return html;
}

async function startDeleteReview() {
  if (!D.liveAssistant) {
    alert('Run: bash scripts/serve_run_intake.sh  (from the project folder)');
    return;
  }
  const files = $$('.del-scenario:checked').map(cb => cb.value);
  const res = await fetch('/api/deletion/plan', {
    method: 'POST',
    headers: csrfHeaders(),
    body: JSON.stringify({ scenario_files: files }),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || 'Could not build removal plan');
    return;
  }
  pendingDeletePlan = data.plan;
  $('#delete-screen').hidden = false;
  $('#delete-screen-body').innerHTML = plainDeleteList(data.plan);
  $('#confirm-delete').hidden = false;
  $('#confirm-delete').disabled = !!(data.plan.bundle_dependents && data.plan.bundle_dependents.length);
}

function closeDeleteOverlay(reloadPage) {
  pendingDeletePlan = null;
  $('#delete-screen').hidden = true;
  $('#confirm-delete').hidden = false;
  $('#confirm-delete').disabled = false;
  $('#cancel-delete').hidden = false;
  $('#cancel-delete').textContent = 'Cancel';
  if (reloadPage) window.location.reload();
}

async function confirmDelete() {
  if (!pendingDeletePlan) return;
  $('#confirm-delete').disabled = true;
  const res = await fetch('/api/deletion/apply', {
    method: 'POST',
    headers: csrfHeaders(),
    body: JSON.stringify({
      approval_token: pendingDeletePlan.approval_token,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || 'Removal failed');
    $('#confirm-delete').disabled = false;
    return;
  }
  $('#delete-screen-body').innerHTML = '<p><strong>Removal finished on this computer.</strong></p><ul>'
    + (data.actions || []).map(a => '<li>' + esc(a) + '</li>').join('') + '</ul>'
    + '<p class="muted">Closing this screen and refreshing the page so the scenario list matches disk.</p>'
    + '<p><button type="button" class="primary" id="delete-return">Return to form</button></p>';
  $('#confirm-delete').hidden = true;
  $('#cancel-delete').textContent = 'Close';
  document.getElementById('delete-return').addEventListener('click', () => closeDeleteOverlay(true));
  pendingDeletePlan = null;
  setTimeout(() => closeDeleteOverlay(true), 8000);
}

function cancelDelete() {
  closeDeleteOverlay(false);
}

function wireFieldRows(root) {
  for (const row of $$('.row', root)) {
    const f = D.fields.find(x => x.id === row.dataset.id);
    if (!f) continue;
    const ch = $('.choices', row);
    const ctl = $('.ctl', row);
    const syncCtl = () => {
      const prov = ch && ch.querySelector('input[value="provided"]')?.checked;
      if (f.kind === 'choice' || f.kind === 'bool') {
        const sel = $('.val', ctl);
        if (sel) sel.disabled = !prov;
      } else if (ctl) ctl.hidden = !prov;
      update();
    };
    if (ch) ch.addEventListener('change', syncCtl);
    row.addEventListener('input', update);
    row.addEventListener('change', update);
    syncCtl();
  }
}

function buildFieldRoot() {
  const root = $('#fields-root');
  const s = scenario();
  const pre = s ? (D.prefill[s.file] || {}) : {};
  root.innerHTML = '';
  for (const sec of D.sections) {
    for (const f of D.fields.filter(x => x.section === sec.id && isAsked(x))) {
      const row = document.createElement('div');
      row.className = 'row';
      row.dataset.id = f.id;
      row.dataset.section = sec.id;
      const name = 'st_' + f.id.replace(/[^a-z0-9]/g, '_');
      const hasPre = Object.prototype.hasOwnProperty.call(pre, f.id);
      row.innerHTML = '<div><label></label> <span class="tag"></span></div>'
        + '<p class="plain"></p><p class="asks"></p><p class="calc"></p><p class="calc applies"></p>'
        + '<div class="choices"></div><div class="ctl"></div>';
      row.querySelector('label').textContent = f.label;
      row.querySelector('.tag').textContent = f.unit ? '(' + f.unit + ')' : '';
      if (f.plain_help) row.querySelector('.plain').textContent = f.plain_help;
      row.querySelector('.asks').innerHTML = '<strong>Detail:</strong> ' + esc(f.asks || '');
      row.querySelector('.calc').innerHTML = '<strong>Used for:</strong> ' + esc(f.calculates || '');
      row.querySelector('.applies').innerHTML = '<strong>When it counts:</strong> ' + esc(f.applies || '');
      if (f.register_template) {
        const p = document.createElement('p');
        const a = document.createElement('a');
        p.className = 'calc register-template';
        a.download = f.register_template.file;
        a.href = 'data:text/yaml;charset=utf-8,' + encodeURIComponent(f.register_template.text);
        a.textContent = 'Download the blank file';
        p.append(document.createTextNode(f.register_template.package + '. '), a);
        row.querySelector('.applies').after(p);
      }
      if (f.by_contract) {
        const q = contractQuestion(f);
        const box = document.createElement('div');
        const says = document.createElement('p');
        says.textContent = 'What the contract says: ' + q.clause;
        const list = document.createElement('ol');
        for (const text of q.readings) {
          const li = document.createElement('li');
          li.textContent = text;
          list.appendChild(li);
        }
        box.className = 'present';
        box.append(says, list);
        row.insertBefore(box, row.querySelector('.choices'));
      }
      if (f.is_term && s) {
        const now = document.createElement('p');
        now.className = 'present';
        now.textContent = 'In the scenario now: ' + ((D.present_terms[s.file] || {})[f.id] || '');
        row.insertBefore(now, row.querySelector('.choices'));
      }
      const ch = row.querySelector('.choices');
      const isDoc = f.kind === 'document';
      const says = f.is_review ? D.review_choices : D.document_choices;
      const opts = [['synthetic', isDoc ? says.synthetic
        : f.is_term ? D.term_choices.synthetic
        : 'Keep placeholder test value (' + fmt(f.synthetic) + ')']];
      if (isDoc) opts.push(['not_available', says.not_available]);
      if (hasPre) opts.push(['from_scenario', (f.is_term ? D.term_choices.from_scenario
        : 'Use value from scenario') + ' (' + fmt(pre[f.id]) + ')']);
      opts.push(['provided', isDoc ? says.provided
        : f.kind === 'evidence' ? 'Attach a register file later' : 'Enter my own value']);
      for (const [v, text] of opts) {
        const l = document.createElement('label');
        const r = document.createElement('input');
        r.type = 'radio'; r.name = name; r.value = v; r.checked = v === 'synthetic';
        l.append(r, document.createTextNode(' ' + text));
        ch.appendChild(l);
      }
      const ctl = row.querySelector('.ctl');
      if (f.kind === 'evidence') {
        ctl.innerHTML = '<input class="path" placeholder="File path"><input class="sha" placeholder="SHA-256">';
      } else if (isDoc) {
        for (const [part, text] of f.inputs) {
          const l = document.createElement('label');
          const inp = document.createElement('input');
          inp.className = 'doc'; inp.dataset.part = part;
          l.append(document.createTextNode(text), inp);
          ctl.appendChild(l);
        }
      } else if (f.kind === 'choice' || f.kind === 'bool') {
        const sel = document.createElement('select');
        sel.className = 'val';
        if (f.is_term) {
          const o = document.createElement('option');
          o.value = ''; o.textContent = 'Choose…'; sel.appendChild(o);
        }
        for (const c of (f.kind === 'bool' ? ['true', 'false'] : f.choices)) {
          const o = document.createElement('option');
          o.value = c; o.textContent = c; sel.appendChild(o);
        }
        sel.value = f.is_term ? '' : String(f.synthetic);
        sel.disabled = true;
        ctl.appendChild(sel);
      } else {
        const inp = document.createElement('input');
        inp.className = 'val';
        inp.value = f.is_term ? '' : fmt(f.synthetic);
        ctl.appendChild(inp);
      }
      root.appendChild(row);
    }
  }
  wireFieldRows(root);
  applyCatalogFieldMemory();
}

const scenarioEl = scenarioSelect();
if (scenarioEl) {
  selectedScenarioFile = scenarioEl.value;
  scenarioEl.addEventListener('change', () => {
    flushCurrentStep();
    selectedScenarioFile = scenarioEl.value;
    const annStore = $('#ann-storage');
    if (annStore) { annStore.innerHTML = ''; annStore.dataset.builtFor = ''; }
    Object.keys(annGateAnswers).forEach(k => delete annGateAnswers[k]);
    Object.keys(evidenceRowValues).forEach(k => delete evidenceRowValues[k]);
    Object.keys(yamlFieldValues).forEach(k => delete yamlFieldValues[k]);
    Object.keys(stepDrafts).forEach(k => delete stepDrafts[k]);
    Object.keys(fieldAnswers).forEach(k => delete fieldAnswers[k]);
    siteCoordinatesMemory = null;
    const siteLat = $('#site-lat');
    const siteLon = $('#site-lon');
    if (siteLat) siteLat.value = '';
    if (siteLon) siteLon.value = '';
    buildFieldRoot();
    stepIndex = Math.min(stepIndex, 1);
    showStep();
    safeUpdate();
  });
}

function wireWizardNav() {
  const prevBtn = document.getElementById('prev');
  const nextBtn = document.getElementById('next');
  if (!prevBtn || !nextBtn) return;
  prevBtn.addEventListener('click', () => {
    if (!wizardReady || !steps.length) return;
    navigateStep(-1);
  });
  nextBtn.addEventListener('click', () => {
    if (!wizardReady || !steps.length) return;
    if (stepIndex >= steps.length - 1) {
      try {
        flushCurrentStep();
        finishIntake();
      } catch (err) {
        const w = document.getElementById('js-warn');
        if (w) { w.hidden = false; w.textContent = 'Could not finish: ' + err.message; }
      }
      return;
    }
    navigateStep(1);
  });
}

document.getElementById('download').addEventListener('click', download);
document.getElementById('confirm-delete').addEventListener('click', confirmDelete);
document.getElementById('cancel-delete').addEventListener('click', cancelDelete);
document.getElementById('delete-screen').addEventListener('click', (ev) => {
  if (ev.target.id === 'delete-screen') cancelDelete();
});
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && !$('#delete-screen').hidden) cancelDelete();
});

if (location.protocol === 'file:') {
  const w = document.getElementById('file-warn');
  if (w) w.hidden = false;
}

function onWizardInput(ev) {
  const t = ev.target;
  if (!t || !t.classList) return;
  const step = steps[stepIndex];
  const sid = step && step.id;
  if (t.classList.contains('yaml-row-input')) {
    const id = t.getAttribute('data-row-id') || t.dataset.rowId;
    if (!id) return;
    yamlFieldValues[id] = t.value;
    if (sid) {
      const bag = stepDrafts[sid] || (stepDrafts[sid] = {});
      const rows = bag.rows || (bag.rows = {});
      rows[id] = t.value;
    }
    safeUpdate();
    return;
  }
  if (t.classList.contains('evidence-row-input')) {
    const id = t.getAttribute('data-row-id') || t.dataset.rowId;
    if (!id) return;
    evidenceRowValues[id] = t.value;
    if (sid) {
      const bag = stepDrafts[sid] || (stepDrafts[sid] = {});
      const rows = bag.rows || (bag.rows = {});
      rows[id] = t.value;
    }
    safeUpdate();
    return;
  }
  if (t.classList.contains('ans') || t.classList.contains('path') || t.classList.contains('sha')) {
    const block = t.closest('.ann-gate');
    const id = block && block.dataset.decisionId;
    if (!id) return;
    const entry = annGateAnswers[id] || (annGateAnswers[id] = {});
    if (t.classList.contains('ans')) entry.answer = t.value;
    if (t.classList.contains('path')) entry.path = t.value;
    if (t.classList.contains('sha')) entry.sha256 = t.value;
    if (sid) {
      const bag = stepDrafts[sid] || (stepDrafts[sid] = {});
      const gates = bag.gates || (bag.gates = {});
      gates[id] = { ...entry };
    }
    safeUpdate();
  }
}

const wizardRoot = document.getElementById('wizard');
if (wizardRoot) {
  wizardRoot.addEventListener('input', onWizardInput);
  wizardRoot.addEventListener('change', onWizardInput);
}

wireWizardNav();

function renderEvidenceGuardsPanel(report) {
  if (!report || typeof report !== 'object') return;
  const banner = document.getElementById('evidence-notice-banner');
  if (banner) {
    banner.textContent = report.notice_banner || '';
    banner.className = report.hold_applies ? 'warn' : 'ok';
  }
  const ack = document.getElementById('evidence-acknowledgement');
  if (ack) {
    ack.textContent = report.acknowledgement || '';
  }
  const holdEl = document.getElementById('evidence-hold-union');
  if (holdEl) {
    const holds = Array.isArray(report.hold_union) && report.hold_union.length
      ? report.hold_union.join(', ')
      : 'none';
    holdEl.textContent = 'Active HOLD_UNION: ' + holds + ' — release_authorized=false.';
  }
  const list = document.getElementById('evidence-missing-list');
  if (list) {
    list.textContent = '';
    const missing = Array.isArray(report.missing_evidence) ? report.missing_evidence : [];
    if (!missing.length) {
      const li = document.createElement('li');
      li.textContent = report.all_evidence_independently_verified
        ? 'None — all 13 Step 2 evidence guard checks independently file-verified (surviving HOLD_UNION remains active and release_authorized=False).'
        : 'No unsubmitted/invalid rows, but NOT independently verified (' +
            String(report.independently_verified_count || 0) +
            '/' +
            String(report.total_guards || 13) +
            ' independently file-verified; caller-asserted DTOs remain unverified; surviving HOLD_UNION remains active and release_authorized=False).';
      list.appendChild(li);
    } else {
      missing.forEach(item => {
        const li = document.createElement('li');
        const strong = document.createElement('strong');
        strong.textContent = String(item.title || item.guard_id || '');
        li.appendChild(strong);
        const reqs = Array.isArray(item.missing_requirements) && item.missing_requirements.length
          ? ' [missing_requirements: ' + item.missing_requirements.join(', ') + ']'
          : '';
        li.appendChild(
          document.createTextNode(
            ' (' +
              String(item.guard_id || '') +
              ' · ' +
              String(item.module || '') +
              ' · ' +
              String(item.status || '') +
              ' · ' +
              String(item.verification_tier || '') +
              '): ' +
              String(item.required_evidence || '') +
              ' — ' +
              String(item.reason || '') +
              reqs
          )
        );
        list.appendChild(li);
      });
    }
  }
}

async function refreshEvidenceGuardsStatus() {
  if (!D.liveAssistant) return;
  try {
    const res = await fetch('/api/evidence/status', { method: 'GET' });
    if (!res.ok) return;
    const report = await res.json();
    renderEvidenceGuardsPanel(report);
  } catch (_err) {
    // Keep server-rendered fail-closed banner intact when offline.
  }
}

async function submitStep2Evidence() {
  const statusEl = document.getElementById('evidence-submit-status');
  const sel = document.getElementById('evidence-guard-select');
  const input = document.getElementById('evidence-payload-input');
  if (!sel || !input || !statusEl) return;
  if (!D.liveAssistant) {
    statusEl.textContent = 'Start the local intake assistant to submit evidence.';
    return;
  }
  let parsed;
  try {
    parsed = JSON.parse(input.value || '{}');
  } catch (err) {
    statusEl.textContent = 'Invalid JSON payload: ' + err;
    return;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    statusEl.textContent = 'Evidence JSON must be an object.';
    return;
  }
  const body = Object.prototype.hasOwnProperty.call(parsed, 'submissions')
    ? parsed
    : { guard_id: sel.value, submission: parsed };
  statusEl.textContent = 'Submitting evidence and re-running all 13 guards...';
  try {
    const res = await fetch('/api/evidence/submit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify(body),
    });
    const payload = await res.json();
    if (!res.ok) {
      statusEl.textContent = 'Submission rejected: ' + (payload.error || res.status);
      return;
    }
    renderEvidenceGuardsPanel(payload.evidence_guards);
    const ackText = payload.evidence_guards && payload.evidence_guards.acknowledgement
      ? payload.evidence_guards.acknowledgement
      : 'Evidence re-checked.';
    statusEl.textContent = payload.submission_accepted === false
      ? 'Not accepted — ' + ackText
      : ackText;
  } catch (err) {
    statusEl.textContent = 'Submit failed: ' + err;
  }
}

const evidenceSubmitBtn = document.getElementById('evidence-submit-btn');
if (evidenceSubmitBtn) {
  evidenceSubmitBtn.addEventListener('click', submitStep2Evidence);
}

(async () => {
  const nextBtn = document.getElementById('next');
  if (nextBtn) nextBtn.disabled = true;
  await probeAssistant();
  try {
    if (D.evidence_guards_initial) renderEvidenceGuardsPanel(D.evidence_guards_initial);
    await refreshEvidenceGuardsStatus();
  } catch (err) {
    console.error('evidence guards init failed', err);
  }
  try {
    buildFieldRoot();
    showStep();
    wizardReady = true;
    if (nextBtn) nextBtn.disabled = false;
    safeUpdate();
  } catch (err) {
    const w = document.getElementById('js-warn');
    if (w) { w.hidden = false; w.textContent = 'Questionnaire script error: ' + err; }
    throw err;
  }
})();
"""
