"""0.1.4: the report never drops a kind of problem. A storage warning (a disk 93 % full) is in the product life
cycle and the watch list even when twenty power and uptime findings score higher."""
from edge_intelligence import report_html


def _f(node, kind, sev, score, **ev):
    return {'node_id': hash(node) % 1000, 'node_name': node, 'kind': kind, 'severity': sev, 'score': score,
            'title': '%s on %s' % (kind, node), 'evidence': ev, 'action': 'do something'}


def report(findings):
    return {'engine': 'edge-intelligence test', 'generated_at': '2026-12-13T12:00:00Z', 'source': 'test',
            'period': {'recent_from': '2026-12-06T12:00:00Z', 'to': '2026-12-13T12:00:00Z', 'recent_days': 7, 'baseline_days': 28},
            'totals': {'nodes': 40, 'nodes_flagged': 30, 'critical': 15, 'warning': 15, 'info': 0, 'second_opinions': 0, 'disputed': 0},
            'findings': findings, 'overview': {}, 'fleet_daily': [], 'series': {}, 'ml': {}, 'rules': {}, 'branding': {}}


def test_a_storage_warning_is_never_pushed_out():
    fs = [_f('pwr-%02d' % i, 'power', 'critical', 0.99, events_recent=50 + i) for i in range(15)]
    fs += [_f('up-%02d' % i, 'availability', 'warning', 0.98, uptime_recent_percent=80) for i in range(12)]
    fs += [_f('disk-node', 'storage', 'warning', 0.7, disk_percent=93.3)]
    html = report_html.render(report(fs))
    life = html[html.index('Product life cycle'):html.index('What travels together')]
    assert 'disk-node' in life and '93%' in life                          # the row, with its value in the cell
    watch = html[html.index('Watch list'):html.index('Fleet trends')]
    assert 'disk-node' in watch and 'disk 93% full' in watch               # one of each kind first
    assert all('pwr-%02d' % i in life for i in range(15))                   # every node at risk is there
    assert 'Also flagged:' in life                                         # the rest are named, never dropped silently


def test_cover_keeps_rank_order_and_the_limit():
    by = {'a': [_f('a', 'power', 'critical', .9)], 'b': [_f('b', 'power', 'warning', .8)],
          'c': [_f('c', 'storage', 'warning', .1)], 'd': [_f('d', 'power', 'warning', .7)]}
    rows, more = report_html.cover(['a', 'b', 'd', 'c'], by, [{'power'}, {'storage'}], 3)
    assert rows == ['a', 'b', 'c'] and more == ['d']
