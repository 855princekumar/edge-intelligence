/* edge-intelligence memory. Everything is shown as text (textContent), never as HTML. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const viaProxy = location.pathname.indexOf('/intelligence/') === 0;
  function token() { try { return sessionStorage.getItem('ei-token') || ''; } catch (e) { return ''; } }
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
  function td(row, v) { const c = el('td'); if (v instanceof Node) c.appendChild(v); else c.textContent = v == null || v === '' ? '-' : String(v); row.appendChild(c); }
  function tile(v, l, kind) { const t = el('div', 'tile ' + (kind || '')); t.appendChild(el('div', 'v', v)); t.appendChild(el('div', 'l', l)); return t; }
  function when(iso) { try { return iso ? new Date(iso).toLocaleString() : '-'; } catch (e) { return iso; } }
  async function get(path) {
    const r = await fetch(path, { cache: 'no-store', headers: viaProxy ? {} : { Authorization: 'Bearer ' + token() } });
    if (r.status === 401) { throw new Error(viaProxy ? 'Signed out: open edge-intelligence again from EdgeShell.' : 'Sign in on the fleet report page first.'); }
    if (r.status === 404) { throw new Error('The memory layer is off on this server.'); }
    return r.json();
  }
  function fill(id, rows, cells) {
    const body = $(id).querySelector('tbody'); body.textContent = '';
    if (!rows.length) { const tr = el('tr'); const c = el('td', 'muted', 'Nothing yet.'); c.colSpan = 6; tr.appendChild(c); body.appendChild(tr); return; }
    rows.forEach(function (r) { const tr = el('tr'); cells(r).forEach(function (v) { td(tr, v); }); body.appendChild(tr); });
  }
  async function status() {
    const s = await get('v1/memory/status');
    const t = $('tiles'); t.textContent = '';
    t.appendChild(tile(s.cases, 'cases'));
    t.appendChild(tile(s.templates, 'templates'));
    t.appendChild(tile(Object.keys(s.by_source || {}).length, 'sources'));
    t.appendChild(tile(Math.round((s.db_bytes || 0) / 1048576 * 10) / 10 + ' MB', 'on disk'));
    $('src').textContent = 'Matching: ' + s.model + (s.model_note ? ' (' + s.model_note + ')' : '') + '. Oldest case: ' + when(s.oldest) + '.';
    fill('adapters', s.adapters || [], function (a) { return [a.name, a.value, a.note, when(a.at)]; });
  }
  async function themes() {
    const d = await get('v1/memory/themes?days=7');
    $('thsum').textContent = (d.cases || 0) + ' case(s), ' + (d.theme_count || 0) + ' theme(s) by meaning.';
    fill('themes', d.themes || [], function (th) {
      const name = el('span'); if (th['new']) { name.appendChild(el('span', 'pill warn', 'new')); name.appendChild(document.createTextNode(' ')); }
      name.appendChild(el('b', null, th.label));
      const past = (th.past_outcomes || []).map(function (o) { return o.outcome + ' (' + o.times + 'x)'; }).join('; ');
      return [name, th.cases, th.nodes, (th.sources || []).join(', '), past || 'no outcome recorded'];
    });
  }
  $('ask').addEventListener('submit', async function (ev) {
    ev.preventDefault();
    const q = $('q').value.trim(); if (!q) { return; }
    try {
      const d = await get('v1/memory/similar?k=8&q=' + encodeURIComponent(q));
      fill('res', d.results || [], function (r) {
        return [Math.round(r.score * 100) + '%', r.template, r.source + (r.subject ? ' / ' + r.subject : ''), when(r.at),
          r.outcome || 'not recorded', r.cases_like_this];
      });
    } catch (e) { fill('res', [], function () { return []; }); $('src').textContent = e.message; }
  });
  status().then(themes).catch(function (e) { $('src').textContent = e.message; });
}());
