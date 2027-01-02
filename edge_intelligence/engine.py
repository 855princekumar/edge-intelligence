"""One run: read, detect (layer 1), second opinion (Kev, layer 3), narrative
(local model, layer 2), write the report. Each later layer is optional and
never blocks the run: the statistics alone always make a complete report."""
import copy
import json
import os
from datetime import datetime, timedelta

from edge_intelligence import __version__, detectors, files, kev, memory, ml, narrator, overview, source

GUARD = timedelta(minutes=2)          # as EdgeShell's data integrity windows


def features(fleet, nid, recent_days, baseline_days):
    """The facts about one node that Kev and the narrator see: numbers only."""
    rows = fleet.hourly.get(nid, [])
    rec = detectors._present(detectors.daily(rows, fleet.split, recent_days))
    base = detectors._present(detectors.daily(rows, fleet.start, baseline_days))

    def up(days):
        s = sum(d['samples'] for d in days)
        return round(sum(d['up'] for d in days) / s * 100, 2) if s else None
    pe = fleet.power.get(nid, [])
    temps = [d['temp_max'] for d in rec if d['temp_max'] is not None]
    volts = [d['input_volts_min'] for d in rec if d['input_volts_min'] is not None]
    return {'recent_days': recent_days, 'baseline_days': baseline_days,
            'uptime_percent_recent': up(rec), 'uptime_percent_baseline': up(base),
            'reboots_recent': sum(d['reboots'] for d in rec), 'reboots_baseline': sum(d['reboots'] for d in base),
            'under_voltage_events_recent': sum(1 for e in pe if e['started_at'] >= fleet.split),
            'under_voltage_events_baseline': sum(1 for e in pe if e['started_at'] < fleet.split),
            'lowest_input_volts_recent': min(volts) if volts else None,
            'hot_minutes_recent': sum(d['hot'] for d in rec), 'hot_minutes_baseline': sum(d['hot'] for d in base),
            'throttled_minutes_recent': sum(d['throttled'] for d in rec),
            'peak_temperature_c_recent': max(temps) if temps else None,
            'disk_percent_now': next((d['disk_max'] for d in reversed(rec) if d['disk_max'] is not None), None)}


def active(feats):
    """Worth a second opinion: anything happened at all."""
    return bool(feats['under_voltage_events_recent'] or feats['hot_minutes_recent'] or feats['throttled_minutes_recent']
                or feats['reboots_recent'] or (feats['uptime_percent_recent'] is not None and feats['uptime_percent_recent'] < 99)
                or (feats['disk_percent_now'] or 0) >= 85)


def risk_windows(fleet):
    """Recent spans in which a node's readings may be wrong (power) or late (heat, throttling)."""
    out = []
    for nid, evs in fleet.power.items():
        for e in evs:
            if e['started_at'] >= fleet.split:
                end = e['ended_at'] or e['last_at'] or fleet.now
                out.append({'node': fleet.nodes[nid]['name'], 'severity': 'high', 'cause': e['kind'] or 'under-voltage',
                            'start': (e['started_at'] - GUARD).isoformat() + 'Z', 'end': (end + GUARD).isoformat() + 'Z'})
    for nid, cyc in fleet.thermal.items():
        for c in cyc:
            if c['started_at'] >= fleet.split and (c['hot_at'] or c['throttled']):
                end = c['ended_at'] or fleet.now
                out.append({'node': fleet.nodes[nid]['name'], 'severity': 'medium',
                            'cause': 'throttled' if c['throttled'] else 'hot',
                            'start': ((c['hot_at'] or c['started_at']) - GUARD).isoformat() + 'Z',
                            'end': (end + GUARD).isoformat() + 'Z'})
    return sorted(out, key=lambda w: (w['node'], w['start']))


