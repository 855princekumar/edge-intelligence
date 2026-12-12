"""The one-glance numbers of the report: fleet trends day by day, response rate by signal, data
completeness, ratios, hours of data at risk per node, and a plain action for every finding.

All of it is arithmetic on the rows the engine already loaded; nothing here is a model.
"""
from datetime import datetime, timedelta

from edge_intelligence import detectors

# What to do about a finding, by kind (rule-based, for the "Act now" table).
ACTIONS = {
    'power': 'Replace or upgrade the 5 V supply and cable',
    'power-trend': 'Check the supply before it reaches under-voltage',
    'availability': 'Check power and network at the site',
    'silent': 'Check the node is powered and connected',
    'reboots': 'Check the supply and the watchdog; read the boot log',
    'thermal': 'Improve ventilation or shade the enclosure',
    'throttling': 'Check cooling and the CPU load',
    'storage': 'Free space or replace the SD card',
    'peripheral': 'Check the cable and the device on that port',
}


def _dt(v):
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v).rstrip('Z'))


def fleet_daily(fleet, days):
    """One entry per day over the whole loaded window: nodes reporting, fleet response rate, and how
    many nodes had under-voltage, were hot, rebooted or were mostly down that day."""
    per_node = {nid: detectors.daily(fleet.hourly.get(nid, []), fleet.start, days) for nid in fleet.nodes}
    out = []
    for d in range(days):
        rows = [per_node[nid][d] for nid in fleet.nodes if per_node[nid][d] and per_node[nid][d]['samples']]
        samples = sum(r['samples'] for r in rows)
        up = sum(r['up'] for r in rows)
        out.append({'day': (fleet.start + timedelta(days=d)).date().isoformat(), 'reporting': len(rows),
                    'response_pct': round(100 * up / samples, 1) if samples else None,
                    'under_voltage': sum(1 for r in rows if r['under_voltage']),
                    'hot': sum(1 for r in rows if r['hot']),
                    'rebooted': sum(1 for r in rows if r['reboots']),
                    'mostly_down': sum(1 for r in rows if r['up'] < 0.5 * r['samples'])})
    return out


def coverage(fleet):
    """The recent window: response rate and which signal carried it, data completeness, reporting nodes."""
    rec = [r for nid in fleet.nodes for r in fleet.hourly.get(nid, []) if r['hour'] >= fleet.split]
    samples = sum(r.get('samples') or 0 for r in rec)
    online = sum(r.get('online') or 0 for r in rec)
    hb = sum(r.get('heartbeat_only') or 0 for r in rec)
    vpn = sum(r.get('vpn_only') or 0 for r in rec)
    hours = max(1, int((fleet.now - fleet.split).total_seconds() // 3600))
    node_hours = len(fleet.nodes) * hours
    with_data = len({(r['node_id'], r['hour']) for r in rec if r.get('samples')})
    last_day = fleet.now - timedelta(hours=24)
    reporting = len({r['node_id'] for r in rec if r['hour'] >= last_day and r.get('samples')})

    def pct(a, b):
        return round(100 * a / b, 1) if b else None
    return {'response_pct': pct(online, samples),
            'by_signal_pct': {'ssh': pct(max(0, online - hb - vpn), samples), 'heartbeat_only': pct(hb, samples),
                              'vpn_only': pct(vpn, samples)},
            'completeness_pct': pct(with_data, node_hours), 'reporting_24h': reporting,
            'reporting_24h_pct': pct(reporting, len(fleet.nodes))}


def risk_hours(windows):
    """Hours of data at risk per node (overlapping windows merged), worst first."""
    by = {}
    for w in windows:
        by.setdefault(w['node'], []).append((_dt(w['start']), _dt(w['end']), w['severity']))
    out = []
    for node, spans in by.items():
        spans.sort()
        total, high, cur = 0.0, 0.0, None
        for a, b, sev in spans:
            if cur and a <= cur[1]:
                cur = (cur[0], max(cur[1], b), cur[2] or sev == 'high')
            else:
                if cur:
                    total += (cur[1] - cur[0]).total_seconds()
                    high += (cur[1] - cur[0]).total_seconds() if cur[2] else 0
                cur = (a, b, sev == 'high')
        if cur:
            total += (cur[1] - cur[0]).total_seconds()
            high += (cur[1] - cur[0]).total_seconds() if cur[2] else 0
        out.append({'node': node, 'hours': round(total / 3600, 1), 'high_hours': round(high / 3600, 1),
                    'windows': len(spans)})
    return sorted(out, key=lambda x: -x['hours'])


def summary(fleet, findings, windows):
    """Everything the first page shows, in one place."""
    worst = {}
    for f in findings:
        rank = {detectors.CRITICAL: 2, detectors.WARNING: 1}.get(f.severity, 0)
        worst[f.node_id] = max(worst.get(f.node_id, 0), rank)
    act = sum(1 for v in worst.values() if v == 2)
    watch = sum(1 for v in worst.values() if v == 1)
    n = len(fleet.nodes)
    hours = risk_hours(windows)
    # Never answered in the whole recent window (polled, but no signal at all): a node that has been
    # down for weeks looks "normal" to detectors that compare a node with its own past, so it is
    # counted here on its own, never as healthy.
    off = sorted(fleet.nodes[nid]['name'] for nid in fleet.nodes if worst.get(nid, 0) < 1
                 and not any(r.get('online') for r in fleet.hourly.get(nid, []) if r['hour'] >= fleet.split))
    healthy = n - act - watch - len(off)
    return {'healthy': healthy, 'watch': watch, 'act_now': act, 'offline': len(off), 'offline_nodes': off,
            'healthy_pct': round(100 * healthy / n, 1) if n else None,
            'flag_ratio_pct': round(100 * (act + watch) / n, 1) if n else None,
            'critical_ratio_pct': round(100 * act / n, 1) if n else None,
            'risk_hours_total': round(sum(h['hours'] for h in hours), 1), 'risk_hours': hours[:12],
            'coverage': coverage(fleet)}
