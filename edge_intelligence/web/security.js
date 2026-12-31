/* edge-intelligence security decisions. Everything is shown as text (textContent), never as HTML. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const viaProxy = location.pathname.indexOf('/intelligence/') === 0;
  function token() { try { return sessionStorage.getItem('ei-token') || ''; } catch (e) { return ''; } }
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
  function td(row, v) { const c = el('td'); if (v instanceof Node) c.appendChild(v); else c.textContent = v == null ? '-' : String(v); row.appendChild(c); }
  function pill(text, kind) { return el('span', 'pill ' + kind, text); }
  const SEV = { critical: 'bad', high: 'warn', medium: 'info', low: 'info' };
  const VERDICT = { taken: ['taken', 'ok'], waiting_admin: ['an administrator decides', 'warn'] };
  function when(iso) { try { return new Date(iso).toLocaleString(); } catch (e) { return iso; } }
  function evidence(f) {
    const box = el('div', 'small');
    Object.keys(f.evidence || {}).forEach(function (k) {
      const v = f.evidence[k];
      box.appendChild(el('div', null, k.replace(/_/g, ' ') + ': ' + (Array.isArray(v) ? v.join(', ') : v)));
    });
    box.appendChild(el('div', 'muted', 'from host-guard ' + (f.source || '')));
    return box;
  }
  function tile(v, l, kind) { const t = el('div', 'tile ' + (kind || '')); t.appendChild(el('div', 'v', v)); t.appendChild(el('div', 'l', l)); return t; }
  async function load() {
    const r = await fetch('v1/security', { cache: 'no-store', headers: viaProxy ? {} : { Authorization: 'Bearer ' + token() } });
    if (r.status === 401) { $('findings').textContent = viaProxy ? 'Signed out: open edge-intelligence again from EdgeShell.' : 'Sign in on the fleet report page first.'; return; }
    const d = await r.json();
    const s = d.summary || {};
    const tiles = $('tiles'); tiles.textContent = '';
    tiles.appendChild(tile(s.findings || 0, 'open findings', s.findings ? 'warn' : 'ok'));
    tiles.appendChild(tile(s.taken || 0, 'taken last run', ''));
    tiles.appendChild(tile(s.waiting_admin || 0, 'waiting for an admin', s.waiting_admin ? 'warn' : ''));
    $('src').textContent = s.problem ? 'Source: ' + s.problem : (s.at ? 'Last run ' + when(s.at) + ', from ' + (s.source || 'host-guard') : 'Not run yet.');
    const fbox = $('findings'); fbox.textContent = '';
    if (!(d.findings || []).length) fbox.textContent = 'Nothing open.';
    (d.findings || []).forEach(function (f) {
      const row = el('div', 'card');
      const h = el('h3'); h.appendChild(pill(f.severity, SEV[f.severity] || 'info')); h.appendChild(document.createTextNode(' ' + f.title)); row.appendChild(h);
      row.appendChild(el('p', 'small', f.why));
      row.appendChild(evidence(f));
      row.appendChild(el('p', 'small muted', 'Allowed actions: ' + (f.actions || []).join(', ').replace(/_/g, ' ')));
      fbox.appendChild(row);
    });
    const body = $('log').querySelector('tbody'); body.textContent = '';
    (d.decisions || []).forEach(function (x) {
      const tr = el('tr');
      td(tr, when(x.at));
      const f = x.finding || {};
      const t = el('div'); t.appendChild(pill(f.severity || '', SEV[f.severity] || 'info')); t.appendChild(document.createTextNode(' ' + (f.title || ''))); td(tr, t);
      td(tr, evidence(f));
      const rec = el('div'); rec.appendChild(el('b', null, (x.recommendation.action || '').replace(/_/g, ' ')));
      rec.appendChild(el('div', 'small', x.recommendation.why)); rec.appendChild(el('div', 'small muted', 'by ' + x.recommendation.by));
      (x.similar || []).forEach(function (p) {
        rec.appendChild(el('div', 'small muted', 'like before (' + p.when + ', ' + p.source + '): ' + p.like + ' -> ' + p.outcome));
      });
      td(tr, rec);
      td(tr, x.kev == null ? 'not asked' : x.kev.toFixed(2));
      const v = VERDICT[x.verdict] || [x.verdict, 'info'];
      const vc = el('div'); vc.appendChild(pill(v[0], v[1])); vc.appendChild(el('div', 'small muted', x.reason)); td(tr, vc);
      td(tr, x.result);
      body.appendChild(tr);
    });
    if (!(d.decisions || []).length) { const tr = el('tr'); td(tr, 'No decisions yet.'); body.appendChild(tr); }
  }
  load().catch(function () { $('findings').textContent = 'Could not load.'; });
  setInterval(function () { if (!document.hidden) load().catch(function () {}); }, 60000);
})();