def load(cfg, eng=None, now=None, recent_days=None):
    """The fleet from EdgeShell's database, or (standalone) from a folder of CSV files."""
    rd = recent_days or cfg.recent_days
    if cfg.data_dir and not eng:
        return files.load(cfg.data_dir, now=now, recent_days=rd, baseline_days=cfg.baseline_days)
    return source.load(eng or source.engine(cfg.database_url), now=now, recent_days=rd, baseline_days=cfg.baseline_days)


def series(fleet, findings, days, limit=22):
    """Daily values for the flagged nodes (worst first), for the report's charts."""
    out, seen = {}, []
    for f in findings:
        if f.node_id not in seen:
            seen.append(f.node_id)
    for nid in seen[:limit]:
        rows = detectors.daily(fleet.hourly.get(nid, []), fleet.start, days)
        out[fleet.nodes[nid]['name']] = {
            'start': fleet.start.isoformat() + 'Z', 'recent_from_day': days - (fleet.now - fleet.split).days,
            'temp_max': [d['temp_max'] if d else None for d in rows],
            'under_voltage': [d['under_voltage'] if d else None for d in rows],
            'input_volts_min': [d['input_volts_min'] if d else None for d in rows],
            'throttled': [d['throttled'] if d else None for d in rows],
            'uptime': [round(d['up'] / d['samples'] * 100, 1) if d and d['samples'] else None for d in rows],
            'disk': [d['disk_max'] if d else None for d in rows]}
    return out


def run(cfg, eng=None, now=None, narrate=True, second_opinion=None, recent_days=None, progress=None):
    """second_opinion: ask Kev (default: with the narrative, so once a day; about 6 s a node on 2 CPU cores).
    now and recent_days (0.2.0): a report for any period, [now - recent_days, now), compared with the
    baseline_days before it. progress(step, total, message) is called at each stage."""
    second_opinion = narrate if second_opinion is None else second_opinion
    if recent_days and recent_days != cfg.recent_days:
        cfg = copy.copy(cfg)
        cfg.recent_days = int(recent_days)
    step = progress or (lambda *a: None)
    step(1, 6, 'Reading the fleet')
    fleet = load(cfg, eng, now)
    step(2, 6, 'Detecting')
    findings = detectors.detect(fleet, cfg.recent_days, cfg.baseline_days, rules=cfg.rules, enabled=cfg.detectors,
                                plugins=cfg.plugin_detectors())
    feats = {nid: features(fleet, nid, cfg.recent_days, cfg.baseline_days) for nid in fleet.nodes}
    step(3, 6, 'Machine learning')
    analysis = ml.analyse(cfg, lambda t, rd: load(cfg, eng, now=t, recent_days=rd), fleet, heavy=narrate or bool(second_opinion))
    candidates = {nid: f for nid, f in feats.items() if active(f)}
    if second_opinion:
        step(4, 6, 'Second opinion (Kev)')
        opinions, kev_note = kev.second_opinion(cfg, candidates)
    else:
        opinions, kev_note = {}, 'Kev is asked with the daily report' if cfg.kev_url else 'Kev is not set up (EI_KEV_URL)'
    checks = kev.reconcile(findings, opinions)
    names = {nid: n['name'] for nid, n in fleet.nodes.items()}
    windows = risk_windows(fleet)
    report = {
        'engine': 'edge-intelligence %s' % __version__,
        'source': 'csv files' if cfg.data_dir else 'EdgeShell database',
        'generated_at': datetime.utcnow().replace(microsecond=0).isoformat() + 'Z',
        'period': {'recent_from': fleet.split.isoformat() + 'Z', 'to': fleet.now.isoformat() + 'Z',
                   'baseline_from': fleet.start.isoformat() + 'Z', 'recent_days': cfg.recent_days,
                   'baseline_days': cfg.baseline_days},
        'totals': {'nodes': len(fleet.nodes), 'nodes_flagged': len({f.node_id for f in findings}),
                   'critical': sum(1 for f in findings if f.severity == detectors.CRITICAL),
                   'warning': sum(1 for f in findings if f.severity == detectors.WARNING),
                   'info': sum(1 for f in findings if f.severity == detectors.INFO),
                   'second_opinions': len(opinions),
                   'disputed': sum(1 for v in checks.values() for c in v if c['verdict'] == 'disputed')},
        'findings': [dict(f.as_dict(), action=overview.ACTIONS.get(f.kind, '')) for f in findings],
        'second_opinion': {'model': 'kev' if opinions else None, 'note': kev_note,
                           'nodes': {names[nid]: {'answers': opinions[nid], 'checks': checks.get(nid, [])}
                                     for nid in sorted(opinions, key=lambda x: names[x])}},
        'data_risk_windows': windows,
        'overview': overview.summary(fleet, findings, windows),
        'fleet_daily': overview.fleet_daily(fleet, cfg.baseline_days + cfg.recent_days),
        'ml': analysis,
        'series': series(fleet, findings, cfg.baseline_days + cfg.recent_days),
        'rules': dict(detectors.R),
        'branding': dict(cfg.report),
        'narrative': None, 'narrative_note': None,
        'memory': None,
        'security': None,
    }
    report['memory'] = remember(cfg, eng, fleet, report['findings'])
    report['security'] = security_digest(cfg.out_dir, fleet.split.isoformat() + 'Z')
    if narrate:
        step(5, 6, 'Writing the summary')
        facts = {'period': report['period'], 'totals': report['totals'],
                 'nodes_to_act_on': [{'node': f.node_name, 'severity': f.severity, 'what': f.title} for f in findings
                                     if f.severity != detectors.INFO],
                 'evidence': [f.as_dict() for f in findings]}
        if report['second_opinion']['nodes']:
            facts['second_opinion'] = report['second_opinion']['nodes']
        if report['memory'] and report['memory'].get('themes'):
            from edge_intelligence import memory as _m        # outside text never reaches the narrator
            facts['themes'] = [{'theme': th['label'] if set(th['sources']) <= set(_m.RESERVED) else 'from ' + ', '.join(th['sources']),
                                'cases': th['cases'], 'nodes': th['nodes'], 'new': th['new']}
                               for th in report['memory']['themes'][:5]]
        report['narrative'], report['narrative_note'] = narrator.write(cfg, facts)
    return report


