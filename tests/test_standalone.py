"""Standalone use: CSV files from any system, readings pushed over HTTP, the web view."""
import csv
import json
import threading
import urllib.error
import urllib.request
from datetime import timedelta

import pytest
from conftest import NOW

from edge_intelligence import cli, detectors, engine, files
from edge_intelligence.config import Config

TOKEN, INGEST = 'r' * 40, 'i' * 40


def write_readings(path, minutes=5):
    """Two nodes, a reading every `minutes`: 'pump-3' gets under-voltage and heat in the last week."""
    with open(path, 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=['timestamp', 'node', 'online', 'temperature_c', 'under_voltage', 'throttled',
                                           'input_volts', 'disk_percent', 'reboot'])
        w.writeheader()
        t = NOW - timedelta(days=35)
        while t < NOW:
            recent = t >= NOW - timedelta(days=7)
            for node in ('pump-3', 'gate-1'):
                bad = node == 'pump-3' and recent
                w.writerow({'timestamp': t.isoformat() + 'Z', 'node': node, 'online': 1,
                            'temperature_c': 76 if bad and 12 <= t.hour < 16 else 52,
                            'under_voltage': 1 if bad and t.hour == 3 else 0, 'throttled': 1 if bad and t.hour == 13 else 0,
                            'input_volts': 4.7 if bad and t.hour == 3 else 5.1, 'disk_percent': 30, 'reboot': 0})
            t += timedelta(minutes=minutes)


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / 'data'
    d.mkdir()
    write_readings(d / 'readings.csv')
    with open(d / 'events.csv', 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['node', 'kind', 'start', 'end', 'min_input_volts'])
        for i in range(4):
            s = NOW - timedelta(days=5 - i, hours=21)
            w.writerow(['pump-3', 'under-voltage', s.isoformat(), (s + timedelta(minutes=20)).isoformat(), 4.6])
        w.writerow(['pump-3', 'nonsense', NOW.isoformat(), '', ''])          # ignored
    with open(d / 'faults.csv', 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['node', 'component', 'started_at'])
        w.writerow(['pump-3', 'power', NOW.isoformat()])
    return d


def test_csv_files_from_any_system_give_the_same_findings(folder, tmp_path):
    f = files.load(str(folder), now=NOW)
    assert sorted(n['name'] for n in f.nodes.values()) == ['gate-1', 'pump-3']
    rows = f.hourly[next(i for i, n in f.nodes.items() if n['name'] == 'pump-3')]
    assert rows[-1]['samples'] == 60 and len(rows) == 35 * 24
    found = detectors.detect(f, 7, 28)
    kinds = {x.kind for x in found if x.node_name == 'pump-3'}
    assert {'power', 'thermal', 'throttling'} <= kinds and not [x for x in found if x.node_name == 'gate-1']
    hot = next(x for x in found if x.kind == 'thermal' and x.node_name == 'pump-3')
    assert hot.evidence['hot_minutes_recent'] == 7 * 4 * 60                 # 4 hot hours a day, counted in minutes
    cfg = Config(data_dir=str(folder), out_dir=str(tmp_path / 'r'))
    rep = engine.run(cfg, now=NOW, narrate=False)
    assert rep['source'] == 'csv files' and rep['totals']['nodes_flagged'] == 1


def test_ingest_validates_and_appends(tmp_path):
    rows = files.validate([{'timestamp': 1700000000, 'node': 'pump 3;rm -rf', 'temperature_c': 61.5, 'online': True}])
    assert rows[0]['node'] == 'pump 3_rm -rf' and rows[0]['online'] == 1 and rows[0]['timestamp'].endswith('Z')
    for bad, word in (([], 'list'), ([{'node': 'a'}], 'timestamp'), ([{'timestamp': 1, 'node': ''}], 'node'),
                      ([{'timestamp': 1, 'node': 'a', 'temperature_c': 'hot'}], 'temperature_c'),
                      ([{'timestamp': 1, 'node': 'a', 'input_volts': float('nan')}], 'input_volts'),
                      ([{'timestamp': 1, 'node': 'a'}] * (files.MAX_BATCH + 1), 'list')):
        with pytest.raises(ValueError, match=word):
            files.validate(bad)
    assert files.append(str(tmp_path), rows) == 1 and files.append(str(tmp_path), rows) == 1
    lines = (tmp_path / 'readings.csv').read_text().splitlines()
    assert lines[0].startswith('timestamp,node') and len(lines) == 3


