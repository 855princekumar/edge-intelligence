"""Layer 1, machine learning: connecting the dots across the fleet.

  correlations  Spearman rank correlation between the daily signals of every
                node (under-voltage, throttling, heat, reboots, downtime, peak
                temperature): which problems travel together. Standard library.
  clusters      k-means on each node's profile (standardised), k chosen by the
                silhouette score: groups of nodes that behave alike (a site, a
                batch of power supplies, a hot enclosure). Standard library.
  forest        a random forest trained on the faults recorded on the Hardware
                page (or faults.csv): for each fault, the node's profile in the
                week before it, against nodes that did not fail then. It
                predicts each node's risk of a fault, with cross-validated
                ROC AUC and the features that matter. Needs scikit-learn
                (pip install edge-intelligence[ml]) and enough recorded faults;
                without either it says so and stays out of the report.

Correlation is not cause: the report words them as "travel together", and the
forest's risk is a ranking to look at first, not a verdict.
"""
import math
import random
import statistics
from datetime import timedelta

from edge_intelligence import detectors

SIGNALS = (('under_voltage', 'under-voltage minutes'), ('throttled', 'throttled minutes'), ('hot', 'hot minutes'),
           ('reboots', 'reboots'), ('down', 'minutes down'), ('temp_max', 'peak temperature'))
# Links that are physics or bookkeeping, not discoveries: shown, but marked, so nobody reads them as insight.
EXPECTED = {frozenset(('under_voltage', 'throttled')): "a Raspberry Pi's firmware slows the CPU while the supply is low",
            frozenset(('hot', 'temp_max')): 'hot minutes are counted from the same temperature readings',
            frozenset(('hot', 'throttled')): 'the firmware slows the CPU when the chip is hot'}
FEATURES = ('uv_per_day', 'uv_events', 'volts_low', 'hot_per_day', 'throttled_per_day', 'temp_peak', 'reboots', 'down_pct',
            'disk_pct', 'peripheral_events')
LABELS = {'uv_per_day': 'under-voltage minutes a day', 'uv_events': 'under-voltage events', 'volts_low': 'lowest supply voltage',
          'hot_per_day': 'hot minutes a day', 'throttled_per_day': 'throttled minutes a day', 'temp_peak': 'peak temperature',
          'reboots': 'reboots', 'down_pct': 'percent of time down', 'disk_pct': 'disk percent full',
          'peripheral_events': 'peripheral disconnects and errors'}


# ------------------------------------------------------------------ correlations
def ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def pearson(a, b):
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    if not sa or not sb:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=False)) / (sa * sb)


def spearman(a, b):
    return pearson(ranks(a), ranks(b))


def node_days(fleet, days):
    """One row per node and day with readings, over the whole loaded window."""
    rows = []
    for nid in fleet.nodes:
        for d in detectors.daily(fleet.hourly.get(nid, []), fleet.start, days):
            if d and d['samples']:
                rows.append({'under_voltage': d['under_voltage'], 'throttled': d['throttled'], 'hot': d['hot'],
                             'reboots': d['reboots'], 'down': d['samples'] - d['up'],
                             'temp_max': d['temp_max'] if d['temp_max'] is not None else float('nan')})
    return rows


def correlations(fleet, days, min_rho=0.4, min_n=30):
    rows = node_days(fleet, days)
    out = []
    for i, (a, la) in enumerate(SIGNALS):
        for b, lb in SIGNALS[i + 1:]:
            pairs = [(r[a], r[b]) for r in rows if r[a] == r[a] and r[b] == r[b]]
            if len(pairs) < min_n:
                continue
            xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
            if len(set(xs)) < 2 or len(set(ys)) < 2:
                continue
            rho = spearman(xs, ys)
            if rho is None or abs(rho) < min_rho:
                continue
            z = abs(rho) * math.sqrt(len(pairs) - 1)          # large-sample test of rho = 0
            p = math.erfc(z / math.sqrt(2))
            c = {'a': la, 'b': lb, 'rho': round(rho, 3), 'n_node_days': len(pairs), 'p_value': p,
                 'reads': '%s and %s %s (Spearman %.2f over %d node-days)' % (
                     la, lb, 'rise together' if rho > 0 else 'move in opposite directions', rho, len(pairs))}
            why = EXPECTED.get(frozenset((a, b)))
            if why and rho > 0:
                c['expected'] = why
                c['reads'] += '. Expected: ' + why
            out.append(c)
    return sorted(out, key=lambda c: -abs(c['rho']))


