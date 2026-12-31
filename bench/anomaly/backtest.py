"""Does River's streaming anomaly detection earn a place in edge-intelligence?

Replays 75 days of real hourly readings, node by node, hour by hour (no future data). Each
detector gives every node-hour a score; an alarm is a score above that detector's own threshold,
set so every detector raises the SAME number of alarms (a fair comparison). Then:

  incident   the start of an outage (online 0 after >= 6 good hours), a reboot hour, or the
             start of an under-voltage episode (power_events)
  precision  share of alarms followed by an incident on that node within 24 h
  recall     share of incidents with an alarm on that node in the 24 h before
  lift       precision divided by the random-alarm precision at the same rate

Detectors:
  river-hst  River HalfSpaceTrees on each node's scaled readings (cpu, temp, disk, volts,
             throttling), learning online after a 72 h warm-up
  zscore     per node and metric, the largest robust z-score (rolling median and MAD over the
             last 168 h): roughly the existing detectors' idea, hourly
  random     alarms at random node-hours (the floor)

Features exclude the incident signals themselves (online, reboots, under-voltage counts).
    python backtest.py fleet.csv.gz out.json
"""
import csv
import gzip
import io
import json
import math
import random
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta

FEATURES = ('cpu_avg', 'cpu_max', 'temp_avg', 'temp_max', 'disk_max', 'core_volts_min', 'input_volts_min', 'throttled')
WARMUP_H = 72
HORIZON_H = 24
ALARM_RATES = (0.002, 0.005, 0.01, 0.02)      # alarms per scored node-hour (0.14 to 1.45 a node-week here)


def num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def when(v):
    try:
        return datetime.fromisoformat(str(v).replace('Z', ''))
    except ValueError:
        return None


def load(path):
    text = gzip.open(path, 'rt', encoding='utf-8').read()
    rows, power = defaultdict(list), defaultdict(list)
    rd = csv.reader(io.StringIO(text))
    head = next(rd)
    for r in rd:
        if not r or r[0] == '#power':
            continue
        if r[0] == 'P':
            t = when(r[3])
            if t:
                power[int(r[1])].append(t)
            continue
        if r[0] in ('F', 'I'):
            continue
        d = dict(zip(head, r, strict=False))
        d['hour'] = when(d['hour'])
        rows[int(d['node_id'])].append(d)
    for v in rows.values():
        v.sort(key=lambda d: d['hour'])
    return rows, power


def incidents(rows, power):
    """node -> sorted incident hours."""
    out = defaultdict(set)
    for nid, rs in rows.items():
        good = 0
        for d in rs:
            on = num(d['online']) or 0
            if on <= 0 and good >= 6:
                out[nid].add(d['hour'])
            good = good + 1 if on > 0 else 0
            if (num(d['reboots']) or 0) > 0:
                out[nid].add(d['hour'])
    for nid, ts in power.items():
        for t in sorted(ts):
            h = t.replace(minute=0, second=0, microsecond=0)
            if not any(abs((h - x).total_seconds()) < 6 * 3600 for x in out[nid] if x <= h):
                out[nid].add(h)
    return {k: sorted(v) for k, v in out.items()}


def vec(d):
    return {f: num(d[f]) for f in FEATURES if num(d[f]) is not None}


def score_river(rows):
    from river import anomaly, compose, preprocessing
    out = {}
    for nid, rs in rows.items():
        model = compose.Pipeline(preprocessing.MinMaxScaler(), anomaly.HalfSpaceTrees(n_trees=15, height=8, window_size=72, seed=7))
        sc = []
        for i, d in enumerate(rs):
            x = vec(d)
            if not x or (num(d['online']) or 0) <= 0:
                sc.append(None)
                continue
            s = model.score_one(x) if i >= WARMUP_H else None
            model.learn_one(x)
            sc.append(s)
        out[nid] = sc
    return out