def remember(cfg, eng, fleet, findings, similar_for=30):
    """The memory layer (0.4.0): sync the adapters, then the period's themes and, for the first
    findings, the closest past cases. None when the memory is off; never raises."""
    from edge_intelligence import adapters, memory
    if not memory.enabled():
        return None
    try:
        mem = memory.get(cfg.out_dir)
        synced = adapters.sync(cfg, mem, eng)
        since, until = fleet.split.isoformat() + 'Z', fleet.now.isoformat() + 'Z'
        out = {'status': mem.status(), 'synced': synced, 'themes': [], 'cases': 0}
        th = mem.themes(since, until)
        out.update({k: th.get(k) for k in ('themes', 'cases', 'wordings', 'theme_count', 'model')})
        for f in findings[:similar_for]:
            res = mem.similar('%s %s' % (f.get('title', ''), f.get('kind', '').replace('_', ' ')),
                              subject=f.get('node_name', ''), k=2, before=since)
            f['similar'] = [{k: r[k] for k in ('score', 'template', 'source', 'subject', 'outcome', 'at',
                                                'cases_like_this')} for r in res['results']]
        return out
    except Exception as e:                              # noqa: BLE001 - the report never waits on the memory
        return {'problem': '%s: %s' % (type(e).__name__, str(e)[:200]), 'themes': []}