# ------------------------------------------------------------------ features per node
def profile(fleet, nid, start, days):
    rows = detectors._present(detectors.daily(fleet.hourly.get(nid, []), start, days))
    if not rows:
        return None
    n = len(rows)
    samples = sum(d['samples'] for d in rows)
    volts = [d['input_volts_min'] for d in rows if d['input_volts_min'] is not None]
    temps = [d['temp_max'] for d in rows if d['temp_max'] is not None]
    disks = [d['disk_max'] for d in rows if d['disk_max'] is not None]
    end = start + timedelta(days=days)
    return {'uv_per_day': sum(d['under_voltage'] for d in rows) / n,
            'uv_events': sum(1 for e in fleet.power.get(nid, []) if start <= e['started_at'] < end),
            'volts_low': min(volts) if volts else 5.1,
            'hot_per_day': sum(d['hot'] for d in rows) / n, 'throttled_per_day': sum(d['throttled'] for d in rows) / n,
            'temp_peak': max(temps) if temps else 50.0, 'reboots': sum(d['reboots'] for d in rows),
            'down_pct': 100.0 * (samples - sum(d['up'] for d in rows)) / samples if samples else 0.0,
            'disk_pct': disks[-1] if disks else 0.0,
            'peripheral_events': sum(e['count'] for e in fleet.peripherals.get(nid, []) if start <= e['at'] < end)}


def _standardise(vectors):
    cols = list(zip(*vectors, strict=False))
    mu = [statistics.fmean(c) for c in cols]
    sd = [statistics.pstdev(c) or 1.0 for c in cols]
    return [[(v - m) / s for v, m, s in zip(vec, mu, sd, strict=False)] for vec in vectors], mu, sd


def _dist(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b, strict=False))


def kmeans(points, k, iters=100):
    """Deterministic k-means: farthest-point start, then Lloyd's iterations."""
    centres = [points[0]]
    while len(centres) < k:
        centres.append(max(points, key=lambda p: min(_dist(p, c) for c in centres)))
    assign = [0] * len(points)
    for _ in range(iters):
        new = [min(range(k), key=lambda j, p=p: _dist(p, centres[j])) for p in points]
        if new == assign and _ > 0:
            break
        assign = new
        for j in range(k):
            members = [p for p, a in zip(points, assign, strict=False) if a == j]
            if members:
                centres[j] = [statistics.fmean(col) for col in zip(*members, strict=False)]
    return assign, centres


def silhouette(points, assign, k):
    scores = []
    for i, p in enumerate(points):
        own = [math.sqrt(_dist(p, q)) for j, q in enumerate(points) if assign[j] == assign[i] and j != i]
        if not own:
            continue
        a = statistics.fmean(own)
        b = min((statistics.fmean([math.sqrt(_dist(p, q)) for j, q in enumerate(points) if assign[j] == c])
                 for c in range(k) if c != assign[i] and any(x == c for x in assign)), default=None)
        if b is None:
            continue
        scores.append((b - a) / max(a, b) if max(a, b) else 0.0)
    return statistics.fmean(scores) if scores else -1.0


