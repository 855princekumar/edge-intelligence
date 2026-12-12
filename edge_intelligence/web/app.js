/* edge-intelligence web view. Everything from the report is shown as text (textContent), never as HTML. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const KEY = 'ei-token';
  let report = null, filter = '';
  // Behind a proxy that signs people in itself (EdgeShell's /intelligence/, administrators only),
  // the token is added by the proxy and never reaches this page: no token screen, no sign-out.
  let viaProxy = false;

  function token() { try { return sessionStorage.getItem(KEY) || ''; } catch (e) { return ''; } }
  function setToken(t) { try { if (t) sessionStorage.setItem(KEY, t); else sessionStorage.removeItem(KEY); } catch (e) { /* private mode */ } }
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
  function cell(row, v) { const td = el('td'); if (v instanceof Node) td.appendChild(v); else td.textContent = v == null ? '-' : String(v); row.appendChild(td); }
  function pill(text, kind) { return el('span', 'pill ' + kind, text); }
  function time(iso) { try { return new Date(iso).toLocaleString(); } catch (e) { return iso; } }

  async function api(path, opts) {
    const o = Object.assign({ cache: 'no-store' }, opts || {});
    o.headers = Object.assign(viaProxy ? {} : { Authorization: 'Bearer ' + token() }, (opts || {}).headers || {});
    if (viaProxy) delete o.headers.Authorization;
    const r = await fetch(path, o);
    if (r.status === 401 && viaProxy) { $('meta').textContent = 'Signed out: open edge-intelligence again from EdgeShell.'; throw new Error('unauthorized'); }
    if (r.status === 401) { signOut('That token was not accepted.'); throw new Error('unauthorized'); }
    return r;
  }

  function signOut(msg) {
    setToken('');
    $('app').hidden = true; $('runBtn').hidden = true; $('outBtn').hidden = true; $('htmlBtn').hidden = true;
    $('setBtn').hidden = true; $('settings').hidden = true;
    $('signin').hidden = false; $('signinMsg').textContent = msg || ''; $('meta').textContent = '';
  }

  async function load() {
    const r = await api('v1/report/latest');
    if (r.status === 404) { $('meta').textContent = 'No report yet: the first run is on its way.'; return; }
    report = await r.json();
    $('signin').hidden = true; $('app').hidden = false; $('runBtn').hidden = false; $('outBtn').hidden = false;
    $('htmlBtn').hidden = false; $('setBtn').hidden = false;
    draw();
  }

  function tile(label, value, kind) {
    const t = el('div', 'tile ' + (kind || ''));
    t.appendChild(el('div', 'v', value)); t.appendChild(el('div', 'l', label));
    return t;
  }

  function draw() {
    const d = report, t = d.totals, p = d.period;
    $('meta').textContent = d.engine + ' · ' + (d.source || '') + ' · last ' + p.recent_days + ' days vs the ' + p.baseline_days +
      ' before · ' + time(d.generated_at);
    const tiles = $('tiles'); tiles.replaceChildren();
    tiles.append(tile('nodes', t.nodes), tile('flagged', t.nodes_flagged, t.nodes_flagged ? 'warn' : 'ok'),
                 tile('critical', t.critical, t.critical ? 'bad' : 'ok'), tile('warning', t.warning, t.warning ? 'warn' : ''),
                 tile('second opinions', t.second_opinions), tile('disputed', t.disputed, t.disputed ? 'warn' : ''),
                 tile('data risk windows', d.data_risk_windows.length, d.data_risk_windows.length ? 'warn' : ''));
    if (d.narrative) {
      $('narrativeCard').hidden = false;
      const box = $('narrative'); box.replaceChildren();
      d.narrative.split('\n').forEach((line) => {
        if (/^##\s/.test(line)) box.appendChild(el('h3', null, line.replace(/^##\s*/, '')));
        else if (/^\s*[-*]\s/.test(line)) box.appendChild(el('div', 'li', line.replace(/^\s*[-*]\s*/, '')));
        else if (line.trim()) box.appendChild(el('p', null, line.replace(/\*\*/g, '')));
      });
    } else { $('narrativeCard').hidden = true; }
    $('narrativeNote').textContent = d.narrative_note ? 'Narrative: ' + d.narrative_note + '. The facts below are complete without it.' : '';

    const kinds = Array.from(new Set(d.findings.map((f) => f.kind)));
    const fl = $('filters'); fl.replaceChildren();
    ['all'].concat(kinds).forEach((k) => {
      const b = el('button', 'chip' + ((filter || 'all') === k ? ' on' : ''), k);
      b.onclick = () => { filter = k === 'all' ? '' : k; draw(); };
      fl.appendChild(b);
    });
    const fb = $('findings').tBodies[0]; fb.replaceChildren();
    const rows = d.findings.filter((f) => !filter || f.kind === filter);
    if (!rows.length) { const tr = el('tr'); const td = el('td', 'muted', 'Nothing to report: every node behaved like its own normal.'); td.colSpan = 6; tr.appendChild(td); fb.appendChild(tr); }
    rows.forEach((f) => {
      const tr = el('tr');
      cell(tr, f.node_name); cell(tr, pill(f.severity, f.severity)); cell(tr, f.kind); cell(tr, f.title);
      cell(tr, Object.entries(f.evidence).filter(([, v]) => v !== null).map(([k, v]) => k.replace(/_/g, ' ') + ' ' + v).join(', '));
      cell(tr, f.score.toFixed(2));
      fb.appendChild(tr);
    });

    const so = d.second_opinion, kb = $('kev').tBodies[0]; kb.replaceChildren();
    if (!Object.keys(so.nodes).length) { const tr = el('tr'); const td = el('td', 'muted', 'No second opinion in this report.'); td.colSpan = 7; tr.appendChild(td); kb.appendChild(tr); }
    $('kevNote').textContent = so.note || '';
    Object.entries(so.nodes).forEach(([name, v]) => {
      const a = v.answers, tr = el('tr');
      cell(tr, name);
      ['supply_failing', 'overheating', 'needs_visit'].forEach((q) => cell(tr, a[q] == null ? '-' : a[q].toFixed(2)));
      cell(tr, a.health ? a.health.label : '-'); cell(tr, a.data_trust ? a.data_trust.label : '-');
      const c = el('div');
      v.checks.forEach((x) => c.appendChild(pill(x.question.replace(/_/g, ' ') + ': ' + x.verdict + (x.by ? ' (' + x.by + ')' : ''),
                                                 x.verdict === 'agree' ? 'ok' : (x.verdict === 'disputed' ? 'warning' : 'info'))));
      cell(tr, c);
      kb.appendChild(tr);
    });

    const wb = $('windows').tBodies[0]; wb.replaceChildren();
    if (!d.data_risk_windows.length) { const tr = el('tr'); const td = el('td', 'muted', 'No window in this period.'); td.colSpan = 5; tr.appendChild(td); wb.appendChild(tr); }
    d.data_risk_windows.forEach((w) => {
      const tr = el('tr');
      cell(tr, w.node); cell(tr, pill(w.severity, w.severity === 'high' ? 'critical' : 'warning')); cell(tr, w.cause);
      cell(tr, time(w.start)); cell(tr, time(w.end));
      wb.appendChild(tr);
    });
  }

  // ── Settings: rules, detectors, ML, windows, branding (never a secret or a source) ──
  function field(parent, label, value, type, key) {
    const l = el('label', 'field'); l.appendChild(el('span', null, label));
    const i = el('input'); i.type = type; i.dataset.key = key;
    if (type === 'checkbox') i.checked = !!value; else i.value = value == null ? '' : value;
    if (type === 'number') i.step = 'any';
    l.appendChild(i); parent.appendChild(l); return i;
  }
  async function openSettings() {
    const r = await api('v1/config'); const c = await r.json();
    $('settings').hidden = false;
    $('setMsg').textContent = c.writable ? 'Saved to ' + c.path + '.' : 'Read only: set EI_CONFIG to a writable file to save from here.';
    $('setSave').disabled = !c.writable;
    const w = $('setWindows'); w.replaceChildren();
    field(w, 'Recent days', c.windows.recent_days, 'number', 'windows.recent_days');
    field(w, 'Baseline days', c.windows.baseline_days, 'number', 'windows.baseline_days');
    const d = $('setDetectors'); d.replaceChildren();
    c.detectors.all.forEach((k) => field(d, k, c.detectors.enabled.includes(k), 'checkbox', 'det.' + k));
    const m = $('setMl'); m.replaceChildren();
    field(m, 'Machine learning', c.ml.enabled !== false, 'checkbox', 'ml.enabled');
    field(m, 'Random forest', c.ml.forest !== false, 'checkbox', 'ml.forest');
    field(m, 'Clusters (0 = choose)', c.ml.clusters || 0, 'number', 'ml.clusters');
    field(m, 'Faults needed for the forest', c.ml.min_faults_for_forest || 6, 'number', 'ml.min_faults_for_forest');
    const rp = $('setReport'); rp.replaceChildren();
    ['organisation', 'title', 'prepared_for'].forEach((k) => field(rp, k.replace('_', ' '), c.report[k] || '', 'text', 'report.' + k));
    const ru = $('setRules'); ru.replaceChildren();
    Object.keys(c.rules).sort().forEach((k) => {
      const i = field(ru, k.replace(/_/g, ' '), c.rules[k], 'number', 'rules.' + k);
      i.title = 'default ' + c.defaults[k];
    });
  }
  async function saveSettings() {
    const body = { windows: {}, rules: {}, detectors: { enabled: [] }, ml: {}, report: {} };
    document.querySelectorAll('#settings input').forEach((i) => {
      const [sec, key] = i.dataset.key.split('.');
      if (sec === 'det') { if (i.checked) body.detectors.enabled.push(key); return; }
      if (i.type === 'checkbox') body[sec][key] = i.checked;
      else if (i.type === 'number') body[sec][key] = Number(i.value);
      else if (i.value.trim()) body[sec][key] = i.value.trim();
    });
    const r = await api('v1/config', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                        body: JSON.stringify(body) });
    const d = await r.json();
    $('setMsg').textContent = r.ok ? 'Saved. The next run uses it (or press Run now).' : (d.error || 'Not saved.');
  }

  document.addEventListener('DOMContentLoaded', () => {
    $('setBtn').addEventListener('click', () => openSettings().catch(() => {}));
    $('setClose').addEventListener('click', () => { $('settings').hidden = true; });
    $('setSave').addEventListener('click', () => saveSettings().catch(() => {}));
    $('signinForm').addEventListener('submit', (e) => {
      e.preventDefault();
      setToken($('token').value.trim()); $('token').value = '';
      load().catch(() => {});
    });
    $('outBtn').addEventListener('click', () => signOut(''));
    $('htmlBtn').addEventListener('click', async () => {        // the branded report, saved as a file
      const r = await api('v1/report/latest.html');
      if (!r.ok) return;
      const a = el('a'); a.href = URL.createObjectURL(await r.blob());
      a.download = 'edgeshell-fleet-intelligence-' + (report ? report.generated_at.slice(0, 10) : 'report') + '.html';
      document.body.appendChild(a); a.click(); a.remove();
    });
    $('runBtn').addEventListener('click', async () => {
      const r = await api('v1/run', { method: 'POST' });
      $('runBtn').textContent = r.status === 202 ? 'Running...' : 'Wait a minute';
      setTimeout(() => { $('runBtn').textContent = 'Run now'; load().catch(() => {}); }, 15000);
    });
    // Signed in by a proxy? A request without a token is then accepted (never otherwise).
    fetch('v1/config', { cache: 'no-store', credentials: 'same-origin' }).then((r) => {
      if (r.ok) { viaProxy = true; load().then(() => { $('outBtn').hidden = true; }).catch(() => {}); }
      else if (token()) load().catch(() => {});
      else signOut('');
    }).catch(() => { if (token()) load().catch(() => {}); else signOut(''); });
    setInterval(() => { if ((viaProxy || token()) && !$('app').hidden) load().catch(() => {}); }, 60000);
  });
})();