@pytest.fixture
def server(folder, tmp_path):
    cfg = Config(data_dir=str(folder), out_dir=str(tmp_path / 'r'), api_token=TOKEN, ingest_token=INGEST)
    engine.save(engine.run(cfg, now=NOW, narrate=False), cfg.out_dir)
    srv = cli.make_server(cfg, '127.0.0.1', 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, 'http://127.0.0.1:%d' % srv.server_address[1]
    srv.shutdown()


def call(url, token=None, data=None, ctype='application/json'):
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    if data is not None:
        headers['Content-Type'] = ctype
    req = urllib.request.Request(url, data=data, headers=headers, method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_the_web_view_is_served_with_a_strict_policy_and_no_data_without_the_token(server):
    _, base = server
    code, body, h = call(base + '/')
    assert code == 200 and b'edge-intelligence' in body and b'<script src="/app.js"' in body
    assert "script-src 'self'" in h['Content-Security-Policy'] and h['X-Frame-Options'] == 'DENY'
    code, body, _ = call(base + '/app.js')
    assert code == 200 and b'textContent' in body and b'innerHTML' not in body
    assert call(base + '/v1/report/latest')[0] == 401
    assert call(base + '/v1/report/latest', INGEST)[0] == 401                   # the ingest token cannot read
    code, body, _ = call(base + '/v1/report/latest', TOKEN)
    assert code == 200 and json.loads(body)['totals']['nodes'] == 2


def test_ingest_over_http_needs_its_own_token(server, folder):
    _, base = server
    one = json.dumps([{'timestamp': NOW.isoformat(), 'node': 'new-1', 'temperature_c': 50}]).encode()
    assert call(base + '/v1/ingest', None, one)[0] == 401
    assert call(base + '/v1/ingest', TOKEN, one)[0] == 401                       # the read token cannot write
    assert call(base + '/v1/ingest', INGEST, one, 'text/plain')[0] == 415
    assert call(base + '/v1/ingest', INGEST, b'[{"node": 1}]')[0] == 400
    code, body, _ = call(base + '/v1/ingest', INGEST, one)
    assert code == 200 and json.loads(body)['stored'] == 1
    assert 'new-1' in (folder / 'readings.csv').read_text()


def test_run_now_is_rate_limited(server):
    srv, base = server
    assert call(base + '/v1/run', None, b'')[0] == 401
    assert call(base + '/v1/run', TOKEN, b'')[0] == 202 and srv.wake.is_set()
    assert call(base + '/v1/run', TOKEN, b'')[0] == 429


def test_backtest_on_csv_files(folder, tmp_path):
    from edge_intelligence import evaluate
    cfg = Config(data_dir=str(folder), out_dir=str(tmp_path / 'r'))
    res = evaluate.backtest(cfg, days=400)
    assert res['faults_checked'] == 1 and res['hits'] == 1


def test_settings_from_the_web_view_are_checked_and_saved(server, tmp_path):
    srv, base = server
    path = tmp_path / 'config.toml'
    srv.cfg.config_path = str(path)
    code, body, _ = call(base + '/v1/config', TOKEN)
    cur = json.loads(body)
    assert code == 200 and cur['writable'] and 'p_alert' in cur['rules'] and 'peripherals' in cur['detectors']['all']
    assert call(base + '/v1/config', INGEST)[0] == 401
    change = {'rules': {'hot_minutes_warning': 120}, 'detectors': {'enabled': ['power', 'thermal']},
              'report': {'organisation': 'Example Utility'}, 'windows': {'recent_days': 14}}
    code, body, _ = call(base + '/v1/config', TOKEN, json.dumps(change).encode())
    assert code == 200 and json.loads(body)['saved']
    text = path.read_text()
    assert 'hot_minutes_warning = 120' in text and 'organisation = "Example Utility"' in text
    assert srv.cfg.rules['hot_minutes_warning'] == 120 and srv.cfg.detectors == ['power', 'thermal'] and srv.cfg.recent_days == 14
    for bad in ({'rules': {'nope': 1}}, {'detectors': {'enabled': ['x']}}, {'source': {'data_dir': '/'}},
                {'windows': {'recent_days': 900}}, {'kev': {'url': 'http://x'}}):
        assert call(base + '/v1/config', TOKEN, json.dumps(bad).encode())[0] == 400, bad
    assert 'hot_minutes_warning = 120' in path.read_text()                       # a refused change wrote nothing


def test_a_config_file_drives_the_pipeline_and_secrets_are_refused(tmp_path, monkeypatch):
    p = tmp_path / 'c.toml'
    p.write_text('[windows]\nrecent_days = 10\n[rules]\np_alert = 0.05\n[detectors]\nenabled = ["power"]\n'
                 '[ml]\nenabled = false\n[report]\norganisation = "Org"\n')
    monkeypatch.setenv('EI_CONFIG', str(p))
    c = Config.from_env()
    assert c.recent_days == 10 and c.rules == {'p_alert': 0.05} and c.detectors == ['power'] and not c.ml['enabled']
    for text, word in (('[source]\ndatabase_url = "mysql://u:p@h/db"\n', 'secret'), ('[rules]\nnope = 1\n', 'unknown rule'),
                       ('[detectors]\nenabled = ["x"]\n', 'unknown detector'), ('[rules]\np_alert = "high"\n', 'number')):
        p.write_text(text)
        with pytest.raises(SystemExit, match=word):
            Config.from_env()
