"""The report: six A4 pages, one glance each, made to print (and to become the PDF, report_pdf.py).

  1 At a glance          health of the fleet, ratios, response rate, what to act on now and the action
  2 Fleet trends         day by day across the window, findings by kind and severity, the worst nodes
  3 Nodes to act on      a day-by-day state map of the flagged nodes, and a card for each of the worst
  4 Risk and data        product life cycle, failure modes, hours of data to trust less, what travels together
  5 How it is made       the pipeline and the role of every part of the ecosystem, method, rules, acronyms

Charts are inline SVG drawn in the style of Apache ECharts (palette, rounded bars, donut, heatmap):
the report runs no script at all (it is served with a CSP that forbids scripts), works offline, as an
attachment, and prints exactly as shown. Every value from the data is escaped.
"""
import math
from datetime import datetime, timedelta
from html import escape

from edge_intelligence import memory


# Apache ECharts' default palette, mapped to meanings
C = {'ink': '#0f172a', 'mute': '#64748b', 'line': '#e5e7eb', 'soft': '#f8fafc', 'blue': '#5470c6', 'green': '#3ba272',
     'yellow': '#fac858', 'red': '#ee6666', 'cyan': '#73c0de', 'orange': '#fc8452', 'purple': '#9a60b4',
     'gray': '#a3a3a3', 'brand': '#4f46e5', 'brand2': '#0ea5e9', 'amber': '#f59e0b', 'crit': '#dc2626'}
SEV = {'critical': C['crit'], 'warning': C['amber'], 'info': C['mute']}
KIND = {'power': 'Power', 'power-trend': 'Supply trend', 'thermal': 'Heat', 'throttling': 'Throttling',
        'availability': 'Uptime', 'reboots': 'Reboots', 'storage': 'Storage', 'peripheral': 'Peripheral',
        'silent': 'Silent'}
KIND_COLOR = {'power': C['red'], 'power-trend': C['orange'], 'thermal': C['orange'], 'throttling': C['yellow'],
              'availability': C['blue'], 'reboots': C['purple'], 'storage': C['cyan'], 'peripheral': C['green'],
              'silent': C['gray']}
STATE = [('ok', 'Normal', '#bbf7d0'), ('partial', 'Partly down', '#fde68a'), ('hot', 'Hot (70 C+)', C['orange']),
         ('uv', 'Under-voltage', C['purple']), ('down', 'Down', C['crit']), ('none', 'No data', '#e5e7eb')]
ECOSYSTEM = [
    ('Heartbeat agent', 'On every node: an encrypted heartbeat and a signed last will', 'Node', C['green']),
    ('EdgeShell', 'Fleet control plane: reads every node over SSH, rolls up by the hour, keeps the data lake',
     'Collect', C['blue']),
    ('SenseHive', 'Heartbeat hub: verifies every beat, on several brokers at once', 'Collect', C['green']),
    ('Data lake', 'MariaDB replica: history that cannot be erased, read here with a read-only account',
     'Store', C['cyan']),
    ('edge-intelligence L1', 'Statistics and machine learning: every number in this report', 'Analyse', C['brand']),
    ('edge-intelligence L2', 'Local language model (llama.cpp): the summary only, every number checked',
     'Analyse', C['brand2']),
    ('edge-intelligence L3', 'Kev: an independent second opinion on each node', 'Analyse', C['purple']),
    ('host-guard', 'Guards the server: patches, advisories, encrypted off-site backups', 'Protect', C['red']),
    ('StreamBridge', 'Site cameras through EdgeShell, for checks on the ground', 'Act', C['orange']),
]
ACRONYMS = [('UV', 'Under-voltage: the supply fell below about 4.63 V'), ('PSU', 'Power supply unit'),
            ('SSH', 'Secure shell: how EdgeShell reads each node'), ('MQTT', 'The messaging protocol of the heartbeat'),
            ('VPN', 'Private network to the nodes (Tailscale)'), ('ELT', 'Extract, load, then transform in the database'),
            ('MAD', 'Median absolute deviation: a spread that ignores outliers'),
            ('ML', 'Machine learning'), ('LLM', 'Large language model, here a small local one'),
            ('ROC AUC', 'How well a model ranks risky nodes above safe ones (0.5 chance, 1 perfect)'),
            ('KPI', 'Key performance indicator'), ('SD', 'The memory card a node runs from'),
            ('RTU', 'Remote terminal unit'), ('LAN', 'The local network at a site')]
REFERENCES = [
    ('Raspberry Pi, vcgencmd get_throttled (under-voltage and throttling flags)',
     'https://www.raspberrypi.com/documentation/computers/os.html'),
    ('Raspberry Pi Ltd, Cooling a Raspberry Pi device (white paper)',
     'https://pip.raspberrypi.com/documents/RP-003608-WP-Cooling-a-Raspberry-Pi-device.pdf'),
    ('M. Zheng et al., Understanding the robustness of SSDs under power fault, FAST 2013',
     'https://www.ece.iastate.edu/~mai/docs/papers/2013_FAST_SSD.pdf'),
    ('Modbus over Serial Line V1.02', 'https://cars.uchicago.edu/software/epics/Modbus_over_serial_line_V1_02.pdf'),
    ('Theil (1950), Sen (1968): robust trend', 'https://en.wikipedia.org/wiki/Theil%E2%80%93Sen_estimator'),
    ('Spearman (1904): rank correlation', 'https://en.wikipedia.org/wiki/Spearman%27s_rank_correlation_coefficient'),
    ('Rousseeuw (1987): silhouettes', 'https://doi.org/10.1016/0377-0427(87)90125-7'),
    ('L. Breiman (2001): random forests', 'https://doi.org/10.1023/A:1010933404324'),
    ('Kev, open decision models (Apache-2.0)', 'https://github.com/jaredpalmer/kev'),
    ('llama.cpp (MIT)', 'https://github.com/ggml-org/llama.cpp'),
]
FAILURE_MODES = [
    ('Power supply', 'Readings wrong or missing; SD writes can be damaged', {'power', 'power-trend'}),
    ('Heat and throttling', 'Readings late or missing; timestamps drift', {'thermal', 'throttling'}),
    ('Storage', 'Logging stops when full; a worn card corrupts files', {'storage'}),
    ('Unstable node', 'Gaps in every series while down or restarting', {'availability', 'reboots', 'silent'}),
    ('Peripheral', 'A meter stops answering: gaps, stale values', {'peripheral'}),
]
FM_COLOR = [C['red'], C['amber'], C['cyan'], C['blue'], C['green']]
LIFECYCLE = [('Power', {'power', 'power-trend'}), ('Heat', {'thermal', 'throttling'}), ('Storage', {'storage'}),
             ('Uptime', {'availability', 'reboots', 'silent'}), ('Peripherals', {'peripheral'})]
