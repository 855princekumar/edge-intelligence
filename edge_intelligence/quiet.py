"""Quiet windows: which nodes are idle, cool, steadily online and power-clean at a given hour.

For maintenance that should disturb nobody (an update, a benchmark, a disk check): pick node types
that are usually idle at night, give the local hour, and get a ranked list with the reason for every
node left out. Everything comes from the hourly history the engine already reads; nothing is run on
a node.

  eligible when, at that hour over the last N days:
    online in at least 90% of the hours seen, with readings on at least 5 days
    median CPU under 25%, daily peak temperature under 65 degrees C
    no under-voltage or throttling in the last 7 days
    no warning or critical finding from the detectors now
  ranked by median CPU, then the 90th percentile of the CPU peak, then temperature
"""
import statistics
from datetime import timedelta

from edge_intelligence import detectors

MAX_CPU_MEDIAN = 25.0
MAX_TEMP = 65.0
MIN_ONLINE = 0.9
MIN_DAYS = 5


def _p90(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.9 * (len(xs) - 1))))] if xs else None


def parse_tz(tz):
    """'+05:30' or '-3' or 'UTC' -> minutes east of UTC."""
    tz = (tz or 'UTC').strip().upper()
    if tz in ('UTC', 'Z', ''):
        return 0
    sign = -1 if tz.startswith('-') else 1
    hh, _, mm = tz.lstrip('+-').partition(':')
    return sign * (int(hh) * 60 + int(mm or 0))


def utc_hours(local_hour, hours, tz_minutes):
    """The UTC hours (0-23) covered by [local_hour, local_hour + hours) in that zone, at hour grain."""
    start = (local_hour * 60 - tz_minutes) % 1440
    return sorted({((start + 60 * i) // 60) % 24 for i in range(hours)} | {((start + 60 * hours - 1) // 60) % 24})


def rank(fleet, types=(), local_hour=2, hours=1, tz='UTC', days=14, rules=None, enabled=None, findings=None):
    tz_min = parse_tz(tz)
    want = set(utc_hours(local_hour, hours, tz_min))
    since = fleet.now - timedelta(days=days)
    week = fleet.now - timedelta(days=7)
    types = {t.strip().lower() for t in types if t.strip()}
    if findings is None:
        findings = detectors.detect(fleet, min(7, days), 28, rules=rules, enabled=enabled)
    flagged = {}
    for f in findings:
        if f.severity in (detectors.WARNING, detectors.CRITICAL):
            flagged.setdefault(f.node_id, []).append(f.kind)
    ok, out = [], []
    for nid, n in sorted(fleet.nodes.items()):
        if types and (n.get('node_type') or '').strip().lower() not in types:
            continue
        rows = [r for r in fleet.hourly.get(nid, []) if r['hour'] >= since and r['hour'].hour in want]
        why = []
        day_set = {r['hour'].date() for r in rows if r.get('samples')}
        seen = sum(r.get('samples') or 0 for r in rows)
        up = sum(r.get('online') or 0 for r in rows)
        online = up / seen if seen else 0.0
        cpu = [r['cpu_avg'] for r in rows if r.get('cpu_avg') is not None]
        peak = [r['cpu_max'] for r in rows if r.get('cpu_max') is not None]
        temp = [r['temp_max'] for r in rows if r.get('temp_max') is not None]
        recent = [r for r in fleet.hourly.get(nid, []) if r['hour'] >= week]
        uv = sum(r.get('under_voltage') or 0 for r in recent)
        thr = sum(r.get('throttled') or 0 for r in recent)
        cpu_med = statistics.median(cpu) if cpu else None
        temp_med = statistics.median(temp) if temp else None
        if len(day_set) < MIN_DAYS:
            why.append('readings at that hour on %d day(s), %d needed' % (len(day_set), MIN_DAYS))
        if seen and online < MIN_ONLINE:
            why.append('online %.0f%% of the time at that hour' % (100 * online))
        if cpu_med is not None and cpu_med >= MAX_CPU_MEDIAN:
            why.append('busy at that hour (median CPU %.0f%%)' % cpu_med)
        if temp and max(temp) >= MAX_TEMP:
            why.append('warm at that hour (up to %.0f degrees C)' % max(temp))
        if uv or thr:
            why.append('under-voltage or throttling in the last 7 days')
        if nid in flagged:
            why.append('flagged now: ' + ', '.join(sorted(set(flagged[nid]))))
        row = {'node': n['name'], 'node_id': nid, 'node_type': n.get('node_type'), 'days_seen': len(day_set),
               'online_pct': round(100 * online, 1), 'cpu_median': round(cpu_med, 1) if cpu_med is not None else None,
               'cpu_peak_p90': round(_p90(peak), 1) if peak else None,
               'temp_median': round(temp_med, 1) if temp_med is not None else None, 'eligible': not why, 'why_not': why}
        (ok if not why else out).append(row)
    ok.sort(key=lambda r: (r['cpu_median'] or 0, r['cpu_peak_p90'] or 0, r['temp_median'] or 0))
    return {'local_hour': local_hour, 'hours': hours, 'tz': tz, 'utc_hours': sorted(want), 'days': days,
            'types': sorted(types), 'eligible': ok, 'left_out': out,
            'rules': {'max_cpu_median': MAX_CPU_MEDIAN, 'max_temp_c': MAX_TEMP, 'min_online': MIN_ONLINE, 'min_days': MIN_DAYS}}
