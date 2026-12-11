"""One run: read, detect (layer 1), second opinion (Kev, layer 3), narrative
(local model, layer 2), write the report. Each later layer is optional and
never blocks the run: the statistics alone always make a complete report."""
import json
import os
from datetime import datetime, timedelta

from edge_intelligence import __version__, detectors, kev, narrator, source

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


def run(cfg, eng=None, now=None, narrate=True, second_opinion=None):
    """second_opinion: ask Kev (default: with the narrative, so once a day; about 6 s a node on 2 CPU cores)."""
    second_opinion = narrate if second_opinion is None else second_opinion
    eng = eng or source.engine(cfg.database_url)
    fleet = source.load(eng, now=now, recent_days=cfg.recent_days, baseline_days=cfg.baseline_days)
    findings = detectors.detect(fleet, cfg.recent_days, cfg.baseline_days)
    feats = {nid: features(fleet, nid, cfg.recent_days, cfg.baseline_days) for nid in fleet.nodes}
    candidates = {nid: f for nid, f in feats.items() if active(f)}
    if second_opinion:
        opinions, kev_note = kev.second_opinion(cfg, candidates)
    else:
        opinions, kev_note = {}, 'Kev is asked with the daily report' if cfg.kev_url else 'Kev is not set up (EI_KEV_URL)'
    checks = kev.reconcile(findings, opinions)
    names = {nid: n['name'] for nid, n in fleet.nodes.items()}
    report = {
        'engine': 'edge-intelligence %s' % __version__,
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
        'findings': [f.as_dict() for f in findings],
        'second_opinion': {'model': 'kev' if opinions else None, 'note': kev_note,
                           'nodes': {names[nid]: {'answers': opinions[nid], 'checks': checks.get(nid, [])}
                                     for nid in sorted(opinions, key=lambda x: names[x])}},
        'data_risk_windows': risk_windows(fleet),
        'narrative': None, 'narrative_note': None,
    }
    if narrate:
        facts = {k: report[k] for k in ('period', 'totals', 'findings', 'second_opinion', 'data_risk_windows')}
        report['narrative'], report['narrative_note'] = narrator.write(cfg, facts)
    return report


def markdown(report):
    """The report as Markdown: the narrative when there is a grounded one, then the facts, always."""
    p, t = report['period'], report['totals']
    lines = ['# Fleet intelligence report', '',
             '%s. Last %d days (from %s) compared with the %d days before. Generated %s.' % (
                 report['engine'], p['recent_days'], p['recent_from'][:10], p['baseline_days'], report['generated_at']), '',
             '**%d node(s)**, **%d flagged**: %d critical, %d warning, %d info. Second opinions: %d, disputed: %d.' % (
                 t['nodes'], t['nodes_flagged'], t['critical'], t['warning'], t['info'], t['second_opinions'], t['disputed']), '']
    if report['narrative']:
        lines += [report['narrative'], '', '---', '']
    elif report.get('narrative_note'):
        lines += ['_Narrative: %s. The facts below are complete without it._' % report['narrative_note'], '']
    lines += ['## Findings', '']
    if not report['findings']:
        lines.append('Nothing to report: every node behaved like its own normal.')
    for f in report['findings']:
        ev = ', '.join('%s %s' % (k.replace('_', ' '), v) for k, v in f['evidence'].items() if v is not None)
        lines.append('- **%s** `%s` %s: %s. _%s_ (score %.2f)' % (f['node_name'], f['severity'], f['kind'], f['title'], ev, f['score']))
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


def save(report, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    stamp = report['generated_at'].replace(':', '').replace('-', '')[:15]
    paths = []
    for name, text in (('report-%s.json' % stamp, json.dumps(report, indent=1, default=str)),
                       ('report-%s.md' % stamp, markdown(report)),
                       ('latest.json', json.dumps(report, indent=1, default=str)), ('latest.md', markdown(report))):
        path = os.path.join(out_dir, name)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(text)
        os.replace(tmp, path)
        paths.append(path)
    return paths
