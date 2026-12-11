"""The report as one self-contained HTML document: branded, printable to PDF,
with inline SVG charts and no external files (it works offline and as an
attachment). Every value from the data is escaped.

Sections: cover and credits, executive summary, data lineage (where every
number comes from), fleet health, predictions, the nodes that need attention
(charts), connecting the dots (machine learning), second opinion, product
life cycle and failure modes, data you can trust less, method, rules and
references, appendix.
"""
from datetime import datetime
from html import escape

from edge_intelligence import __version__

C = {'ink': '#0f172a', 'mute': '#64748b', 'line': '#e2e8f0', 'brand': '#6d28d9', 'brand2': '#0ea5e9', 'bad': '#dc2626',
     'warn': '#d97706', 'ok': '#16a34a', 'info': '#475569', 'soft': '#f1f5f9', 'es': '#1a56db', 'sh': '#0d9488',
     'kev': '#059669', 'llm': '#0284c7', 'ei': '#7c3aed'}
SEV = {'critical': C['bad'], 'warning': C['warn'], 'info': C['info']}

ECOSYSTEM = [
    ('EdgeShell', 'Fleet control plane: logs in to every node over SSH every 30 to 60 s and collects its readings '
                  '(CPU, memory, disk, temperature, throttling, supply voltage), power events and thermal cycles, '
                  'rolls them up by the hour, and keeps them in MariaDB with a data lake replica', C['es']),
    ('SenseHive', 'Heartbeat hub: receives each node\'s signed MQTT heartbeat and last will, so a node is known to be '
                  'alive even when SSH cannot reach it', C['sh']),
    ('MQTT heartbeat agent', 'Runs on every node and sends the encrypted heartbeat SenseHive verifies', C['sh']),
    ('edge-intelligence', 'This report: reads the data lake (read only) and runs the three layers below', C['ei']),
    ('Layer 1: statistics and ML', 'Plain Python: rate tests, robust trends, correlations, clusters, and a random '
                                   'forest trained on recorded faults. All the numbers in this report come from here', C['ei']),
    ('Layer 2: local language model', 'llama.cpp running a small open model on the same server: writes the summary '
                                      'paragraph only, and every number in it is checked', C['llm']),
    ('Layer 3: Kev', 'An open decision model (Apache-2.0, by Jared Palmer): a calibrated second opinion on every node '
                     'that showed any activity', C['kev']),
]
REFERENCES = [
    ('Raspberry Pi documentation, vcgencmd get_throttled (under-voltage and throttling flags)',
     'https://www.raspberrypi.com/documentation/computers/os.html'),
    ('Raspberry Pi Ltd, Cooling a Raspberry Pi device (white paper)',
     'https://pip.raspberrypi.com/documents/RP-003608-WP-Cooling-a-Raspberry-Pi-device.pdf'),
    ('Raspberry Pi Ltd, Making a more resilient file system (white paper)',
     'https://pip-assets.raspberrypi.com/categories/685-app-notes-guides-whitepapers/documents/'
     'RP-003610-WP-3-Making%20a%20more%20resilient%20file%20system.pdf'),
    ('M. Zheng et al., Understanding the robustness of SSDs under power fault, FAST 2013',
     'https://www.ece.iastate.edu/~mai/docs/papers/2013_FAST_SSD.pdf'),
    ('H.-W. Tseng, L. M. Grupp, S. Swanson, Underpowering NAND flash: profits and perils, DAC 2013',
     'https://cseweb.ucsd.edu/~swanson/papers/DAC2013PowerFade.pdf'),
    ('Modbus Organization, Modbus over Serial Line V1.02 (RTU framing and timing)',
     'https://cars.uchicago.edu/software/epics/Modbus_over_serial_line_V1_02.pdf'),
    ('H. Theil (1950) and P. K. Sen (1968): the median of pairwise slopes, a trend robust to outliers',
     'https://en.wikipedia.org/wiki/Theil%E2%80%93Sen_estimator'),
    ('C. Spearman (1904): rank correlation', 'https://en.wikipedia.org/wiki/Spearman%27s_rank_correlation_coefficient'),
    ('P. J. Rousseeuw (1987), Silhouettes: choosing the number of clusters',
     'https://doi.org/10.1016/0377-0427(87)90125-7'),
    ('L. Breiman (2001), Random forests, Machine Learning 45', 'https://doi.org/10.1023/A:1010933404324'),
    ('Kev, open decision models (Apache-2.0)', 'https://github.com/jaredpalmer/kev'),
    ('llama.cpp, local inference (MIT)', 'https://github.com/ggml-org/llama.cpp'),
]
FAILURE_MODES = [
    ('Power supply weak or failing', 'Values wrong or missing: USB serial adapters drop and come back, sensors on the '
     'same supply read wrong, SD card writes can be damaged', 'under-voltage events, brief dips, sinking supply voltage',
     {'power', 'power-trend'}),
    ('Overheating and throttling', 'Values late or missing: polls time out, serial buffers overflow, timestamps drift',
     'hot minutes, throttled minutes, peak temperature', {'thermal', 'throttling'}),
    ('Storage filling or wearing', 'Logging stops when the disk is full; a worn card corrupts files',
     'disk percent and its trend', {'storage'}),
    ('Unstable node', 'Gaps in every series while it is down or restarting', 'uptime against its own normal, reboots',
     {'availability', 'reboots', 'silent'}),
    ('Peripheral dropping out', 'A meter or sensor stops answering: gaps, stale or repeated values',
     'disconnects, timeouts, CRC errors per device', {'peripheral'}),
]
LIFECYCLE = [('Power supply', {'power', 'power-trend'}), ('Thermal and board', {'thermal', 'throttling'}),
             ('Storage', {'storage'}), ('Uptime', {'availability', 'reboots', 'silent'}), ('Peripherals', {'peripheral'})]


