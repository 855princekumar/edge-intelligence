"""Does it work on YOUR fleet? A backtest against what really failed.

EdgeShell's Hardware page records faults (power supply, storage, board,
network, peripheral, enclosure). For every fault, the engine is run as it
would have run just before the fault began, and we look whether it had
flagged that node, for a matching reason, beforehand:

  hit      flagged for a matching reason before the fault
  missed   not flagged
  early    the lead time: how long before the fault the flag was there (as of that run)

And on nodes with no fault at all in the period: how many flags they got (a
false-alarm rate to keep low). A detector change, or Kev, is worth keeping
only if it improves this table on your own history.
"""
from datetime import timedelta

from edge_intelligence import detectors, engine

MATCH = {'power': {'power', 'power-trend'}, 'storage': {'storage'}, 'board': {'thermal', 'throttling', 'reboots', 'availability'},
         'network': {'availability', 'silent'}, 'peripheral': {'peripheral', 'power', 'power-trend', 'reboots'},
         'enclosure': {'thermal', 'throttling'}}


def backtest(cfg, eng=None, days=180, lead_days=7):
    probe = engine.load(cfg, eng)
    horizon = probe.now - timedelta(days=days)
    faults = [f for f in probe.faults if (f['started_at'] or f['created_at']) and (f['started_at'] or f['created_at']) >= horizon
              and f['component'] in MATCH]
    rows, by_comp = [], {}
    for f in faults:
        t = f['started_at'] or f['created_at']
        fleet = engine.load(cfg, eng, now=t, recent_days=lead_days)
        if f['node_id'] not in fleet.nodes:
            continue
        found = [x for x in detectors.detect(fleet, lead_days, cfg.baseline_days, rules=cfg.rules, enabled=cfg.detectors)
                 if x.node_id == f['node_id']]
        kinds = {x.kind for x in found}
        hit = bool(kinds & MATCH[f['component']])
        rows.append({'node': fleet.nodes[f['node_id']]['name'], 'component': f['component'], 'fault_at': t.isoformat() + 'Z',
                     'hit': hit, 'flags_before': sorted(kinds), 'source': 'detected' if f.get('detected') else 'recorded'})
        c = by_comp.setdefault(f['component'], {'faults': 0, 'hits': 0})
        c['faults'] += 1
        c['hits'] += hit
    fleet = engine.load(cfg, eng)
    faulty = {f['node_id'] for f in probe.faults}
    healthy = [nid for nid in fleet.nodes if nid not in faulty]
    flags = [x for x in detectors.detect(fleet, cfg.recent_days, cfg.baseline_days, rules=cfg.rules, enabled=cfg.detectors)
             if x.node_id in healthy]
    total = sum(c['faults'] for c in by_comp.values())
    by_source = {}
    for r in rows:
        s = by_source.setdefault(r['source'], {'faults': 0, 'hits': 0})
        s['faults'] += 1
        s['hits'] += r['hit']
    for s in by_source.values():
        s['hit_rate'] = round(s['hits'] / s['faults'], 3) if s['faults'] else None
    note = None if total else ('No faults on record yet: record them on the Hardware page, or let EdgeShell 1.25.0 '
                               'record board and SD card swaps and read-only roots; a score needs a few weeks of history.')
    return {'faults_checked': total, 'hits': sum(c['hits'] for c in by_comp.values()), 'by_source': by_source, 'note': note,
            'hit_rate': round(sum(c['hits'] for c in by_comp.values()) / total, 3) if total else None,
            'by_component': {k: dict(v, hit_rate=round(v['hits'] / v['faults'], 3)) for k, v in by_comp.items()},
            'healthy_nodes': len(healthy), 'flags_on_healthy_nodes': len(flags),
            'warnings_or_worse_on_healthy_nodes': sum(1 for x in flags if x.severity != detectors.INFO),
            'faults': rows}
