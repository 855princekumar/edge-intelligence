"""0.2.0: a report for a chosen period, started by hand (POST /v1/runs), run in the background, kept to open again."""
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import pytest
from test_standalone import folder  # noqa: F401  (fixture)

from edge_intelligence import cli, runs
from edge_intelligence.config import Config

TOKEN = 'r' * 40


def call(base, path, data=None, token=TOKEN):
    req = urllib.request.Request(base + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
                                 method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@pytest.fixture
def server(folder, tmp_path):  # noqa: F811
    cfg = Config(data_dir=str(folder), out_dir=str(tmp_path / 'out'), api_token=TOKEN)
    srv = cli.make_server(cfg, '127.0.0.1', 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, 'http://127.0.0.1:%d' % srv.server_address[1]
    srv.shutdown()


def wait(base, rid):
    for _ in range(300):
        st = json.loads(call(base, '/v1/runs/' + rid)[1])
        if st['state'] in ('done', 'failed'):
            return st
        time.sleep(0.1)
    raise AssertionError('the run never finished')


def test_the_dates_are_checked():
    now = datetime(2026, 12, 15, 10, 30)
    since, until, days = runs.parse('2026-12-01', '2026-12-07', now)
    assert (since, until, days) == (datetime(2026, 12, 1), datetime(2026, 12, 8), 7)
    assert runs.parse('2026-12-14', '2026-12-31', now)[1] == datetime(2026, 12, 15, 11)      # never past this hour
    for frm, to, word in (('2026-12-07', '2026-12-01', 'before'), ('yesterday', '2026-12-01', 'YYYY-MM-DD'),
                          ('2025-01-01', '2026-12-01', 'at most'), ('2027-01-01', '2027-01-02', 'before')):
        with pytest.raises(ValueError, match=word):
            runs.parse(frm, to, now)


def test_a_chosen_period_runs_in_the_background_and_is_kept(server):
    srv, base = server
    code, body = call(base, '/v1/runs', {'from': '2026-11-24', 'to': '2026-11-30', 'by': 'admin', 'narrate': False})
    assert code == 202
    st = json.loads(body)
    assert st['from'] == '2026-11-24' and st['to'] == '2026-11-30' and st['days'] == 7 and st['by'] == 'admin'
    done = wait(base, st['id'])
    assert done['state'] == 'done' and done['totals']['nodes'] == 2 and done['totals']['nodes_flagged'] == 1
    rep = json.loads(call(base, '/v1/runs/%s/report.json' % st['id'])[1])
    assert rep['requested']['run'] == st['id'] and rep['period']['recent_days'] == 7
    assert rep['period']['to'].startswith('2026-12-01')
    code, html = call(base, '/v1/runs/%s/report.html' % st['id'])
    assert code == 200 and b'Fleet Intelligence Report' in html
    assert [r['id'] for r in json.loads(call(base, '/v1/runs')[1])['runs']] == [st['id']]
    # the scheduled report is untouched
    assert call(base, '/v1/report/latest')[0] == 404
    # a longer period, compared with the same baseline length before it
    st2 = json.loads(call(base, '/v1/runs', {'from': '2026-11-17', 'to': '2026-11-30', 'narrate': False})[1])
    assert wait(base, st2['id'])['state'] == 'done'
    assert json.loads(call(base, '/v1/runs/%s/report.json' % st2['id'])[1])['period']['recent_days'] == 14


def test_one_at_a_time_and_the_api_refuses_what_is_wrong(server):
    srv, base = server
    assert call(base, '/v1/runs', {'from': '2026-11-24', 'to': '2026-11-30'}, token='x' * 40)[0] == 401
    assert call(base, '/v1/runs', token='x' * 40)[0] == 401
    assert call(base, '/v1/runs', {'from': '30-11-2026', 'to': '2026-11-30'})[0] == 400
    assert call(base, '/v1/runs/../../etc')[0] == 404
    assert call(base, '/v1/runs/0123456789ab')[0] == 404
    assert call(base, '/v1/runs/0123456789ab/report.exe')[0] == 404
    srv.run_lock.acquire()                                     # a scheduled run is busy
    try:
        st = json.loads(call(base, '/v1/runs', {'from': '2026-11-24', 'to': '2026-11-30', 'narrate': False})[1])
        code, body = call(base, '/v1/runs', {'from': '2026-11-24', 'to': '2026-11-30'})
        assert code == 409 and json.loads(body)['run'] == st['id']
        time.sleep(0.3)
        assert json.loads(call(base, '/v1/runs/' + st['id'])[1])['state'] == 'queued'
        assert call(base, '/v1/runs/%s/report.pdf' % st['id'])[0] == 404               # not ready
    finally:
        srv.run_lock.release()
    assert wait(base, st['id'])['state'] == 'done'


def test_a_restart_marks_an_unfinished_run_and_old_runs_are_pruned(tmp_path):
    cfg = Config(out_dir=str(tmp_path))
    r = runs.Runs(cfg)
    r._write('aaaaaaaaaaaa', {'id': 'aaaaaaaaaaaa', 'state': 'running', 'created_at': '2026-12-01T00:00:00Z'})
    for i in range(runs.KEEP + 3):
        rid = '%012x' % (i + 1)
        r._write(rid, {'id': rid, 'state': 'done', 'created_at': '2026-12-02T00:00:%02dZ' % i})
    r2 = runs.Runs(cfg)
    assert r2.get('aaaaaaaaaaaa')['state'] == 'failed'
    r2.prune()
    left = r2.list()
    assert len(left) == runs.KEEP and left[0]['id'] == '%012x' % (runs.KEEP + 3)