def e(v):
    return escape('' if v is None else str(v), quote=True)


def _fmt_time(iso):
    try:
        return datetime.fromisoformat(iso.replace('Z', '')).strftime('%d %b %Y %H:%M UTC')
    except (ValueError, AttributeError):
        return e(iso)


# ------------------------------------------------------------------ charts (inline SVG)
def bar_chart(items, width=640, bar_h=22, color=C['brand']):
    """items: [(label, value, color or None)]"""
    if not items:
        return '<p class="muted">Nothing to chart.</p>'
    top = max(v for _, v, _ in items) or 1
    h = len(items) * (bar_h + 10) + 10
    parts = ['<svg class="chart" viewBox="0 0 %d %d" width="100%%" role="img">' % (width, h)]
    for i, (label, v, col) in enumerate(items):
        y = 10 + i * (bar_h + 10)
        w = max(2, (width - 260) * v / top)
        parts.append('<text x="0" y="%d" font-size="13" fill="%s">%s</text>' % (y + 16, C['ink'], e(label)))
        parts.append('<rect x="190" y="%d" width="%.1f" height="%d" rx="5" fill="%s"/>' % (y, w, bar_h, col or color))
        parts.append('<text x="%.1f" y="%d" font-size="12.5" font-weight="700" fill="%s">%s</text>'
                     % (196 + w, y + 16, C['ink'], e(v)))
    parts.append('</svg>')
    return ''.join(parts)


def line_chart(values, recent_from, title, unit='', color=C['brand'], width=300, height=120, band=None):
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2:
        return '<div class="mini"><div class="mini-t">%s</div><p class="muted small">no data</p></div>' % e(title)
    n = len(values)
    lo, hi = min(v for _, v in pts), max(v for _, v in pts)
    data_lo, data_hi = lo, hi                 # the labels show the data, not the padded axis
    if band:
        lo, hi = min(lo, band[0]), max(hi, band[1])
    if hi == lo:
        hi = lo + 1
    pad = 8

    def xy(i, v):
        return pad + (width - 2 * pad) * i / (n - 1), height - pad - (height - 2 * pad) * (v - lo) / (hi - lo)
    rx = xy(recent_from, lo)[0]
    path = ' '.join(('M' if k == 0 else 'L') + '%.1f %.1f' % xy(i, v) for k, (i, v) in enumerate(pts))
    last = pts[-1][1]
    svg = ['<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="%s">' % (width, height, e(title)),
           '<rect x="%.1f" y="0" width="%.1f" height="%d" fill="%s" opacity="0.08"/>' % (rx, width - rx, height, color),
           '<line x1="%.1f" x2="%.1f" y1="0" y2="%d" stroke="%s" stroke-dasharray="3 3" opacity="0.5"/>' % (rx, rx, height, color)]
    if band:
        y = xy(0, band[0])[1]
        svg.append('<line x1="0" x2="%d" y1="%.1f" y2="%.1f" stroke="%s" stroke-dasharray="5 4"/>' % (width, y, y, C['bad']))
    svg.append('<path d="%s" fill="none" stroke="%s" stroke-width="2.2" stroke-linejoin="round"/>' % (path, color))
    svg.append('</svg>')
    return ('<div class="mini"><div class="mini-t">%s <b>%s%s</b></div>%s<div class="mini-s">min %s, max %s%s</div></div>'
            % (e(title), e(round(last, 2)), e(unit), ''.join(svg), e(round(data_lo, 2)), e(round(data_hi, 2)), e(unit)))