def security_digest(out_dir, since, limit=6):
    """The security loop's decisions in the judged period, for the report (0.4.2): counts by verdict
    and action, and the latest few with the past case each one cited (0.4.3: only one at memory.CITE_SCORE or
    closer). None when the loop has not run."""
    path = os.path.join(out_dir or '', 'security-audit.jsonl')
    if not out_dir or not os.path.exists(path):
        return None
    rows = []
    try:
        with open(path, encoding='utf-8') as fh:
            for ln in fh.readlines()[-5000:]:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict) and str(r.get('at', '')) >= since:
                    rows.append(r)
    except OSError:
        return None
    verdicts, actions = {}, {}
    for r in rows:
        verdicts[r.get('verdict') or '?'] = verdicts.get(r.get('verdict') or '?', 0) + 1
        a = (r.get('recommendation') or {}).get('action') or '?'
        actions[a] = actions.get(a, 0) + 1
    latest = []
    for r in rows[::-1][:limit]:
        f, rec = r.get('finding') or {}, r.get('recommendation') or {}
        sim = next((s for s in r.get('similar') or [] if isinstance(s, dict) and isinstance(s.get('score'), (int, float))
                    and s['score'] >= memory.CITE_SCORE), None)   # older log lines hold weaker matches: not shown
        latest.append({'at': str(r.get('at', ''))[:16], 'title': str(f.get('title', ''))[:140],
                       'severity': f.get('severity') or '', 'action': rec.get('action') or '',
                       'verdict': r.get('verdict') or '', 'result': str(r.get('result') or '')[:100],
                       'like': (str(sim.get('like', ''))[:120] + (': ' + str(sim.get('outcome'))[:60] if sim.get('outcome') else ''))
                       if isinstance(sim, dict) else ''})
    return {'decisions': len(rows), 'verdicts': verdicts, 'actions': actions, 'latest': latest}


def markdown(report):
    """The report as Markdown: the narrative when there is a grounded one, then the facts, always."""
    p, t = report['period'], report['totals']
    lines = ['# Fleet intelligence report', '',
             '%s. Last %d days (from %s) compared with the %d days before. Generated %s.' % (
                 report['engine'], p['recent_days'], p['recent_from'][:10], p['baseline_days'], report['generated_at']), '',
             '**%d node(s)**, **%d flagged**: %d critical, %d warning, %d info. Second opinions: %d, disputed: %d.' % (
                 t['nodes'], t['nodes_flagged'], t['critical'], t['warning'], t['info'], t['second_opinions'], t['disputed']), '']
    if report['narrative']:
        lines += ['## Summary', '', report['narrative'], '']
    elif report.get('narrative_note'):
        lines += ['_Summary: %s. The facts below are complete without it._' % report['narrative_note'], '']
    act = [f for f in report['findings'] if f['severity'] == 'critical']
    watch = [f for f in report['findings'] if f['severity'] == 'warning']
    lines += ['## Act now', ''] + (['- **%s**: %s' % (f['node_name'], f['title']) for f in act] or ['Nothing critical.']) + ['']
    lines += ['## Watch', ''] + (['- **%s**: %s' % (f['node_name'], f['title']) for f in watch] or ['Nothing to watch.']) + ['']
    lines += ['## Findings, with the numbers', '']
    if not report['findings']:
        lines.append('Nothing to report: every node behaved like its own normal.')
    for f in report['findings']:
        ev = ', '.join('%s %s' % (k.replace('_', ' '), v) for k, v in f['evidence'].items() if v is not None)
        lines.append('- **%s** `%s` %s: %s. _%s_ (score %.2f)' % (f['node_name'], f['severity'], f['kind'], f['title'], ev, f['score']))
        for r in f.get('similar') or []:
            lines.append('  - like before: %s (%s, %s): %s' % (r['template'], r['source'], (r['at'] or '')[:10],
                                                           r['outcome'] or 'no outcome recorded'))
    mem = report.get('memory') or {}
    if mem.get('themes'):
        lines += ['', '## Themes this period (memory)', '',
                  '%d case(s) from every source, %d theme(s) by meaning (%s).' % (
                      mem.get('cases') or 0, mem.get('theme_count') or 0, mem.get('model') or ''), '']
        for th in mem['themes']:
            past = '; '.join('%s (%dx)' % (o['outcome'], o['times']) for o in th['past_outcomes']) or 'no outcome recorded'
            lines.append('- %s**%s**: %d case(s), %d node(s), %s. Before: %s' % (
                '**NEW** ' if th['new'] else '', th['label'], th['cases'], th['nodes'], ', '.join(th['sources']), past))
    sec = report.get('security')
    if sec and sec.get('decisions'):
        lines += ['', '## Security this period', '',
                  '%d decision(s): %s.' % (sec['decisions'], ', '.join('%s %d' % (k, v) for k, v in sorted(sec['verdicts'].items()))), '']
        for d in sec['latest']:
            lines.append('- %s **%s**: %s, %s (%s)%s' % (d['at'], d['action'], d['title'], d['verdict'], d['result'],
                                                       '. Like before: ' + d['like'] if d['like'] else ''))
    so = report['second_opinion']
    lines += ['', '## Second opinion (Kev)', '']
    if not so['nodes']:
        lines.append(so['note'] or 'No node needed one.')
    for name, v in so['nodes'].items():
        a = v['answers']
        parts = ['%s %s' % (k.replace('_', ' '), a[k]) for k in ('supply_failing', 'needs_visit', 'overheating') if k in a]
        parts += ['%s: %s' % (k.replace('_', ' '), a[k]['label']) for k in ('health', 'data_trust') if k in a]
        disputed = [c for c in v['checks'] if c['verdict'] == 'disputed']
        lines.append('- **%s**: %s%s' % (name, '; '.join(parts),
                                         ''.join(' **DISPUTED** (%s, %s)' % (c['question'].replace('_', ' '), c['by']) for c in disputed)))
    if so.get('note') and so['nodes']:
        lines.append('_%s_' % so['note'])
    lines += ['', '## Data you can trust less', '']
    if not report['data_risk_windows']:
        lines.append('No window in this period.')
    for w in report['data_risk_windows']:
        lines.append('- **%s** %s (%s): %s to %s' % (w['node'], w['severity'], w['cause'], w['start'], w['end']))
    return '\n'.join(lines) + '\n'