LEVEL = {'critical': 2, 'warning': 1}


def e(v):
    return escape('' if v is None else str(v), quote=True)


def _when(iso, fmt='%d %b %Y %H:%M UTC'):
    try:
        return datetime.fromisoformat(str(iso).rstrip('Z')).strftime(fmt)
    except ValueError:
        return str(iso)


def _num(v, d=0):
    if v is None:
        return '-'
    return ('{:,.%df}' % d).format(v)


# ------------------------------------------------------------------ charts (SVG, ECharts style)
def donut(parts, size=150, label='', sub=''):
    """parts: [(name, value, color)]. A ring with the total in the middle."""
    total = sum(v for _, v, _ in parts) or 1
    r, w, cx = size / 2 - 12, 20, size / 2
    out = ['<svg viewBox="0 0 %d %d" width="%d" height="%d" role="img" aria-label="%s">' % (size, size, size, size, e(label))]
    a = -math.pi / 2
    for _, v, col in parts:
        if not v:
            continue
        b = a + 2 * math.pi * v / total
        if v == total:
            out.append('<circle cx="%s" cy="%s" r="%s" fill="none" stroke="%s" stroke-width="%d"/>' % (cx, cx, r, col, w))
        else:
            large = 1 if b - a > math.pi else 0
            x1, y1, x2, y2 = cx + r * math.cos(a), cx + r * math.sin(a), cx + r * math.cos(b), cx + r * math.sin(b)
            out.append('<path d="M%.2f %.2f A%.2f %.2f 0 %d 1 %.2f %.2f" fill="none" stroke="%s" stroke-width="%d"/>'
                       % (x1, y1, r, r, large, x2, y2, col, w))
        a = b
    out.append('<text x="%s" y="%s" text-anchor="middle" font-size="26" font-weight="800" fill="%s">%s</text>'
               % (cx, cx + 6, C['ink'], e(label)))
    out.append('<text x="%s" y="%s" text-anchor="middle" font-size="10" fill="%s">%s</text></svg>'
               % (cx, cx + 22, C['mute'], e(sub)))
    return ''.join(out)


def hbars(items, width=330, bar=13, gap=6, label_w=128, unit=''):
    """items: [(label, value, color)] as horizontal bars, values at the end."""
    if not items:
        return '<div class="empty">Nothing to show.</div>'
    top = max(v for _, v, _ in items) or 1
    h = len(items) * (bar + gap) + 4
    span = width - label_w - 46
    out = ['<svg viewBox="0 0 %d %d" width="100%%" role="img">' % (width, h)]
    for i, (lab, v, col) in enumerate(items):
        y = i * (bar + gap) + 2
        w = max(2, span * v / top)
        out.append('<text x="0" y="%.1f" font-size="10" fill="%s">%s</text>' % (y + bar - 3, C['ink'], e(str(lab)[:22])))
        out.append('<rect x="%d" y="%d" width="%.1f" height="%d" rx="3" fill="%s"/>' % (label_w, y, w, bar, col))
        out.append('<text x="%.1f" y="%.1f" font-size="10" font-weight="700" fill="%s">%s%s</text>'
                   % (label_w + w + 5, y + bar - 3, C['ink'], e(_num(v, 1 if isinstance(v, float) else 0)), e(unit)))
    out.append('</svg>')
    return ''.join(out)


def stacked(rows, segs, width=330, bar=15, gap=7, label_w=92):
    """rows: [(label, {seg: n})]; segs: [(seg, name, color)]. Horizontal stacked bars with a legend."""
    if not rows:
        return '<div class="empty">No findings.</div>'
    top = max(sum(r.values()) for _, r in rows) or 1
    h = len(rows) * (bar + gap) + 24
    span = width - label_w - 34
    out = ['<svg viewBox="0 0 %d %d" width="100%%" role="img">' % (width, h)]
    lx = label_w
    for _, name, col in segs:
        out.append('<rect x="%d" y="0" width="9" height="9" rx="2" fill="%s"/><text x="%d" y="8.5" font-size="9.5" fill="%s">%s</text>'
                   % (lx, col, lx + 12, C['mute'], e(name)))
        lx += 12 + 6 * len(name) + 12
    for i, (lab, r) in enumerate(rows):
        y = 18 + i * (bar + gap)
        out.append('<text x="0" y="%.1f" font-size="10" fill="%s">%s</text>' % (y + bar - 4, C['ink'], e(lab)))
        x = label_w
        for seg, _, col in segs:
            v = r.get(seg, 0)
            if v:
                w = span * v / top
                out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="%s"/>' % (x, y, w, bar, col))
                x += w
        out.append('<text x="%.1f" y="%.1f" font-size="10" font-weight="700" fill="%s">%d</text>'
                   % (x + 4, y + bar - 4, C['ink'], sum(r.values())))
    out.append('</svg>')
    return ''.join(out)


