"""Lessons from the first run on a real fleet (0.1.2):

  throttling during under-voltage is the power problem (a Pi slows its CPU when the supply sags), so it is
  not reported a second time as throttling; correlations that are physics are marked as expected;
  a clustering that only sets a few odd nodes apart says so; and `quiet` finds nodes idle at an hour.
"""
from datetime import datetime, timedelta

from edge_intelligence import detectors, ml, quiet
from edge_intelligence.source import Fleet

NOW = datetime(2026, 12, 12, 0, 0)


def row(nid, h, **kw):
    r = {'node_id': nid, 'hour': h, 'samples': 60, 'online': 60, 'offline': 0, 'heartbeat_only': 0, 'vpn_only': 0,
         'reboots': 0, 'cpu_avg': 5.0, 'cpu_max': 20.0, 'temp_avg': 45.0, 'temp_max': 48.0, 'disk_max': 30.0,
         'throttled': 0, 'under_voltage': 0, 'temp_warm': 0, 'temp_hot': 0, 'core_volts_min': 0.85, 'input_volts_min': None}
    r.update(kw)
    return r


def fleet(nodes, make):
    f = Fleet(now=NOW, start=NOW - timedelta(days=35), split=NOW - timedelta(days=7))
    for nid, name, typ in nodes:
        f.nodes[nid] = {'id': nid, 'name': name, 'node_type': typ}
        f.hourly[nid] = [make(nid, f.start + timedelta(hours=i)) for i in range(35 * 24)]
    return f


def test_throttling_during_under_voltage_is_not_reported_twice():
    def make(nid, h):
        recent = h >= NOW - timedelta(days=7)
        if nid == 1 and recent and h.hour == 3:          # supply sags: the firmware throttles at the same time
            return row(nid, h, under_voltage=20, throttled=20)
        if nid == 2 and recent and h.hour == 14:         # hot afternoons: throttling on its own
            return row(nid, h, throttled=15, temp_max=80.0)
        return row(nid, h)
    f = fleet([(1, 'sagging', 'logger'), (2, 'hot', 'logger')], make)
    found = detectors.detect(f, 7, 28)
    kinds = {(x.node_id, x.kind) for x in found}
    assert (1, 'power') in kinds and (1, 'throttling') not in kinds
    thr = [x for x in found if x.node_id == 2 and x.kind == 'throttling']
    assert thr and thr[0].evidence['throttled_minutes_recent'] == 7 * 15
    assert thr[0].evidence['throttled_minutes_during_under_voltage'] == 0


def test_physics_correlations_are_marked_expected():
    def make(nid, h):
        uv = 10 if (nid % 3 == 0 and h.day % 2 == 0 and h.hour == 4) else 0
        return row(nid, h, under_voltage=uv, throttled=uv)
    f = fleet([(i, 'n%d' % i, 'logger') for i in range(1, 13)], make)
    cs = ml.correlations(f, 35)
    pair = [c for c in cs if {c['a'], c['b']} == {'under-voltage minutes', 'throttled minutes'}]
    assert pair and 'expected' in pair[0] and 'Expected:' in pair[0]['reads']


def test_a_clustering_of_outliers_says_so():
    def make(nid, h):
        if nid == 1:
            return row(nid, h, under_voltage=30, throttled=30, reboots=1 if h.hour == 0 else 0)
        return row(nid, h, cpu_avg=5.0 + (nid % 4) * 0.1)
    f = fleet([(i, 'n%d' % i, 'logger') for i in range(1, 41)], make)
    c = ml.clusters(f, 7)
    assert c['quality'].startswith('outliers') and 'n1' in c['outliers']
    assert all(v == v and str(v) != '-0.0' for g in c['groups'] for v in g['means'].values())


def test_quiet_ranks_idle_nodes_and_says_why_others_are_left_out():
    busy_utc = {20, 21}                                       # 02:00 to 03:00 at +05:30

    def make(nid, h):
        if nid == 2 and h.hour in busy_utc:
            return row(nid, h, cpu_avg=60.0, cpu_max=95.0)
        if nid == 3 and h.hour in busy_utc and h.day % 3:
            return row(nid, h, online=0, offline=60)
        if nid == 4 and h >= NOW - timedelta(days=2) and h.hour == 10:
            return row(nid, h, under_voltage=5, throttled=5)
        return row(nid, h, cpu_avg=3.0 + nid)
    f = fleet([(1, 'idle', 'detector'), (2, 'busy', 'detector'), (3, 'flaky', 'detector'), (4, 'sags', 'detector'),
               (5, 'idle-too', 'detector'), (6, 'other-kind', 'logger')], make)
    r = quiet.rank(f, types=['detector'], local_hour=2, hours=1, tz='+05:30', days=14)
    assert r['utc_hours'] == [20, 21]
    assert [x['node'] for x in r['eligible']] == ['idle', 'idle-too']
    why = {x['node']: ' '.join(x['why_not']) for x in r['left_out']}
    assert 'busy' in why['busy'] and 'online' in why['flaky'] and 'under-voltage' in why['sags']
    assert 'other-kind' not in why                            # other types are not considered at all


def test_time_zone_parsing():
    assert quiet.parse_tz('+05:30') == 330 and quiet.parse_tz('-3') == -180 and quiet.parse_tz('UTC') == 0
    assert quiet.utc_hours(2, 1, 0) == [2] and quiet.utc_hours(23, 2, 0) == [0, 23]


def test_the_web_view_works_under_a_path_prefix():
    """EdgeShell serves it at /intelligence/: every URL in the page and its script is relative."""
    import os
    import re
    web = os.path.join(os.path.dirname(quiet.__file__), 'web')
    html = open(os.path.join(web, 'index.html'), encoding='utf-8').read()
    js = open(os.path.join(web, 'app.js'), encoding='utf-8').read()
    assert not re.search(r'(href|src)="/', html)
    assert not re.search(r"""api\(['"]/""", js) and "fetch('/" not in js