def clusters(fleet, recent_days, fixed_k=0, min_nodes=8):
    ids, vecs = [], []
    for nid in sorted(fleet.nodes):
        p = profile(fleet, nid, fleet.split, recent_days)
        if p:
            ids.append(nid)
            vecs.append([p[f] for f in FEATURES])
    if len(ids) < min_nodes:
        return {'note': 'clustering needs at least %d nodes with data; found %d' % (min_nodes, len(ids))}
    pts, mu, sd = _standardise(vecs)
    best = None
    for k in ([fixed_k] if fixed_k else range(2, min(6, len(ids) // 2) + 1)):
        assign, centres = kmeans(pts, k)
        s = silhouette(pts, assign, k)
        if best is None or s > best[0]:
            best = (s, k, assign, centres)
    s, k, assign, centres = best
    groups = []
    for j in range(k):
        members = [fleet.nodes[ids[i]]['name'] for i, a in enumerate(assign) if a == j]
        if not members:
            continue
        traits = sorted(((centres[j][f], FEATURES[f]) for f in range(len(FEATURES))), key=lambda t: -abs(t[0]))
        marked = [('high ' if z > 0 else 'low ') + LABELS[name] for z, name in traits if abs(z) >= 0.8][:3]
        mean = {FEATURES[f]: round(centres[j][f] * sd[f] + mu[f], 2) + 0.0 for f in range(len(FEATURES))}
        groups.append({'nodes': sorted(members), 'size': len(members),
                       'profile': ', '.join(marked) if marked else 'close to the fleet average', 'means': mean})
    groups.sort(key=lambda g: g['size'])
    out = {'k': k, 'silhouette': round(s, 3), 'groups': groups,
           'quality': 'clear' if s >= 0.5 else ('fair' if s >= 0.25 else 'weak: the fleet is fairly uniform')}
    # A high silhouette with one big group and a few tiny ones is outlier detection, not groups:
    # say so, so the score is not read as "the fleet has k kinds of nodes".
    small = [g for g in groups if g['size'] <= max(2, len(ids) // 50)]
    if len(groups) - len(small) <= 1 and small:
        apart = sum(g['size'] for g in small)
        out['quality'] = 'outliers: one group holds the fleet; the %d node(s) set apart behave very differently' % apart
        out['outliers'] = [n for g in small for n in g['nodes']]
    return out


# ------------------------------------------------------------------ random forest
def forest(cfg, load, fleet, lead_days=7, min_faults=6, seed=7):
    """Train on recorded faults, predict each node's risk now. load(now, recent_days) gives the fleet at a time."""
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.model_selection import StratifiedKFold, cross_val_score
    except ImportError:
        return {'note': 'the random forest needs scikit-learn (pip install edge-intelligence[ml])'}
    faults = [f for f in fleet.faults if (f['started_at'] or f['created_at'])]
    if len(faults) < min_faults:
        return {'note': 'the random forest needs at least %d recorded faults to learn from; found %d '
                        '(record faults on the Hardware page, or in faults.csv)' % (min_faults, len(faults))}
    rng = random.Random(seed)  # noqa: S311  # nosec B311 - sampling training examples, not security
    X, y = [], []
    for f in faults:
        t = f['started_at'] or f['created_at']
        past = load(t, lead_days)
        faulty = f['node_id']
        p = profile(past, faulty, past.split, lead_days)
        if p:
            X.append([p[k] for k in FEATURES])
            y.append(1)
        others = [nid for nid in past.nodes if nid != faulty]
        for nid in rng.sample(others, min(3, len(others))):          # nodes that did not fail at that time
            q = profile(past, nid, past.split, lead_days)
            if q and not any(g['node_id'] == nid and abs(((g['started_at'] or g['created_at']) - t).days) <= 14 for g in faults):
                X.append([q[k] for k in FEATURES])
                y.append(0)
    pos = sum(y)
    if pos < min_faults or len(y) - pos < min_faults:
        return {'note': 'not enough usable fault and healthy examples (%d and %d) for a forest' % (pos, len(y) - pos)}
    model = RandomForestClassifier(n_estimators=300, min_samples_leaf=2, class_weight='balanced', random_state=seed)
    folds = min(5, pos, len(y) - pos)
    auc = cross_val_score(model, X, y, cv=StratifiedKFold(folds, shuffle=True, random_state=seed), scoring='roc_auc')
    model.fit(X, y)
    risk = []
    for nid in fleet.nodes:
        p = profile(fleet, nid, fleet.split, lead_days)
        if p:
            risk.append({'node': fleet.nodes[nid]['name'], 'risk': round(float(model.predict_proba([[p[k] for k in FEATURES]])[0][1]), 3)})
    risk.sort(key=lambda r: -r['risk'])
    imp = sorted(zip(FEATURES, model.feature_importances_, strict=False), key=lambda t: -t[1])
    return {'examples': len(y), 'faults': pos, 'cv_folds': folds, 'roc_auc': round(float(statistics.fmean(auc)), 3),
            'roc_auc_spread': round(float(statistics.pstdev(auc)), 3),
            'importance': [{'feature': LABELS[k], 'weight': round(float(w), 3)} for k, w in imp if w > 0][:6],
            'risk': risk[:20],
            'trust': 'useful' if statistics.fmean(auc) >= 0.75 else 'weak: rank only, do not act on it alone'}


def analyse(cfg, load, fleet, heavy=True):
    """Everything above that is switched on in the config ([ml]). heavy: also train the forest (daily)."""
    if not cfg.ml.get('enabled', True):
        return {'enabled': False}
    out = {'enabled': True, 'correlations': correlations(fleet, cfg.baseline_days + cfg.recent_days)}
    out['clusters'] = clusters(fleet, cfg.recent_days, fixed_k=int(cfg.ml.get('clusters') or 0))
    if cfg.ml.get('forest', True) and heavy:
        out['forest'] = forest(cfg, load, fleet, min_faults=int(cfg.ml.get('min_faults_for_forest') or 6))
    elif cfg.ml.get('forest', True):
        out['forest'] = {'note': 'the random forest is trained with the daily report'}
    return out