def lines(days, series, recent_from, width=700, height=160, ymax=None):
    """days: labels; series: [(name, values, color)]. Lines with a soft area, the judged window shaded."""
    n = len(days)
    if not n:
        return '<div class="empty">No data.</div>'
    left, right, top, bottom = 34, 8, 22, 20
    vals = [v for _, s, _ in series for v in s if v is not None]
    hi = ymax or (max(vals) if vals else 1) or 1
    pw, ph = width - left - right, height - top - bottom

    def X(i):
        return left + pw * (i / max(1, n - 1))

    def Y(v):
        return top + ph * (1 - v / hi)
    out = ['<svg viewBox="0 0 %d %d" width="100%%" role="img">' % (width, height)]
    if 0 <= recent_from < n:
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="%s" opacity="0.07"/>'
                   % (X(recent_from), top, X(n - 1) - X(recent_from), ph, C['brand']))
        out.append('<text x="%.1f" y="%d" font-size="9" fill="%s">judged period</text>' % (X(recent_from) + 4, top + 11, C['brand']))
    for k in range(5):
        v = hi * k / 4
        out.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="%s"/>' % (left, width - right, Y(v), Y(v), C['line']))
        out.append('<text x="%d" y="%.1f" font-size="9" fill="%s" text-anchor="end">%s</text>' % (left - 4, Y(v) + 3, C['mute'], e(_num(v))))
    for i in range(0, n, max(1, n // 7)):
        out.append('<text x="%.1f" y="%d" font-size="9" fill="%s" text-anchor="middle">%s</text>' % (X(i), height - 5, C['mute'], e(days[i][5:])))
    lx = left
    for name, s, col in series:
        pts = [(X(i), Y(v)) for i, v in enumerate(s) if v is not None]
        if pts:
            path = 'M' + ' L'.join('%.1f %.1f' % q for q in pts)
            out.append('<path d="%s L%.1f %.1f L%.1f %.1f Z" fill="%s" opacity="0.10"/>' % (path, pts[-1][0], Y(0), pts[0][0], Y(0), col))
            out.append('<path d="%s" fill="none" stroke="%s" stroke-width="2" stroke-linejoin="round"/>' % (path, col))
        out.append('<rect x="%d" y="4" width="14" height="3" rx="1.5" fill="%s"/><text x="%d" y="9" font-size="9.5" fill="%s">%s</text>'
                   % (lx, col, lx + 18, C['mute'], e(name)))
        lx += 18 + int(5.4 * len(name)) + 16
    out.append('</svg>')
    return ''.join(out)


def heatmap(rows, n_days, start_day, recent_from, width=700, label_w=150, cell_h=12):
    """rows: [(label, [state per day])] as a day-by-day state map, the judged days outlined."""
    colors = {k: c for k, _, c in STATE}
    cw = (width - label_w - 4) / max(1, n_days)
    h = len(rows) * (cell_h + 2) + 34
    out = ['<svg viewBox="0 0 %d %d" width="100%%" role="img">' % (width, h)]
    for d in range(0, n_days, max(1, n_days // 7)):
        out.append('<text x="%.1f" y="10" font-size="9" fill="%s">%s</text>'
                   % (label_w + d * cw, C['mute'], e((start_day + timedelta(days=d)).strftime('%d %b'))))
    rx = label_w + recent_from * cw
    out.append('<rect x="%.1f" y="14" width="%.1f" height="%d" fill="none" stroke="%s" stroke-width="1.5" rx="3"/>'
               % (rx - 1, width - rx - 2, len(rows) * (cell_h + 2) + 2, C['brand']))
    for i, (lab, states) in enumerate(rows):
        y = 16 + i * (cell_h + 2)
        out.append('<text x="0" y="%.1f" font-size="9.5" fill="%s">%s</text>' % (y + cell_h - 3, C['ink'], e(str(lab)[:26])))
        for d, st in enumerate(states):
            out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" rx="2" fill="%s"/>'
                       % (label_w + d * cw, y, max(1, cw - 1.5), cell_h, colors[st]))
    ly = 16 + len(rows) * (cell_h + 2) + 8
    lx = label_w
    for _, name, col in STATE:
        out.append('<rect x="%d" y="%d" width="10" height="10" rx="2" fill="%s"/><text x="%d" y="%d" font-size="9.5" fill="%s">%s</text>'
                   % (lx, ly, col, lx + 14, ly + 9, C['mute'], e(name)))
        lx += 14 + int(5.3 * len(name)) + 14
    out.append('</svg>')
    return ''.join(out)


def spark(values, color, width=150, height=30):
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2:
        return '<span class="note">no data</span>'
    lo, hi = min(v for _, v in pts), max(v for _, v in pts)
    hi = hi if hi > lo else lo + 1
    n = len(values)
    path = ' L'.join('%.1f %.1f' % (2 + (width - 4) * i / (n - 1), height - 3 - (height - 6) * (v - lo) / (hi - lo)) for i, v in pts)
    return ('<svg viewBox="0 0 %d %d" width="%d" height="%d" role="img"><path d="M%s" fill="none" stroke="%s" stroke-width="1.8" '
            'stroke-linejoin="round"/></svg>' % (width, height, width, height, path, color))


def meter(label, pct, color, note=''):
    v = 0.0 if pct is None else max(0.0, min(100.0, pct))
    return ('<div class="meter"><div class="meter-h"><span>%s</span><b>%s%%</b></div><div class="meter-t"><div style="width:%.1f%%;background:%s">'
            '</div></div><div class="meter-n">%s</div></div>' % (e(label), e(_num(pct, 1)), v, color, e(note)))


def pipeline():
    steps = [('Node', 'readings, peripherals,|heartbeat agent', C['green']),
             ('Collect', 'EdgeShell (SSH),|SenseHive (MQTT)', C['blue']),
             ('Store', 'MariaDB, hourly rollups,|data lake replica', C['cyan']),
             ('Analyse', 'L1 statistics and ML,|L2 LLM, L3 Kev', C['brand']),
             ('Report', 'this PDF, Insights,|API, web view', C['orange'])]
    w, bw = 700, 124
    gap = (w - bw * len(steps)) / (len(steps) - 1)
    out = ['<svg viewBox="0 0 %d 90" width="100%%" role="img" aria-label="Pipeline"><defs><marker id="ar" viewBox="0 0 10 10" refX="8" '
           'refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0L10 5L0 10z" fill="%s"/></marker></defs>' % (w, C['mute'])]
    for i, (name, txt, col) in enumerate(steps):
        x = i * (bw + gap)
        out.append('<rect x="%.1f" y="4" width="%d" height="78" rx="10" fill="%s" fill-opacity="0.08" stroke="%s"/>' % (x, bw, col, col))
        out.append('<text x="%.1f" y="26" font-size="12.5" font-weight="800" fill="%s">%d  %s</text>' % (x + 10, col, i + 1, e(name)))
        for j, ln in enumerate(txt.split('|')):
            out.append('<text x="%.1f" y="%d" font-size="9.5" fill="%s">%s</text>' % (x + 10, 46 + j * 14, C['ink'], e(ln)))
        if i < len(steps) - 1:
            out.append('<path d="M%.1f 43 L%.1f 43" stroke="%s" stroke-width="1.6" marker-end="url(#ar)"/>'
                       % (x + bw + 2, x + bw + gap - 2, C['mute']))
    out.append('</svg>')
    return ''.join(out)


# ------------------------------------------------------------------ helpers on the data
def _key(f):
    """The one number that says it, for a table cell."""
    ev = f.get('evidence') or {}
    k = f['kind']
    if k == 'power' and 'events_recent' in ev:
        return '%s UV events' % _num(ev['events_recent'])
    if k == 'availability' and 'uptime_recent_percent' in ev:
        return 'up %s%% (usually %s%%)' % (_num(ev['uptime_recent_percent'], 1), _num(ev.get('uptime_usual_percent'), 1))
    if k == 'storage' and ev.get('disk_percent') is not None:
        return 'disk %.0f%% full' % ev['disk_percent'] + (', %.0f days to 95%%' % ev['days_to_95_percent']
                                                       if ev.get('days_to_95_percent') is not None else '')
    if k == 'thermal' and 'hot_minutes_recent' in ev:
        return '%s min at 70 C+' % _num(ev['hot_minutes_recent'])
    if k == 'reboots' and 'reboots_recent' in ev:
        return '%s reboots' % _num(ev['reboots_recent'])
    if k == 'peripheral' and ev.get('device'):
        return '%s %s: %s drop%s' % (ev.get('bus', ''), ev['device'], _num(ev.get('events_recent')), '' if ev.get('events_recent') == 1 else 's')
    if k == 'throttling' and 'throttled_minutes_recent' in ev:
        return '%s min throttled' % _num(ev['throttled_minutes_recent'])
    return (f.get('title') or '').split(',')[0][:48]


def _states(s):
    up_s, uv_s, t_s = s.get('uptime') or [], s.get('under_voltage') or [], s.get('temp_max') or []
    out = []
    for i, up in enumerate(up_s):
        uv = uv_s[i] if i < len(uv_s) else None
        t = t_s[i] if i < len(t_s) else None
        if up is None:
            out.append('none')
        elif up < 50:
            out.append('down')
        elif uv:
            out.append('uv')
        elif t is not None and t >= 70:
            out.append('hot')
        elif up < 95:
            out.append('partial')
        else:
            out.append('ok')
    return out


def _span(p):
    """'all week' for the usual 7 days, else 'the whole period' (a chosen period, 0.2.0)."""
    return 'all week' if int(p.get('recent_days') or 7) == 7 else 'the whole period'


def _level(fs):
    return max(LEVEL.get(x['severity'], 0) for x in fs)


def cover(rank, by_node, groups, limit, level=None):
    """Rows for a table: every node at the highest level first, then at least one node per group (kind of
    problem) that has any finding, then the rest by rank, up to `limit`. Returns (rows, left_out). A storage
    or peripheral warning is never pushed out by a dozen power findings that score higher (0.1.4)."""
    pool = [n for n in rank if level is None or _level(by_node[n]) == level]

    def has(n, group):
        return any(f['kind'] in group for f in by_node[n])
    # one row for each kind of problem that only lower-ranked nodes show, reserved before the rest
    top = [n for n in pool if _level(by_node[n]) == 2]
    reps = []
    for group in groups:
        if not any(has(n, group) for n in top):
            first = next((n for n in pool if n not in reps and has(n, group)), None)
            if first:
                reps.append(first)
    reps = reps[:limit]
    rows = top[:limit - len(reps)] + [n for n in reps if n not in top[:limit - len(reps)]]
    rows = rows[:limit]
    for n in pool:
        if len(rows) >= limit:
            break
        if n not in rows:
            rows.append(n)
    rows.sort(key=lambda n: rank.index(n))
    return rows, [n for n in pool if n not in rows]


def _value(fs):
    """The figure for a life-cycle cell (disk percent, events, minutes, uptime), or ''."""
    f = max(fs, key=lambda x: (LEVEL.get(x['severity'], 0), x['score']))
    ev = f.get('evidence') or {}
    for key, fmt in (('disk_percent', '%.0f%%'), ('events_recent', '%d ev'), ('hot_minutes_recent', '%d min'),
                     ('throttled_minutes_recent', '%d min'), ('uptime_recent_percent', '%.0f%% up'),
                     ('reboots_recent', '%d reboots')):
        if ev.get(key) is not None:
            return fmt % ev[key]
    return ''


# ------------------------------------------------------------------ the document
LIKE_ON_CARD = memory.CITE_SCORE   # a node card cites a past case only this close: at 0.35 to 0.45 the wrong kind showed


def render(report):
    b = report.get('branding') or {}
    org = b.get('organisation') or ''
    title = b.get('title') or 'Fleet Intelligence Report'
    t, p = report['totals'], report['period']
    ov = report.get('overview') or {}
    cov = ov.get('coverage') or {}
    findings = report['findings']
    by_node = {}
    for f in findings:
        by_node.setdefault(f['node_name'], []).append(f)
    rank = sorted(by_node, key=lambda n: (-_level(by_node[n]), -max(x['score'] for x in by_node[n]), n))
    daily = report.get('fleet_daily') or []
    recent_from = max(0, len(daily) - int(p.get('recent_days') or 7))
    h = []
    add = h.append
    add('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">')
    add('<title>%s</title><style>%s</style></head><body>' % (e(title + ' | edge-intelligence'), CSS))

    def head(n, name, sub=''):
        add('<table class="ph"><tr><td class="ph-l"><span class="mark">ei</span> <b>edge-intelligence</b> <span class="pw">powered by EdgeShell</span>'
            '</td><td class="ph-r">%s <span class="pg">%s</span></td></tr></table><h2>%s<span class="h2s">%s</span></h2>'
            % (e(org), e(_when(report['generated_at'], '%d %b %Y')), e(name), e(sub)))

    # ---- page 1: at a glance
    act, watch = ov.get('act_now', 0), ov.get('watch', 0)
    off, healthy = ov.get('offline', 0), ov.get('healthy', t['nodes'])
    add('<section class="page">')
    add('<div class="cover"><div class="brand"><span class="mark big">ei</span><div><div class="bt">edge-intelligence</div>'
        '<div class="bs">powered by EdgeShell · Edge Fleet Ecosystem</div></div></div><h1>%s</h1>'
        '<div class="meta">%s%sLast %d days, %s to %s, against the %d days before · generated %s</div></div>'
        % (e(title), e(org) + ' · ' if org else '', 'Prepared for ' + e(b['prepared_for']) + ' · ' if b.get('prepared_for') else '',
           p['recent_days'], e(p['recent_from'][:10]), e(p['to'][:10]), p['baseline_days'], e(_when(report['generated_at']))))
    add('<div class="kpis">')
    for label, v, col, note in (('Nodes', _num(t['nodes']), C['ink'], 'in the fleet'),
                                ('Healthy', '%s%%' % _num(ov.get('healthy_pct')), C['green'], '%s nodes' % _num(healthy)),
                                ('Act now', _num(act), C['crit'], 'critical'), ('Watch', _num(watch), C['amber'], 'warnings'),
                                ('Offline ' + _span(p), _num(off), C['mute'], 'never answered'),
                                ('Response rate', '%s%%' % _num(cov.get('response_pct'), 1), C['blue'], 'polls answered'),
                                ('Data at risk', '%s h' % _num(ov.get('risk_hours_total')), C['purple'], 'to trust less')):
        add('<div class="kpi"><div class="kv" style="color:%s">%s</div><div class="kl">%s</div><div class="kn">%s</div></div>'
            % (col, e(v), e(label), e(note)))
    add('</div><div class="row"><div class="card c1"><div class="ct">Fleet health</div>')
    parts = [('Healthy', healthy, C['green']), ('Watch', watch, C['amber']), ('Act now', act, C['crit']), ('Offline', off, C['gray'])]
    add(donut(parts, size=128, label=_num(t['nodes']), sub='nodes'))
    add('<div class="legend">%s</div></div>' % ''.join('<span><i style="background:%s"></i>%s <b>%s</b></span>' % (col, e(n), e(_num(v)))
                                                       for n, v, col in parts))
    sig = cov.get('by_signal_pct') or {}
    add('<div class="card c2"><div class="ct">Ratios and response</div>')
    add(meter('Response rate', cov.get('response_pct'), C['blue'], 'SSH %s%%, heartbeat only %s%%, VPN only %s%%'
              % (_num(sig.get('ssh'), 1), _num(sig.get('heartbeat_only'), 1), _num(sig.get('vpn_only'), 1))))
    add(meter('Data completeness', cov.get('completeness_pct'), C['cyan'], 'node-hours with readings'))
    add(meter('Reporting in the last 24 h', cov.get('reporting_24h_pct'), C['green'],
              '%s of %s nodes' % (_num(cov.get('reporting_24h')), _num(t['nodes']))))
    add(meter('Flagged', ov.get('flag_ratio_pct'), C['amber'], 'act now or watch'))
    add(meter('Critical', ov.get('critical_ratio_pct'), C['crit'], 'need action now'))
    add('</div></div>')
    add('<div class="lead">%s</div>' % e(('%d node%s need action now and %d to watch; %d did not answer ' + _span(p) + '. Response rate %s%%.')
                                         % (act, '' if act == 1 else 's', watch, off, _num(cov.get('response_pct'), 1))))
    if report.get('narrative'):
        add('<div class="narr"><span>Summary by the local language model; every number in it was checked</span>%s</div>'
            % e(report['narrative']))
    crit = [n for n in rank if _level(by_node[n]) == 2]
    add('<div class="card"><div class="ct">Act now<span class="cts">%d node%s, worst first</span></div>' % (len(crit), '' if len(crit) == 1 else 's'))
    if crit:
        add('<table class="t"><thead><tr><th>Node</th><th>Issue</th><th>Evidence, last %d days</th><th>Action</th></tr></thead><tbody>'
            % p['recent_days'])
        for n in crit[:8]:
            f = max((x for x in by_node[n] if x['severity'] == 'critical'), key=lambda x: x['score'])
            add('<tr><td><b>%s</b></td><td><span class="pill" style="background:%s">%s</span></td><td>%s</td><td>%s</td></tr>'
                % (e(n), KIND_COLOR.get(f['kind'], C['gray']), e(KIND.get(f['kind'], f['kind'])), e(_key(f)), e(f.get('action') or '')))
        add('</tbody></table>')
        if len(crit) > 8:
            add('<div class="note">and %d more on page 3</div>' % (len(crit) - 8))
    else:
        add('<div class="empty">Nothing critical in this period.</div>')
    add('</div>')
    kinds_all = sorted({f['kind'] for f in findings})
    wl, _ = cover(rank, by_node, [{k} for k in kinds_all], 5, level=1)    # one per kind of problem first (0.1.4)
    n_watch = sum(1 for n in rank if _level(by_node[n]) == 1)
    if wl:
        add('<div class="card"><div class="ct">Watch list<span class="cts">%d nodes; one of each kind of problem first'
            '</span></div><table class="t">' % n_watch)
        for n in wl:
            f = max(by_node[n], key=lambda x: (LEVEL.get(x['severity'], 0), x['score']))
            add('<tr><td><b>%s</b></td><td><span class="pill" style="background:%s">%s</span></td><td>%s</td><td>%s</td></tr>'
                % (e(n), KIND_COLOR.get(f['kind'], C['gray']), e(KIND.get(f['kind'], f['kind'])), e(_key(f)), e(f.get('action') or '')))
        add('</table></div>')
    add('</section>')

    # ---- page 2: fleet trends
    add('<section class="page">')
    head(2, 'Fleet trends', 'day by day across the window')
    days = [d['day'] for d in daily]
    add('<div class="card"><div class="ct">Nodes affected each day</div>%s</div>' % lines(
        days, [('Under-voltage', [d['under_voltage'] for d in daily], C['purple']), ('Hot', [d['hot'] for d in daily], C['orange']),
               ('Rebooted', [d['rebooted'] for d in daily], C['blue'])], recent_from, height=200))
    add('<div class="card"><div class="ct">Response rate and share of nodes mostly down</div>%s</div>' % lines(
        days, [('Response rate %', [d['response_pct'] for d in daily], C['green']),
               ('Nodes mostly down %', [round(100 * d['mostly_down'] / d['reporting'], 1) if d['reporting'] else None
                                        for d in daily], C['gray'])], recent_from, height=170, ymax=100))
    kinds = {}
    for f in findings:
        kinds.setdefault(f['kind'], {}).setdefault(f['severity'], 0)
        kinds[f['kind']][f['severity']] += 1
    add('<div class="row"><div class="card c2"><div class="ct">Findings by kind and severity</div>%s</div>' % stacked(
        sorted(((KIND.get(k, k), v) for k, v in kinds.items()), key=lambda r: -sum(r[1].values())),
        [('critical', 'Critical', C['crit']), ('warning', 'Warning', C['amber']), ('info', 'Info', C['gray'])]))
    rb = sorted(((f['node_name'], (f.get('evidence') or {}).get('reboots_recent', 0)) for f in findings if f['kind'] == 'reboots'),
                key=lambda x: -x[1])[:8]
    add('<div class="card c2"><div class="ct">Most reboots<span class="cts">last %d days</span></div>%s</div></div>'
        % (p['recent_days'], hbars([(n, v, C['purple']) for n, v in rb])))
    uv = sorted(((f['node_name'], (f.get('evidence') or {}).get('events_recent', 0)) for f in findings if f['kind'] == 'power'),
                key=lambda x: -x[1])[:8]
    add('<div class="card"><div class="ct">Most under-voltage events<span class="cts">last %d days</span></div>%s</div>'
        % (p['recent_days'], hbars([(n, v, C['red']) for n, v in uv], width=700, label_w=150)))
    add('</section>')

    # ---- page 3: nodes to act on
    add('<section class="page">')
    head(3, 'Nodes that need attention', 'state day by day, then the worst in detail')
    series = report.get('series') or {}
    rows = [(n, _states(series[n])) for n in rank if n in series][:22]
    if rows:
        n_days = len(rows[0][1])
        start = datetime.fromisoformat(next(iter(series.values()))['start'].rstrip('Z'))
        add('<div class="card"><div class="ct">Day-by-day state<span class="cts">the judged period is outlined</span></div>%s</div>'
            % heatmap(rows, n_days, start, max(0, n_days - int(p['recent_days']))))
    cards = []
    for n in rank[:8]:
        fs = sorted(by_node[n], key=lambda x: (-LEVEL.get(x['severity'], 0), -x['score']))
        top = fs[0]
        s = series.get(n) or {}
        if top['kind'] in ('power', 'power-trend', 'throttling'):
            metric = ('under_voltage', C['purple'], 'under-voltage minutes a day')
        elif top['kind'] == 'thermal':
            metric = ('temp_max', C['orange'], 'peak temperature a day')
        else:
            metric = ('uptime', C['blue'], 'uptime % a day')
        like = max((r for x in fs for r in x.get('similar') or [] if (r.get('score') or 0) >= LIKE_ON_CARD),
                   key=lambda r: r['score'], default=None)
        like = ('<div class="nl">Like before: %s (%s)</div>' % (e(like['template'][:110]), e(like.get('outcome') or 'no outcome recorded'))
                if like else '')
        cards.append('<div class="ncard" style="border-left-color:%s"><div class="nh"><b>%s</b>%s</div><div class="nk">%s</div>'
            '<div class="ns">%s<span>%s</span></div><div class="na">%s</div>%s</div>'
            % (SEV.get(top['severity'], C['mute']), e(n),
               ''.join('<span class="pill sm" style="background:%s">%s</span>' % (KIND_COLOR.get(x['kind'], C['gray']), e(KIND.get(x['kind'], x['kind'])))
                       for x in fs[:3]),
               e(' · '.join(_key(x) for x in fs[:3])), spark(s.get(metric[0]) or [], metric[1]), e(metric[2]), e(top.get('action') or ''), like))
    add('<table class="cards">%s</table>' % ''.join('<tr>%s</tr>' % ''.join('<td>%s</td>' % c for c in cards[i:i + 2])
                                                   for i in range(0, len(cards), 2)))
    if ov.get('offline_nodes'):
        names = ov['offline_nodes']
        add('<div class="card"><div class="ct">Offline %s<span class="cts">%d nodes never answered: retire them or check the site</span></div>'
            '<div class="small">%s</div></div>' % (e(_span(report['period'])), len(names), e(', '.join(names[:60]) + (' and %d more' % (len(names) - 60) if len(names) > 60 else ''))))
    add('</section>')

    # ---- page 4: risk and data quality
    add('<section class="page">')
    head(4, 'Risk and data quality', 'what can break the data, and where to trust it less')
    fm = [(name, len({f['node_name'] for f in findings if f['kind'] in group}), eff) for name, eff, group in FAILURE_MODES]
    add('<div class="row"><div class="card c2"><div class="ct">Failure modes<span class="cts">nodes affected now</span></div>%s'
        '<table class="t sm">%s</table></div>' % (
            hbars([(n, v, FM_COLOR[i]) for i, (n, v, _) in enumerate(fm)], label_w=110),
            ''.join('<tr><td><b>%s</b>: <span class="muted">%s</span></td></tr>' % (e(n), e(eff)) for n, _, eff in fm)))
    rh = ov.get('risk_hours') or []
    add('<div class="card c2"><div class="ct">Hours of data to trust less<span class="cts">by node</span></div>%s'
        '<div class="note">Purple: power, values may be wrong. Amber: heat, values may be late. Each window is widened by 2 minutes.</div></div></div>'
        % hbars([(r['node'], r['hours'], C['purple'] if r['high_hours'] >= r['hours'] / 2 else C['amber']) for r in rh[:8]], unit=' h'))
    lc_rows, lc_more = cover(rank, by_node, [g for _, g in LIFECYCLE], 14)
    add('<div class="card"><div class="ct">Product life cycle<span class="cts">every node at risk, and every kind of problem '
        'found; worst first</span></div>')
    add('<table class="t lc"><thead><tr><th>Node</th>%s</tr></thead><tbody>' % ''.join('<th>%s</th>' % e(x) for x, _ in LIFECYCLE))
    for n in lc_rows:
        cells = []
        for _, group in LIFECYCLE:
            fs = [f for f in by_node[n] if f['kind'] in group]
            lv = max([LEVEL.get(f['severity'], 0) for f in fs], default=-1)
            col, word = (C['crit'], 'at risk') if lv == 2 else (C['amber'], 'watch') if lv >= 0 else ('#bbf7d0', 'ok')
            val = _value(fs) if fs else ''
            cells.append('<td><i class="dot" style="background:%s"></i>%s%s</td>'
                         % (col, word, ' <span class="muted">%s</span>' % e(val) if val else ''))
        add('<tr><td><b>%s</b></td>%s</tr>' % (e(n), ''.join(cells)))
    add('</tbody></table>')
    if lc_more:
        add('<div class="note">Also flagged: %s</div>' % e(', '.join(lc_more[:20]) + (' and %d more' % (len(lc_more) - 20)
                                                                           if len(lc_more) > 20 else '')))
    add('</div>')
    ml = report.get('ml') or {}
    cl = ml.get('clusters') or {}
    add('<div class="row"><div class="card c2"><div class="ct">What travels together</div>')
    cors = (ml.get('correlations') or [])[:4]
    for c in cors:
        add('<div class="cor"><b>%s</b> and <b>%s</b><span class="rho">%s</span>%s</div>'
            % (e(c['a']), e(c['b']), e(_num(c['rho'], 2)), '<div class="note">Expected: %s</div>' % e(c['expected']) if c.get('expected') else ''))
    if not cors:
        add('<div class="empty">No strong link this period.</div>')
    add('</div><div class="card c2"><div class="ct">Nodes that behave alike</div>')
    if cl.get('groups'):
        add('<div class="note">%s (silhouette %s)</div>' % (e(cl.get('quality', '')), e(_num(cl.get('silhouette'), 2))))
        for g in cl['groups'][:4]:
            add('<div class="cor"><b>%s node%s</b>: %s<div class="note">%s</div></div>'
                % (e(g['size']), '' if g['size'] == 1 else 's', e(g['profile']),
                   e(', '.join(g['nodes'][:4]) + (' ...' if g['size'] > 4 else ''))))
    else:
        add('<div class="empty">%s</div>' % e(cl.get('note') or 'Not enough nodes with data.'))
    fo = ml.get('forest') or {}
    add('<div class="note">Fault model: %s</div></div></div>' % e(
        'ROC AUC %s on %s recorded faults' % (_num(fo['roc_auc'], 2), fo.get('faults')) if fo.get('roc_auc') is not None
        else (fo.get('note') or 'trained with the daily report once faults are recorded on the Hardware page')))

    add('</section>')

    # ---- page 5: memory and security (0.4.2)
    add('<section class="page">')
    head(5, 'Memory and security', 'what happened before, and what the security loop did')
    mem = report.get('memory') or {}
    add('<div class="card"><div class="ct">Themes this period<span class="cts">the memory layer: %s case(s) from every '
        'source, grouped by meaning (%s)</span></div>' % (e(mem.get('cases') or 0), e(mem.get('model') or 'off')))
    if mem.get('themes'):
        add('<table class="t sm"><thead><tr><th>Theme</th><th>Cases</th><th>Nodes</th><th>From</th><th>How it ended before</th>'
            '</tr></thead><tbody>')
        for th in mem['themes'][:12]:
            past = '; '.join('%s (%dx)' % (o['outcome'], o['times']) for o in th['past_outcomes']) or 'no outcome recorded'
            add('<tr><td>%s<b>%s</b></td><td>%s</td><td>%s</td><td>%s</td><td class="muted">%s</td></tr>' % (
                '<span class="pill" style="background:#7c3aed">new</span> ' if th['new'] else '', e(th['label']), e(th['cases']), e(th['nodes']),
                e(', '.join(th['sources'])), e(past)))
        add('</tbody></table>')
    else:
        add('<div class="empty">%s</div>' % e(mem.get('problem') or 'No case in this period, or the memory layer is off.'))
    add('</div>')
    sec = report.get('security') or {}
    add('<div class="card"><div class="ct">Security this period<span class="cts">the security loop: the local model recommends, '
        'Kev checks, safe actions only run alone</span></div>')
    if sec.get('decisions'):
        add('<div class="small">%s decision(s): %s</div>' % (e(sec['decisions']), e(', '.join(
            '%s %s' % (k, v) for k, v in sorted(sec['verdicts'].items())))))
        add('<table class="t sm"><thead><tr><th>When</th><th>Finding</th><th>Action</th><th>Verdict</th><th>Like before</th>'
            '</tr></thead><tbody>')
        for d in sec['latest']:
            add('<tr><td>%s</td><td>%s</td><td><b>%s</b></td><td>%s</td><td class="muted">%s</td></tr>' % (
                e(d['at'][5:].replace('T', ' ')), e(d['title']), e(d['action'].replace('_', ' ')), e(d['verdict']),
                e(d['like'] or 'no past case')))
        add('</tbody></table>')
    else:
        add('<div class="empty">No security decision in this period, or the security loop is off.</div>')
    add('</div></section>')

    # ---- page 6: how it is made
    add('<section class="page">')
    head(6, 'How this report is made', 'from the node to this page, and who does what')
    add('<div class="card"><div class="ct">The pipeline<span class="cts">ELT: loaded as collected, transformed in the database, '
        'read only here</span></div>%s</div>' % pipeline())
    eco = ['<div class="eco-i" style="border-top-color:%s"><div class="eco-s" style="color:%s">%s</div><b>%s</b><span>%s</span></div>'
           % (col, col, e(stage), e(name), e(role)) for name, role, stage, col in ECOSYSTEM]
    add('<div class="card"><div class="ct">The Edge Fleet Ecosystem, end to end</div><table class="cards eco">%s</table></div>'
        % ''.join('<tr>%s</tr>' % ''.join('<td>%s</td>' % c for c in eco[i:i + 3]) for i in range(0, len(eco), 3)))
    add('<div class="row"><div class="card c2"><div class="ct">Method</div><div class="small">'
        'Each node is judged against its own past: counts with an exact Poisson test, trends with the Theil-Sen slope, uptime with '
        'the median and MAD. A detector with too little data stays silent. Throttling during under-voltage is counted as a power '
        'problem. Machine learning: Spearman correlations, k-means chosen by silhouette, a random forest on recorded faults. The '
        'language model writes the summary only; Kev gives an independent second opinion.</div>')
    rules = report.get('rules') or {}
    keep = ('volts_under', 'volts_weak', 'hot_minutes_warning', 'throttled_minutes_warning', 'reboots_warning',
            'disk_warning', 'disk_critical', 'p_alert')
    add('<table class="t sm">%s</table></div>' % ''.join('<tr><td>%s</td><td><b>%s</b></td></tr>' % (e(k.replace('_', ' ')), e(rules[k]))
                                                     for k in keep if k in rules))
    add('<div class="card c2"><div class="ct">Acronyms</div><table class="t sm">%s</table></div></div>'
        % ''.join('<tr><td><b>%s</b></td><td>%s</td></tr>' % (e(a), e(d)) for a, d in ACRONYMS))
    add('<div class="refs"><b>References</b> %s</div>' % ' '.join('<span>[%d] <a href="%s">%s</a></span>' % (i + 1, e(u), e(n))
                                                              for i, (n, u) in enumerate(REFERENCES)))
    add('<div class="foot">%s · source: %s · generated automatically, read only · part of the Edge Fleet Ecosystem</div>'
        % (e(report['engine'] + ', powered by EdgeShell'), e(report.get('source') or 'EdgeShell database')))
    add('</section></body></html>')
    return ''.join(h)


CSS = """
@page{size:A4;margin:10mm 10mm 12mm;@bottom-left{content:"edge-intelligence, powered by EdgeShell";font:7.5pt sans-serif;color:#94a3b8}
@bottom-right{content:counter(page) " / " counter(pages);font:7.5pt sans-serif;color:#94a3b8}}
*{box-sizing:border-box}html{-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{margin:0;font:9pt/1.38 Inter,"Segoe UI",Roboto,"DejaVu Sans",Helvetica,Arial,sans-serif;color:#0f172a;background:#eef0f5}
.page{background:#fff;width:210mm;margin:12px auto;padding:10mm;page-break-after:always;break-after:page}
.page:last-child{page-break-after:auto;break-after:auto}
@media print{body{background:#fff}.page{margin:0;width:auto;padding:0}}
.cover{background:linear-gradient(120deg,#0b1020,#312e81 60%,#0c4a6e);color:#fff;border-radius:12px;padding:14px 16px 12px;margin-bottom:8px}
.brand{display:flex;align-items:center;gap:10px}.bt{font-weight:800;font-size:12pt}.bs{font-size:8pt;color:#c7d2fe}
.mark{display:inline-block;vertical-align:middle;text-align:center;line-height:22px;width:22px;height:22px;border-radius:6px;background:#4f46e5;color:#fff;font-weight:800;font-size:9pt}
.mark.big{width:34px;height:34px;line-height:34px;font-size:12pt;border-radius:9px;background:linear-gradient(135deg,#4f46e5,#0ea5e9)}
h1{font-size:20pt;margin:8px 0 2px;letter-spacing:-.3px}.meta{font-size:8pt;color:#cbd5e1}
.ph{width:100%;border-collapse:collapse;border-bottom:2px solid #4f46e5;margin-bottom:7px;font-size:8pt}
.ph td{padding:0 0 4px}.ph-l{white-space:nowrap}.pw{color:#64748b}.ph-r{text-align:right;color:#64748b;white-space:nowrap}.pg{font-weight:700;color:#4f46e5}
h2{font-size:14pt;margin:0 0 7px}.h2s{font-size:8.5pt;color:#64748b;font-weight:500;margin-left:8px}
.kpis{display:flex;gap:5px;margin-bottom:7px}.kpi{flex:1;border:1px solid #e5e7eb;border-radius:9px;padding:6px 7px}
.kv{font-size:15pt;font-weight:800;line-height:1.1}.kl{font-size:7.5pt;font-weight:700}.kn{font-size:7pt;color:#64748b}
.row{display:flex;gap:7px}.c1{flex:0 0 35%;text-align:center}.c2{flex:1;min-width:0}
.card{border:1px solid #e5e7eb;border-radius:11px;padding:8px 10px;margin-bottom:7px;break-inside:avoid;page-break-inside:avoid}
.ct{font-weight:800;font-size:9.5pt;margin-bottom:4px}.cts{font-weight:500;color:#64748b;font-size:7.5pt;margin-left:6px}
.legend{display:flex;flex-wrap:wrap;gap:3px 9px;justify-content:center;font-size:8pt}
.legend i,.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px;vertical-align:middle}
.meter{margin:2px 0 5px}.meter-h{display:flex;justify-content:space-between;font-size:8pt}
.meter-t{height:7px;background:#f1f5f9;border-radius:4px;overflow:hidden;margin:2px 0}.meter-t div{height:100%;border-radius:4px}
.meter-n{font-size:7pt;color:#64748b}
.lead{font-size:10.5pt;font-weight:700;margin:0 0 7px;padding:7px 10px;background:#eef2ff;border-left:4px solid #4f46e5;border-radius:6px}
.narr{font-size:8.5pt;padding:6px 10px;background:#f8fafc;border:1px solid #e5e7eb;border-radius:8px;margin-bottom:7px}
.narr span{display:block;font-size:7pt;color:#4f46e5;font-weight:700}
.t{width:100%;border-collapse:collapse;font-size:8pt}
.t th{text-align:left;color:#64748b;font-size:7pt;text-transform:uppercase;letter-spacing:.03em;padding:3px 5px;border-bottom:1px solid #e5e7eb}
.t td{padding:3px 5px;border-bottom:1px solid #f1f5f9;vertical-align:top}.t.sm td{padding:2px 4px;font-size:7.5pt}
.pill{display:inline-block;color:#fff;border-radius:999px;padding:0 7px;font-size:7pt;font-weight:700;white-space:nowrap}
.pill.sm{font-size:6.5pt;margin-left:4px}
.cards{width:100%;border-collapse:separate;border-spacing:0 5px;table-layout:fixed;margin:-5px 0 2px}
.cards td{vertical-align:top;padding:0 3px}
.ncard{border:1px solid #e5e7eb;border-left:4px solid;border-radius:9px;padding:5px 8px;break-inside:avoid;page-break-inside:avoid}
.nh{font-size:9pt}.nk{font-size:8pt;margin:1px 0}.ns{display:flex;align-items:center;gap:6px;font-size:7pt;color:#64748b}
.na{font-size:7.5pt;color:#4f46e5;font-weight:600}
.nl{font-size:7pt;color:#6b7280;margin-top:2px}
.cor{font-size:8pt;margin:3px 0}.rho{float:right;font-weight:800;color:#4f46e5}
.note,.muted{color:#64748b;font-size:7pt}.small{font-size:8pt}.empty{color:#16a34a;font-size:8.5pt}
.eco-i{border:1px solid #e5e7eb;border-top:3px solid;border-radius:8px;padding:4px 7px;font-size:7.5pt}
.eco-i b{display:block;font-size:8.5pt}.eco-s{font-size:6.5pt;font-weight:800;text-transform:uppercase;letter-spacing:.06em}
.refs{font-size:7pt;color:#64748b;line-height:1.4}.refs span{margin-right:6px}.refs a{color:#4f46e5;text-decoration:none}
.foot{margin-top:5px;text-align:center;color:#94a3b8;font-size:7pt}
.lc td{white-space:nowrap;padding:2px 5px;font-size:7.5pt}
"""