def lineage_svg():
    steps = [('Origin', 'Pi firmware flags, /proc,\nsensors over Modbus, USB, GPIO', C['es']),
             ('Collect', 'EdgeShell over SSH every 30 to 60 s;\nheartbeats to SenseHive over MQTT', C['sh']),
             ('Load', 'MariaDB: raw readings,\npower events, thermal cycles', C['es']),
             ('Replicate', 'Data lake replica:\nhistory that cannot be erased', C['es']),
             ('Transform', 'Hourly rollups in the database\n(ELT), read only from here on', C['ei']),
             ('Analyse', 'Layer 1 statistics and ML,\nlayer 3 Kev, layer 2 the summary', C['ei']),
             ('Report', 'This document, the web view,\nthe API and EdgeShell', C['llm'])]
    w, bw, gap = 1040, 136, 14
    out = ['<svg class="chart" viewBox="0 0 %d 150" width="100%%" role="img" aria-label="Data lineage">' % w]
    for i, (t, sub, col) in enumerate(steps):
        x = i * (bw + gap)
        out.append('<rect x="%d" y="16" width="%d" height="118" rx="12" fill="%s" opacity="0.08" stroke="%s"/>' % (x, bw, col, col))
        out.append('<circle cx="%d" cy="16" r="12" fill="%s"/><text x="%d" y="21" font-size="12" font-weight="800" '
                   'fill="#fff" text-anchor="middle">%d</text>' % (x + 18, col, x + 18, i + 1))
        out.append('<text x="%d" y="52" font-size="15" font-weight="800" fill="%s">%s</text>' % (x + 12, col, e(t)))
        for k, line in enumerate(sub.split('\n')):
            out.append('<text x="%d" y="%d" font-size="10.5" fill="%s">%s</text>' % (x + 12, 74 + k * 16, C['mute'], e(line)))
        if i < len(steps) - 1:
            out.append('<path d="M%d 75 L%d 75" stroke="%s" stroke-width="2" marker-end="url(#a)"/>'
                       % (x + bw + 1, x + bw + gap - 1, C['mute']))
    out.insert(1, '<defs><marker id="a" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
                  '<path d="M0 0L10 5L0 10z" fill="%s"/></marker></defs>' % C['mute'])
    out.append('</svg>')
    return ''.join(out)