def save_run(report, run_dir):
    """One report for a chosen period (0.2.0): report.json, .md, .html and .pdf in its own folder;
    the scheduled latest.* stay as they are."""
    os.makedirs(run_dir, exist_ok=True)
    from edge_intelligence import report_html, report_pdf
    html = report_html.render(report)
    files_ = [('report.json', json.dumps(report, indent=1, default=str).encode('utf-8')),
              ('report.md', markdown(report).encode('utf-8')), ('report.html', html.encode('utf-8'))]
    if report_pdf.available():
        files_.append(('report.pdf', report_pdf.render(html)))
    for name, data in files_:
        path = os.path.join(run_dir, name)
        with open(path + '.tmp', 'wb') as fh:
            fh.write(data)
        os.replace(path + '.tmp', path)
    return [os.path.join(run_dir, n) for n, _ in files_]


def save(report, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = report['generated_at'].replace(':', '').replace('-', '')[:15]
    paths = []
    from edge_intelligence import report_html
    html = report_html.render(report)
    for name, text in (('report-%s.json' % stamp, json.dumps(report, indent=1, default=str)),
                       ('report-%s.md' % stamp, markdown(report)), ('report-%s.html' % stamp, html),
                       ('latest.json', json.dumps(report, indent=1, default=str)), ('latest.md', markdown(report)),
                       ('latest.html', html)):
        path = os.path.join(out_dir, name)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(text)
        os.replace(tmp, path)
        paths.append(path)
    from edge_intelligence import report_pdf
    if report_pdf.available():                # the [pdf] extra: the same pages as a PDF
        pdf = report_pdf.render(html)
        for name in ('report-%s.pdf' % stamp, 'latest.pdf'):
            path = os.path.join(out_dir, name)
            with open(path + '.tmp', 'wb') as fh:
                fh.write(pdf)
            os.replace(path + '.tmp', path)
            paths.append(path)
    return paths