def score_z(rows):
    out = {}
    for nid, rs in rows.items():
        hist = {f: deque(maxlen=168) for f in FEATURES}
        sc = []
        for i, d in enumerate(rs):
            x = vec(d)
            if not x or (num(d['online']) or 0) <= 0:
                sc.append(None)
                continue
            best = None
            if i >= WARMUP_H:
                for f, v in x.items():
                    h = hist[f]
                    if len(h) >= 24:
                        s = sorted(h)
                        med = s[len(s) // 2]
                        mad = sorted(abs(a - med) for a in s)[len(s) // 2] or 1e-9
                        z = abs(v - med) / (1.4826 * mad)
                        best = z if best is None else max(best, z)
            for f, v in x.items():
                hist[f].append(v)
            sc.append(best)
        out[nid] = sc
    return out


def evaluate(rows, inc, scores, rate, rng=None):
    flat = [(s, nid, i) for nid, sc in scores.items() for i, s in enumerate(sc) if s is not None]
    k = max(1, int(len(flat) * rate))
    if rng is not None:
        alarms = rng.sample(flat, k)
    else:
        alarms = sorted(flat, key=lambda t: -t[0])[:k]
    hit = 0
    alarm_hours = defaultdict(list)
    for _s, nid, i in alarms:
        t = rows[nid][i]['hour']
        alarm_hours[nid].append(t)
        if any(t < x <= t + timedelta(hours=HORIZON_H) for x in inc.get(nid, [])):
            hit += 1
    n_inc = caught = 0
    for nid, xs in inc.items():
        for x in xs:
            n_inc += 1
            if any(x - timedelta(hours=HORIZON_H) <= t < x for t in alarm_hours.get(nid, [])):
                caught += 1
    node_weeks = sum(len(sc) for sc in scores.values()) / 168
    return {'alarms': k, 'alarms_per_node_week': round(k / node_weeks, 2), 'precision': round(hit / k, 4),
            'recall': round(caught / max(1, n_inc), 4)}


def main(path, out_path):
    t0 = time.time()
    rows, power = load(path)
    inc = incidents(rows, power)
    hours = sum(len(v) for v in rows.values())
    print('nodes %d, node-hours %d, incidents %d (%.1fs)' % (len(rows), hours, sum(len(v) for v in inc.values()), time.time() - t0))
    t = time.time()
    s_r = score_river(rows)
    t_r = time.time() - t
    t = time.time()
    s_z = score_z(rows)
    t_z = time.time() - t
    print('scored: river %.1fs, zscore %.1fs' % (t_r, t_z))
    res = {'nodes': len(rows), 'node_hours': hours, 'incidents': sum(len(v) for v in inc.values()),
           'river_seconds': round(t_r, 1), 'zscore_seconds': round(t_z, 1), 'rates': []}
    for rate in ALARM_RATES:
        rr = evaluate(rows, inc, s_r, rate)
        zz = evaluate(rows, inc, s_z, rate)
        rnd = [evaluate(rows, inc, s_r, rate, random.Random(seed)) for seed in range(5)]  # noqa: S311 - a baseline, not security
        base = sum(x['precision'] for x in rnd) / len(rnd)
        row = {'rate': rate, 'river': rr, 'zscore': zz, 'random_precision': round(base, 4),
               'river_lift': round(rr['precision'] / base, 2) if base else None,
               'zscore_lift': round(zz['precision'] / base, 2) if base else None}
        res['rates'].append(row)
        print('rate %.3f (%.2f/node-week): river p=%.3f r=%.3f lift %.2f | zscore p=%.3f r=%.3f lift %.2f | random p=%.3f' % (
            rate, rr['alarms_per_node_week'], rr['precision'], rr['recall'], row['river_lift'] or 0,
            zz['precision'], zz['recall'], row['zscore_lift'] or 0, base))
    json.dump(res, open(out_path, 'w'), indent=1)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