# ------------------------------------------------------------------ document
def render(report):
    b = report.get('branding') or {}
    org = b.get('organisation') or ''
    title = b.get('title') or 'Fleet Intelligence Report'
    t, p = report['totals'], report['period']
    findings = report['findings']
    by_node = {}
    for f in findings:
        by_node.setdefault(f['node_name'], []).append(f)
    h = []
    add = h.append
    add('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">')
    add('<title>%s</title><style>%s</style></head><body>' % (e('EdgeShell ' + title), CSS))
    # cover
    add('<header class="cover"><div class="brandline"><span class="logo">ES</span><span>EdgeShell</span>'
        '<span class="sep">/</span><span>edge-intelligence</span></div>')
    add('<h1>%s</h1>' % e(title))
    add('<div class="sub">%s%s Last %d days (%s) against the %d days before. Generated %s.</div>'
        % (e(org) + ' · ' if org else '', 'Prepared for ' + e(b['prepared_for']) + '. ' if b.get('prepared_for') else '',
           p['recent_days'], e(p['recent_from'][:10]) + ' to ' + e(p['to'][:10]), p['baseline_days'], _fmt_time(report['generated_at'])))
    add('<div class="credits"><div class="credits-t">Powered by the Edge Fleet Ecosystem</div><div class="credit-grid">')
    for name, role, col in ECOSYSTEM:
        add('<div class="credit" style="border-color:%s"><b style="color:%s">%s</b><span>%s</span></div>' % (col, col, e(name), e(role)))
    add('</div><div class="small muted">Source of this report: %s. Engine: %s.</div></div></header><main>'
        % (e(report.get('source') or 'EdgeShell database'), e(report['engine'])))
    # 1 summary
    add('<section><h2><span class="n">1</span>Executive summary</h2><div class="kpis">')
    for label, v, col in (('Nodes', t['nodes'], C['ink']), ('Need attention', t['nodes_flagged'], C['warn'] if t['nodes_flagged'] else C['ok']),
                          ('Critical', t['critical'], C['bad'] if t['critical'] else C['ok']), ('Warnings', t['warning'], C['warn']),
                          ('Second opinions', t['second_opinions'], C['kev']), ('Disputed', t['disputed'], C['warn'] if t['disputed'] else C['ok']),
                          ('Data risk windows', len(report['data_risk_windows']), C['warn'] if report['data_risk_windows'] else C['ok'])):
        add('<div class="kpi"><div class="v" style="color:%s">%s</div><div class="l">%s</div></div>' % (col, e(v), e(label)))
    add('</div>')
    if report.get('narrative'):
        add('<div class="narr"><div class="tag">Written by the local language model from the facts below; every number '
            'was checked against them. The lists that follow are authoritative.</div><p>%s</p></div>' % e(report['narrative']))
    act = [f for f in findings if f['severity'] == 'critical']
    watch = [f for f in findings if f['severity'] == 'warning']
    add('<div class="two"><div><h3>Act now</h3>%s</div><div><h3>Watch</h3>%s</div></div>'
        % (_list(act, 'Nothing critical.'), _list(watch, 'Nothing to watch.')))
    add('</section>')
    # 2 lineage
    add('<section><h2><span class="n">2</span>Where every number comes from</h2>%s' % lineage_svg())
    add('<p class="muted">An ELT pipeline: readings are loaded as collected, kept in the data lake, and transformed '
        'there (hourly rollups) before this engine reads them through a read-only account. Nothing in this report '
        'was typed in by hand, and the engine cannot change any of it.</p></section>')
    # 3 fleet health
    kinds = {}
    for f in findings:
        kinds[f['kind']] = kinds.get(f['kind'], 0) + 1
    sev_counts = [('Critical', t['critical'], C['bad']), ('Warning', t['warning'], C['warn']), ('Info', t['info'], C['info'])]
    add('<section><h2><span class="n">3</span>Fleet health</h2><div class="two"><div><h3>Findings by kind</h3>%s</div>'
        '<div><h3>By severity</h3>%s</div></div></section>'
        % (bar_chart(sorted([(k, v, None) for k, v in kinds.items()], key=lambda x: -x[1])), bar_chart(sev_counts)))
    # 4 predictions
    add('<section><h2><span class="n">4</span>Predictions</h2>')
    preds = [f for f in findings if f['kind'] in ('power-trend', 'storage') and
             ('days_to_under_voltage' in f['evidence'] or 'days_to_95_percent' in f['evidence'])]
    if preds:
        add('<table><thead><tr><th>Node</th><th>What will happen</th><th>When</th><th>Rule</th></tr></thead><tbody>')
        for f in preds:
            days = f['evidence'].get('days_to_under_voltage', f['evidence'].get('days_to_95_percent'))
            rule = ('Theil-Sen trend of the lowest supply voltage, last %s days' % report['rules'].get('trend_days')
                    if f['kind'] == 'power-trend' else 'Theil-Sen trend of the disk, recent readings')
            add('<tr><td><b>%s</b></td><td>%s</td><td>in about %s day(s)</td><td class="muted">%s</td></tr>'
                % (e(f['node_name']), e(f['title']), e(round(days)), e(rule)))
        add('</tbody></table>')
    else:
        add('<p class="muted">No trend reaches a limit within the horizon.</p>')
    fo = (report.get('ml') or {}).get('forest') or {}
    if fo.get('risk'):
        add('<h3>Risk of a fault, learned from the faults on record (random forest)</h3>')
        add('<p class="muted small">%d examples (%d faults), cross-validated ROC AUC %s ± %s over %d folds: <b>%s</b>. '
            'Weighted most: %s.</p>' % (fo['examples'], fo['faults'], e(fo['roc_auc']), e(fo['roc_auc_spread']), fo['cv_folds'],
                                        e(fo['trust']), e(', '.join(i['feature'] for i in fo['importance'][:3]))))
        add(bar_chart([(r['node'], r['risk'], C['bad'] if r['risk'] >= 0.5 else C['warn'] if r['risk'] >= 0.25 else C['info'])
                       for r in fo['risk'][:10]]))
    elif fo.get('note'):
        add('<p class="muted small">Random forest: %s.</p>' % e(fo['note']))
    add('</section>')
    # 5 nodes
    add('<section><h2><span class="n">5</span>The nodes that need attention</h2>')
    add('<p class="muted small">Daily values over the whole window; the shaded part is the period judged. The red dashed '
        'line on the voltage chart is the %s V under-voltage level.</p>' % e(report['rules'].get('volts_under')))
    for name, s in report.get('series', {}).items():
        add('<div class="node"><div class="node-h"><b>%s</b>%s</div>' % (e(name), ''.join(
            '<span class="pill" style="color:%s">%s</span>' % (SEV[f['severity']], e(f['kind'])) for f in by_node.get(name, []))))
        add('<ul class="reasons">%s</ul>' % ''.join('<li>%s <span class="muted">(%s)</span></li>' % (
            e(f['title']), e(', '.join('%s %s' % (k.replace('_', ' '), v) for k, v in f['evidence'].items() if v is not None)))
            for f in by_node.get(name, [])))
        rf = s['recent_from_day']
        vt = report['rules'].get('volts_under', 4.63)
        add('<div class="minis">%s%s%s%s</div></div>' % (
            line_chart(s['temp_max'], rf, 'Peak temperature', ' C', C['bad']),
            line_chart(s['input_volts_min'], rf, 'Lowest supply voltage', ' V', C['es'], band=(vt, vt)) if any(
                v is not None for v in s['input_volts_min']) else line_chart(s['under_voltage'], rf, 'Under-voltage minutes', '', C['es']),
            line_chart(s['throttled'], rf, 'Throttled minutes', '', C['warn']),
            line_chart(s['uptime'], rf, 'Up', ' %', C['ok'])))
    if not report.get('series'):
        add('<p>Every node behaved like its own normal.</p>')
    add('</section>')
    # 6 ML
    m = report.get('ml') or {}
    add('<section><h2><span class="n">6</span>Connecting the dots</h2>')
    if m.get('enabled'):
        cors = m.get('correlations') or []
        add('<h3>What travels together</h3>')
        add(('<ul>%s</ul>' % ''.join('<li>%s</li>' % e(c['reads']) for c in cors[:8])) if cors else
            '<p class="muted">No strong link between the signals in this period.</p>')
        add('<p class="muted small">Correlation is not cause: it shows where to look. Spearman rank correlation over every '
            'node-day; links weaker than 0.4 are left out.</p>')
        cl = m.get('clusters') or {}
        add('<h3>Groups of nodes that behave alike</h3>')
        if cl.get('groups'):
            add('<p class="muted small">k-means on each node\'s profile, k = %s chosen by the silhouette score (%s, %s).</p>'
                % (e(cl['k']), e(cl['silhouette']), e(cl['quality'])))
            add('<table><thead><tr><th>Nodes</th><th>Size</th><th>What sets them apart</th></tr></thead><tbody>')
            for g in cl['groups']:
                add('<tr><td>%s</td><td>%d</td><td>%s</td></tr>' % (e(', '.join(g['nodes'][:12]) + (' ...' if len(g['nodes']) > 12 else '')),
                                                                     g['size'], e(g['profile'])))
            add('</tbody></table>')
        else:
            add('<p class="muted">%s</p>' % e(cl.get('note') or 'Not enough nodes.'))
    else:
        add('<p class="muted">Switched off in the configuration.</p>')
    add('</section>')
    # 7 Kev
    so = report['second_opinion']
    add('<section><h2><span class="n">7</span>Second opinion</h2>')
    if so['nodes']:
        add('<table><thead><tr><th>Node</th><th>Supply failing</th><th>Overheating</th><th>Needs a visit</th><th>Health</th>'
            '<th>Readings</th><th>Against the statistics</th></tr></thead><tbody>')
        for name, v in so['nodes'].items():
            a = v['answers']
            checks = ', '.join('%s: %s%s' % (c['question'].replace('_', ' '), c['verdict'], ' (%s)' % c['by'] if c.get('by') else '')
                               for c in v['checks']) or '-'
            add('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
                e(name), _p(a.get('supply_failing')), _p(a.get('overheating')), _p(a.get('needs_visit')),
                e((a.get('health') or {}).get('label', '-')), e((a.get('data_trust') or {}).get('label', '-')), e(checks)))
        add('</tbody></table><p class="muted small">Kev\'s probabilities are calibrated answers to fixed questions; it never '
            'raises or clears a flag. Agree: both see it. Disputed: only one does, for a person to look at.</p>')
    else:
        add('<p class="muted">%s</p>' % e(so.get('note') or 'Not asked in this run.'))
    add('</section>')
    # 8 life cycle
    add('<section><h2><span class="n">8</span>Product life cycle and what can break the data</h2>')
    add('<table><thead><tr><th>Node</th>%s</tr></thead><tbody>' % ''.join('<th>%s</th>' % e(c) for c, _ in LIFECYCLE))
    for name in sorted(by_node):
        kinds_n = {f['kind']: f['severity'] for f in by_node[name]}
        cells = []
        for _, ks in LIFECYCLE:
            sev = [kinds_n[k] for k in ks if k in kinds_n]
            state = 'At risk' if 'critical' in sev else ('Watch' if sev else 'OK')
            col = C['bad'] if state == 'At risk' else (C['warn'] if state == 'Watch' else C['ok'])
            cells.append('<td><span class="dot" style="background:%s"></span>%s</td>' % (col, state))
        add('<tr><td><b>%s</b></td>%s</tr>' % (e(name), ''.join(cells)))
    add('</tbody></table><p class="muted small">Nodes not listed are OK on every line.</p>')
    add('<h3>Failure modes</h3><table><thead><tr><th>What fails</th><th>What it does to the data</th><th>What we watch</th>'
        '<th>Nodes now</th></tr></thead><tbody>')
    for what, effect, signal, ks in FAILURE_MODES:
        n = len({f['node_name'] for f in findings if f['kind'] in ks})
        add('<tr><td><b>%s</b></td><td>%s</td><td class="muted">%s</td><td>%s</td></tr>' % (e(what), e(effect), e(signal), n))
    add('</tbody></table></section>')
    # 9 windows
    add('<section><h2><span class="n">9</span>Data you can trust less</h2>')
    if report['data_risk_windows']:
        add('<table><thead><tr><th>Node</th><th>Risk</th><th>Cause</th><th>From</th><th>To</th></tr></thead><tbody>')
        for w in report['data_risk_windows'][:60]:
            add('<tr><td>%s</td><td><span class="pill" style="color:%s">%s</span></td><td>%s</td><td>%s</td><td>%s</td></tr>'
                % (e(w['node']), C['bad'] if w['severity'] == 'high' else C['warn'], e(w['severity']), e(w['cause']),
                   _fmt_time(w['start']), _fmt_time(w['end'])))
        add('</tbody></table><p class="muted small">High: readings may be wrong (power). Medium: late or missing (heat). '
            'Each window is widened by 2 minutes on both sides.</p>')
    else:
        add('<p class="muted">No window in this period.</p>')
    add('</section>')
    # 10 method
    add('<section><h2><span class="n">10</span>Method, rules and references</h2>')
    add('<p>Each node is judged against its own recent past. Counts (under-voltage events, hot minutes, reboots, peripheral '
        'errors) use an exact Poisson test of the recent count against the node\'s baseline rate; trends (supply voltage, '
        'disk) use the Theil-Sen slope; uptime uses the median and median absolute deviation of its own daily uptime. A '
        'detector with too little data stays silent.</p>')
    add('<table class="rules"><thead><tr><th>Rule</th><th>Value</th></tr></thead><tbody>%s</tbody></table>'
        % ''.join('<tr><td>%s</td><td>%s</td></tr>' % (e(k.replace('_', ' ')), e(v)) for k, v in sorted(report['rules'].items())))
    add('<h3>References</h3><ol class="refs">%s</ol></section>'
        % ''.join('<li>%s. <a href="%s">%s</a></li>' % (e(t_), e(u), e(u)) for t_, u in REFERENCES))
    add('</main><footer>%s · edge-intelligence %s · part of the Edge Fleet Ecosystem with EdgeShell and SenseHive · '
        'generated automatically, read only</footer></body></html>' % (e(org or 'EdgeShell'), e(__version__)))
    return ''.join(h)


