"""Layer 1 machine learning on a realistic synthetic fleet: 24 nodes over 70 days.

  pwr-1..8   each fails (a power fault on record) on a different day; in the
             week before, under-voltage comes almost every day and the supply sags
  hot-1..6   a hot enclosure: hot and throttled every afternoon, all along
  noisy-1,2  an odd under-voltage minute now and then, never a fault
  ok-1..8    nothing
"""
import csv
import random
from datetime import datetime, timedelta

import pytest

from edge_intelligence import engine, ml
from edge_intelligence.config import Config

END = datetime(2026, 12, 1)
DAYS = 70


def build(folder):
    rng = random.Random(3)
    nodes = ['pwr-%d' % i for i in range(1, 9)] + ['hot-%d' % i for i in range(1, 7)] + \
            ['noisy-1', 'noisy-2'] + ['ok-%d' % i for i in range(1, 9)]
    fault_at = {'pwr-%d' % i: END - timedelta(days=5 + i * 6) for i in range(1, 9)}
    with open(folder / 'readings.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=['timestamp', 'node', 'online', 'temperature_c', 'under_voltage', 'throttled',
                                           'input_volts', 'disk_percent', 'reboot'])
        w.writeheader()
        for h in range(DAYS * 24):
            t = END - timedelta(days=DAYS) + timedelta(hours=h)
            for n in nodes:
                r = {'timestamp': t.isoformat(), 'node': n, 'online': 1, 'temperature_c': 50 + rng.random() * 4,
                     'under_voltage': 0, 'throttled': 0, 'input_volts': 5.1 - rng.random() * 0.03, 'disk_percent': 40, 'reboot': 0}
                if n.startswith('pwr-'):
                    before = fault_at[n] - t
                    if timedelta(0) <= before <= timedelta(days=7):
                        r['input_volts'] = 4.7 + rng.random() * 0.1
                        if t.hour in (2, 9, 17):
                            r.update(under_voltage=1, input_volts=4.55, reboot=1 if t.hour == 9 and rng.random() < 0.3 else 0)
                    elif timedelta(0) > before > -timedelta(days=1):
                        r['online'] = 0                                # down for the repair
                if n.startswith('hot-') and 12 <= t.hour < 17:
                    r.update(temperature_c=76 + rng.random() * 3, throttled=1)
                if n.startswith('noisy-') and rng.random() < 0.004:
                    r.update(under_voltage=1, input_volts=4.6)
                w.writerow(r)
    with open(folder / 'faults.csv', 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['node', 'component', 'started_at'])
        for n, t in fault_at.items():
            w.writerow([n, 'power', t.isoformat()])
    return fault_at


@pytest.fixture(scope='module')
def fleet_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp('fleet')
    build(d)
    return d


def cfg_for(d, **ml_opts):
    c = Config(data_dir=str(d), out_dir=str(d / 'out'), baseline_days=56, recent_days=14)
    c.ml = dict(c.ml, **ml_opts)
    return c


def test_spearman_and_kmeans_basics():
    assert abs(ml.spearman([1, 2, 3, 4], [10, 20, 30, 40]) - 1) < 1e-9
    assert abs(ml.spearman([1, 2, 3, 4], [4, 3, 2, 1]) + 1) < 1e-9
    assert ml.ranks([5, 1, 5, 2]) == [3.5, 1, 3.5, 2]
    pts = [[0, 0], [0, 0.2], [0.1, 0], [10, 10], [10, 10.3], [9.8, 10]]
    assign, _ = ml.kmeans(pts, 2)
    assert assign[0] == assign[1] == assign[2] != assign[3] == assign[4] == assign[5]
    assert ml.silhouette(pts, assign, 2) > 0.9


def test_correlations_connect_heat_and_throttling(fleet_dir):
    c = cfg_for(fleet_dir)
    f = engine.load(c, now=END)
    cor = ml.correlations(f, c.baseline_days + c.recent_days)
    pairs = {(x['a'], x['b']): x for x in cor}
    heat = pairs[('throttled minutes', 'hot minutes')]
    assert heat['rho'] > 0.8 and heat['p_value'] < 1e-6 and 'rise together' in heat['reads']


def test_clusters_find_the_hot_enclosure(fleet_dir):
    c = cfg_for(fleet_dir)
    f = engine.load(c, now=END)
    res = ml.clusters(f, 14)
    hot = next(g for g in res['groups'] if 'hot-1' in g['nodes'])
    assert set(hot['nodes']) == {'hot-%d' % i for i in range(1, 7)}
    assert 'high' in hot['profile'] and ('hot minutes' in hot['profile'] or 'throttled' in hot['profile'])
    assert res['silhouette'] > 0.25


def test_the_forest_learns_from_recorded_faults(fleet_dir):
    c = cfg_for(fleet_dir)
    f = engine.load(c, now=END)
    res = ml.forest(c, lambda t, rd: engine.load(c, now=t, recent_days=rd), f, min_faults=6)
    assert res['faults'] == 8 and res['roc_auc'] >= 0.8 and res['trust'] == 'useful', res
    # the planted pattern is power: under-voltage, a sagging supply, and the reboots it causes. Which of
    # them ranks first depends on the scikit-learn version (1.9 puts reboots first); a power signal
    # must be among the top three.
    top = [x['feature'] for x in res['importance'][:3]]
    assert set(top) & {'under-voltage minutes a day', 'lowest supply voltage', 'under-voltage events'}, top


def test_the_forest_says_when_it_cannot_learn(fleet_dir):
    c = cfg_for(fleet_dir)
    f = engine.load(c, now=END)
    res = ml.forest(c, lambda t, rd: engine.load(c, now=t, recent_days=rd), f, min_faults=20)
    assert 'at least 20 recorded faults' in res['note'] and 'risk' not in res


def test_ml_is_in_the_report_and_can_be_switched_off(fleet_dir):
    rep = engine.run(cfg_for(fleet_dir), now=END, narrate=False, second_opinion=True)    # the daily run
    assert rep['ml']['enabled'] and rep['ml']['correlations'] and rep['ml']['clusters']['groups']
    assert 'roc_auc' in rep['ml']['forest']
    off = engine.run(cfg_for(fleet_dir, enabled=False), now=END, narrate=False)
    assert off['ml'] == {'enabled': False}
    hourly = engine.run(cfg_for(fleet_dir), now=END, narrate=False)
    assert 'daily report' in hourly['ml']['forest']['note'] and hourly['ml']['correlations']