def _list(fs, empty):
    if not fs:
        return '<p class="muted">%s</p>' % e(empty)
    return '<ul>%s</ul>' % ''.join('<li><b>%s</b>: %s</li>' % (e(f['node_name']), e(f['title'])) for f in fs)


def _p(v):
    if v is None:
        return '-'
    col = C['bad'] if v >= 0.7 else (C['warn'] if v >= 0.4 else C['ok'])
    return '<b style="color:%s">%.2f</b>' % (col, v)


CSS = """
*{box-sizing:border-box}body{margin:0;font:14px/1.55 Inter,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#0f172a;background:#f6f7fb}
.cover{background:linear-gradient(120deg,#0b1020,#2e1065 55%,#082f49);color:#fff;padding:36px 48px 28px}
.brandline{display:flex;align-items:center;gap:10px;font-weight:800;letter-spacing:.3px;color:#e9d5ff}
.logo{display:inline-grid;place-items:center;width:34px;height:34px;border-radius:9px;background:linear-gradient(135deg,#7c3aed,#0ea5e9);color:#fff;font-size:13px}
.sep{opacity:.5}h1{font-size:34px;margin:14px 0 4px;letter-spacing:-.5px}.sub{color:#cbd5e1}
.credits{margin-top:22px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:14px;padding:14px 16px}
.credits-t{font-size:11.5px;letter-spacing:1.6px;text-transform:uppercase;color:#c4b5fd;font-weight:800;margin-bottom:8px}
.credit-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:8px;margin-bottom:8px}
.credit{background:#fff;color:#334155;border-left:4px solid;border-radius:10px;padding:8px 10px;font-size:12px}
.credit b{display:block;font-size:13px}.credits .small{color:#cbd5e1}
main{max-width:1100px;margin:0 auto;padding:10px 24px 40px}
section{background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:20px 24px;margin:18px 0;break-inside:avoid-page}
h2{margin:0 0 12px;font-size:20px;display:flex;align-items:center;gap:10px}h3{font-size:15px;margin:16px 0 6px}
.n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:8px;background:#ede9fe;color:#6d28d9;font-size:14px}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px;margin-bottom:12px}
.kpi{border:1px solid #e2e8f0;border-radius:12px;padding:10px 12px}.kpi .v{font-size:26px;font-weight:800}.kpi .l{color:#64748b;font-size:12px}
.narr{background:#f5f3ff;border:1px solid #ddd6fe;border-radius:12px;padding:12px 14px;margin:10px 0}.narr p{margin:6px 0 0}
.tag{font-size:11.5px;color:#6d28d9;font-weight:700}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}@media(max-width:760px){.two{grid-template-columns:1fr}.cover{padding:24px}}
table{width:100%;border-collapse:collapse;font-size:13px;margin:6px 0}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #e2e8f0;vertical-align:top}
th{color:#64748b;font-size:11.5px;text-transform:uppercase;letter-spacing:.04em}
.muted{color:#64748b}.small{font-size:12px}.pill{display:inline-block;border:1px solid currentColor;border-radius:999px;padding:0 8px;font-size:11.5px;font-weight:700;margin-left:6px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
.node{border:1px solid #e2e8f0;border-radius:12px;padding:12px 14px;margin:10px 0;break-inside:avoid}.node-h{font-size:15px}
.reasons{margin:6px 0 8px;padding-left:18px;font-size:13px}
.minis{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}@media(max-width:900px){.minis{grid-template-columns:repeat(2,1fr)}}
.mini{border:1px solid #f1f5f9;border-radius:10px;padding:6px 8px}.mini-t{font-size:12px;color:#334155}.mini-s{font-size:11px;color:#94a3b8}
.chart{max-width:100%}.refs li{margin:3px 0;font-size:12.5px}.refs a{color:#0369a1;word-break:break-all}
.rules td:first-child{text-transform:none}footer{text-align:center;color:#94a3b8;font-size:12px;padding:20px}
@media print{body{background:#fff}section{border:0;padding:8px 0}.cover{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""
