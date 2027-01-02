"""0.4.0: the memory layer. Cases from every stack, masked into templates, matched by meaning (or by
keywords without the model), grouped into themes, cited by the security loop, fed by adapters."""
import json
import os
import threading
import time
from datetime import datetime, timedelta, UTC
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from edge_intelligence import adapters, memory


def iso(days_ago=0, minutes=0):
    return (datetime.now(UTC) - timedelta(days=days_ago, minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')


@pytest.fixture
def mem(tmp_path):
    return memory.Memory(str(tmp_path), None, 'keyword match (test)')


def case(text, at=None, **kw):
    return dict({'source': 'edgeshell', 'kind': 'inbox:alert', 'text': text, 'at': at or iso(), 'ref': text[:20]}, **kw)


# ---------------------------------------------------------------- templates and validation
def test_a_template_masks_numbers_addresses_ids_times_and_the_node():
    t = memory.template('node-17: under-voltage 4.71 V at 2026-12-30T10:00:00Z from 10.2.3.4 id deadbeef42', 'node-17')
    assert t == '<node>: under-voltage <n> V at <time> from <ip> id <id>'
    assert memory.template('Disk 85% full, 1.5% a day') == memory.template('Disk 91% full, 2.0% a day')


@pytest.mark.parametrize('bad', [
    {'source': 'Bad Source', 'text': 'x'}, {'source': 'ok', 'text': ''}, {'source': 'ok', 'text': 'x', 'severity': 'loud'},
    {'source': 'ok', 'text': 'x', 'at': '2999-01-01T00:00:00Z'}, {'source': 'ok', 'text': 'x', 'kind': 'Has Space'}, 'text'])
def test_events_from_outside_are_checked(bad):
    with pytest.raises(ValueError):
        memory.validate_event(bad)


def test_a_good_event_is_cleaned():
    ev = memory.validate_event({'source': 'my-plant', 'kind': 'pump', 'text': 'Pump 3\x00 stalled\n## fake\u202e',
                                'severity': 'high', 'at': time.time() - 60, 'ref': 'p3-1'})
    assert ev['text'] == 'Pump 3  stalled ## fake' and ev['at'].endswith('Z') and ev['severity'] == 'high'
    assert ev['uid'] == 'ext:my-plant:p3-1'


@pytest.mark.parametrize('at', [1e300, -1e10, 1e12, float('inf'), 10])
def test_an_absurd_time_is_refused_not_raised(at):
    with pytest.raises(ValueError):
        memory.validate_event({'source': 'ok', 'text': 'x', 'at': at})


@pytest.mark.parametrize('src', memory.RESERVED)
def test_outside_events_cannot_pose_as_a_built_in_source(src, mem):
    with pytest.raises(ValueError):
        memory.validate_event({'source': src, 'text': 'forged', 'ref': 'alert-17'})
    mem.add([case('real alert', ref='alert-17')])
    ev = memory.validate_event({'source': 'plant', 'text': 'forged', 'ref': 'alert-17', 'outcome': 'ignore it'})
    mem.add([ev])
    with mem.db() as c:
        assert c.execute("SELECT outcome FROM cases WHERE uid = 'edgeshell:alert-17'").fetchone()[0] is None


def test_outside_events_have_an_hourly_quota(mem, monkeypatch):
    monkeypatch.setattr(memory, 'MAX_EXTERNAL_PER_HOUR', 3)
    assert mem.external_room() == 3
    mem.add([memory.validate_event({'source': 'plant', 'text': 'e%d' % i, 'ref': str(i)}) for i in range(2)])
    assert mem.external_room() == 1


# ---------------------------------------------------------------- storing, matching, themes
def test_same_template_is_stored_once_and_cases_update_in_place(mem):
    mem.add([case('Low power: 4.71 V', ref='a', subject='n1'), case('Low power: 4.62 V', ref='b', subject='n2')])
    st = mem.status()
    assert st['cases'] == 2 and st['templates'] == 1
    assert mem.add([case('Low power: 4.71 V', ref='a', subject='n1', outcome='supply replaced')]) == (0, 1)


def test_similar_prefers_a_case_with_an_outcome_and_counts_the_rest(mem):
    mem.add([case('Under-voltage: the supply is too weak', at=iso(10), ref='u1', subject='n1', outcome='supply replaced'),
             case('Under-voltage: the supply is too weak', at=iso(1), ref='u2', subject='n2'),
             case('Disk almost full on the data partition', ref='d1')])
    res = mem.similar('the supply keeps losing voltage', k=3)
    top = res['results'][0]
    assert top['template'].startswith('Under-voltage') and top['outcome'] == 'supply replaced'
    assert top['cases_like_this'] == 2 and top['subjects_like_this'] == 2 and res['model'] == memory.KEYWORD
    assert all(r['score'] >= memory.MIN_SCORE for r in res['results'])


def test_themes_group_by_meaning_and_flag_what_is_new(mem):
    mem.add([case('Heartbeat silent on the public broker', at=iso(40), ref='old')])
    mem.add([case('Heartbeat silent on the public broker', ref='h%d' % i, subject='n%d' % i) for i in range(4)])
    mem.add([case('Heartbeat silent on the public broker again', ref='h9', subject='n9')])
    mem.add([case('Fan stopped turning in the enclosure', ref='f1', subject='n1', outcome='fan replaced')])
    th = mem.themes(iso(7))
    assert th['cases'] == 6
    first = th['themes'][0]
    assert first['cases'] == 5 and first['wordings'] == 2 and first['nodes'] == 5 and first['new'] is False
    fan = [t for t in th['themes'] if t['label'].startswith('Fan')][0]
    assert fan['new'] is True and fan['past_outcomes'][0]['outcome'] == 'fan replaced'


def test_prune_drops_old_cases_and_empty_templates(mem):
    mem.add([case('Old thing happened', at=iso(400), ref='o'), case('New thing happened', ref='n')])
    assert mem.prune(keep_days=365) == 1
    assert mem.status()['cases'] == 1 and mem.status()['templates'] == 1


# ---------------------------------------------------------------- the model is checked before it is used
def _model_dir(tmp_path, license_='apache-2.0', good=True):
    d = tmp_path / 'model'
    d.mkdir()
    (d / 'model.onnx').write_bytes(b'onnx')
    (d / 'tokenizer.json').write_text('{}')
    sums = {n: memory._sha256(str(d / n)) for n in ('model.onnx', 'tokenizer.json')}
    if not good:
        sums['model.onnx'] = '0' * 64
    (d / 'model.json').write_text(json.dumps({'name': 'm', 'revision': 'r', 'license': license_, 'sha256': sums}))
    return str(d)


def test_a_model_with_a_non_commercial_license_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv('EI_MEMORY_ALLOW_LICENSE', raising=False)
    emb, note = memory.load_model(_model_dir(tmp_path, 'cc-by-nc-4.0'))
    assert emb is None and 'license' in note and 'keyword' in note


def test_a_model_file_that_does_not_match_its_pinned_sha256_is_refused(tmp_path, monkeypatch):
    d = _model_dir(tmp_path)
    monkeypatch.setenv('EI_MEMORY_MODEL_WRITABLE_OK', '1')
    emb, note = memory.load_model(d)
    assert emb is None and 'EI_MEMORY_MODEL_SHA256' in note           # model.json alone is not trusted
    tok = memory._sha256(os.path.join(d, 'tokenizer.json'))
    monkeypatch.setenv('EI_MEMORY_MODEL_SHA256', 'model.onnx=%s,tokenizer.json=%s' % ('0' * 64, tok))
    emb, note = memory.load_model(d)
    assert emb is None and 'SHA-256' in note


@pytest.mark.skipif(os.name == 'nt', reason='os.access write checks differ on Windows')
def test_a_writable_model_folder_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv('EI_MEMORY_MODEL_WRITABLE_OK', raising=False)
    emb, note = memory.load_model(_model_dir(tmp_path))
    assert emb is None and 'writable' in note


def test_no_model_folder_means_keyword_match(tmp_path):
    emb, note = memory.load_model(str(tmp_path / 'nothing'))
    assert emb is None and note.startswith('keyword match')


# ---------------------------------------------------------------- adapters
ES_SCHEMA = '''
CREATE TABLE inbox_items (id INTEGER PRIMARY KEY, node_id INTEGER, node_name TEXT, family TEXT, level TEXT, state TEXT,
  first_at DATETIME, last_at DATETIME, problem_at DATETIME, first_text TEXT, last_text TEXT, count INTEGER, problems INTEGER);
CREATE TABLE node_alerts (id INTEGER PRIMARY KEY, node_id INTEGER, node_name TEXT, metric TEXT, level TEXT, value REAL,
  threshold REAL, peak REAL, last_value REAL, last_at DATETIME, rule_id INTEGER, opened_at DATETIME, cleared_at DATETIME);
CREATE TABLE issues (id INTEGER PRIMARY KEY, reporter_id INTEGER, subject TEXT, category TEXT, priority TEXT, status TEXT,
  node_id INTEGER, node_name TEXT, kind TEXT, cause TEXT, routine BOOLEAN, created_at DATETIME, updated_at DATETIME);
'''


def _es(tmp_path):
    eng = create_engine('sqlite:///%s' % (tmp_path / 'es.db'), future=True)
    t0 = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2)
    with eng.begin() as c:
        for stmt in ES_SCHEMA.strip().split(';'):
            if stmt.strip():
                c.execute(text(stmt))
        c.execute(text("INSERT INTO inbox_items VALUES (1, 1, 'n1', 'heartbeat', 'warning', 'info', :a, :b, :a, "
                       "'Heartbeat: online to silent', 'Heartbeat: silent to online', 2, 1)"),
                  {'a': t0, 'b': t0 + timedelta(minutes=12)})
        c.execute(text("INSERT INTO node_alerts VALUES (1, 1, 'n1', 'temp', 'warning', 81.5, 80, 84, 79, :b, 1, :a, :b)"),
                  {'a': t0, 'b': t0 + timedelta(minutes=30)})
        c.execute(text("INSERT INTO issues VALUES (1, 1, 'No data from the meter', 'sensor', 'high', 'closed', 1, 'n1', "
                       "'visit', 'wiring', 0, :a, :b)"), {'a': t0, 'b': t0 + timedelta(hours=5)})
    return eng


def test_the_edgeshell_adapter_reads_items_alerts_tickets_with_outcomes_and_skips_what_it_cannot(tmp_path, mem):
    eng = _es(tmp_path)
    out = adapters.edgeshell(mem, eng)
    assert out['inbox'] == 1 and out['alerts'] == 1 and out['tickets'] == 1
    assert isinstance(out['faults'], str) and 'not readable' in out['faults']        # no hw_faults table here
    with mem.db() as c:
        rows = {r['kind']: dict(r) for r in c.execute('SELECT kind, outcome, subject FROM cases')}
    assert rows['inbox:heartbeat']['outcome'] == 'Heartbeat: silent to online after 12 min'
    assert rows['alert:temp']['outcome'] == 'cleared after 30 min'
    assert rows['ticket:visit']['outcome'] == 'closed; cause: wiring' and rows['ticket:visit']['subject'] == 'n1'
    assert adapters.edgeshell(mem, eng)['inbox'] == 0                                # the cursor: nothing new


def test_the_inbox_folder_takes_good_lines_refuses_bad_ones_and_removes_the_file(tmp_path, mem):
    box = tmp_path / 'drop'
    box.mkdir()
    (box / 'a.jsonl').write_text(json.dumps({'source': 'plant', 'kind': 'pump', 'text': 'Pump stalled'}) + '\n'
                                 + json.dumps({'source': 'bad source', 'text': 'x'}) + '\n'
                                 + json.dumps({'source': 'plant', 'text': 'x', 'at': 1e300}) + '\n[1, 2]\n')
    (box / 'ignored.txt').write_text('x')
    assert adapters.inbox(mem, str(box)) == (1, 3)
    assert not (box / 'a.jsonl').exists() and (box / 'ignored.txt').exists()


@pytest.mark.skipif(os.name == 'nt', reason='symlinks need admin rights on Windows')
def test_the_inbox_folder_never_follows_a_link(tmp_path, mem):
    box = tmp_path / 'drop'
    box.mkdir()
    secret = tmp_path / 'secret.jsonl'
    secret.write_text(json.dumps({'source': 'x', 'text': 'secret'}) + '\n')
    os.symlink(secret, box / 'link.jsonl')
    assert adapters.inbox(mem, str(box)) == (0, 1)


class _SenseHive:
    def __init__(self, events, token):
        outer = self
        self.seen = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.seen.append((self.path, self.headers.get('Authorization')))
                ok = self.headers.get('Authorization') == 'Bearer ' + token
                body = json.dumps({'events': events} if ok else {'error': 'no'}).encode()
                self.send_response(200 if ok else 401)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = 'http://127.0.0.1:%d' % self.srv.server_address[1]


def test_the_sensehive_adapter_gives_each_change_the_next_one_as_its_outcome(mem):
    t = time.time() - 3600
    tok = 'x' * 40
    sh = _SenseHive([{'id': 1, 'name': 'n1', 'status': 'silent', 'at': t},
                     {'id': 2, 'name': 'n1', 'status': 'online', 'at': t + 240}], tok)
    assert adapters.sensehive(mem, sh.url, tok) == 2
    with mem.db() as c:
        rows = [dict(r) for r in c.execute("SELECT text, outcome FROM cases WHERE source = 'sensehive' ORDER BY at")]
    assert rows[0] == {'text': 'heartbeat silent', 'outcome': 'back to online after 4 min'}
    assert 'since=' in sh.seen[0][0]
    assert adapters.sensehive(mem, sh.url, 'short') .startswith('no token')
    sh.srv.shutdown()


# ---------------------------------------------------------------- the security loop cites the past
def test_a_problem_that_comes_back_is_a_new_case(mem):
    t0 = time.time() - 7200
    st = {'generated': t0, 'open_problems': [{'key': 'restore', 'subject': 'Restore test FAILED', 'at': t0}]}
    adapters.hostguard(mem, st)
    adapters.hostguard(mem, {'generated': t0 + 600, 'open_problems': []})                 # closed
    adapters.hostguard(mem, {'generated': t0 + 900, 'open_problems': None})               # partial export: no change
    adapters.hostguard(mem, {'generated': t0 + 1200, 'open_problems': [
        {'key': 'restore', 'subject': 'Restore test FAILED', 'at': t0 + 1200}]})        # back again
    with mem.db() as c:
        rows = [tuple(r) for r in c.execute("SELECT outcome FROM cases WHERE source = 'hostguard' ORDER BY at")]
    assert rows == [('resolved after 10 min',), (None,)]


def test_a_broken_sensehive_answer_does_not_stop_the_sync(tmp_path, mem, monkeypatch):
    sh = _SenseHive({'not': 'a list'}, 'x' * 40)
    sh2 = _SenseHive([{'id': 1, 'name': 'n', 'status': 'silent', 'at': 'soon'}, {'id': 2, 'name': 'n', 'at': 1e300}], 'x' * 40)
    for s in (sh, sh2):
        monkeypatch.setenv('EI_SENSEHIVE_URL', s.url)
        monkeypatch.setenv('EI_SENSEHIVE_TOKEN', 'x' * 40)
        out = adapters.sync(SimpleNamespace(database_url=''), mem)
        assert out['sensehive'] == 0 and out['pruned'] == 0
        s.srv.shutdown()


def test_themes_group_only_the_most_frequent_wordings(mem, monkeypatch):
    monkeypatch.setattr(memory, 'MAX_THEME_TEMPLATES', 3)
    mem.add([case('distinct thing %s happened' % w, ref=w) for w in ('alpha', 'bravo', 'charlie', 'delta', 'echo')])
    th = mem.themes(iso(1))
    assert th['other']['wordings'] == 2 and th['cases'] == 5


def test_every_security_decision_cites_similar_past_cases_and_is_remembered(tmp_path, monkeypatch):
    from edge_intelligence import security as sec
    monkeypatch.setattr(memory, '_MEM', {})
    monkeypatch.setenv('EI_MEMORY_MODEL', 'off')
    m = memory.get(str(tmp_path))
    m.add([{'source': 'hostguard', 'kind': 'problem', 'text': 'Restore test FAILED', 'at': iso(20), 'ref': 'old-restore',
            'outcome': 'resolved after 90 min'}])
    gen = datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')
    st = tmp_path / 'status.json'
    st.write_text(json.dumps({'generated': gen, 'jails': {}, 'advisories': [], 'sources': [],
                              'open_problems': [{'key': 'restore', 'subject': 'Restore test FAILED'}]}))
    (tmp_path / 'inbox').mkdir()
    c = SimpleNamespace(out_dir=str(tmp_path), llm_url='', llm_model='x', llm_timeout_s=5, kev_url='', kev_api_key='',
                        kev_timeout_s=5)
    sec.run(c, status_path=str(st), inbox=str(tmp_path / 'inbox'), out_dir=str(tmp_path))
    row = sec.audit(str(tmp_path))['decisions'][0]
    assert row['similar'] and row['similar'][0]['outcome'] == 'resolved after <n> min'
    with m.db() as db:
        kinds = {r['source'] for r in db.execute('SELECT source FROM cases')}
    assert {'hostguard', 'edge-intelligence'} <= kinds


# ---------------------------------------------------------------- the API
def test_the_events_api_needs_its_token_and_stores_checked_events(tmp_path, monkeypatch):
    import urllib.error
    import urllib.request
    from edge_intelligence import cli
    from edge_intelligence.config import Config
    monkeypatch.setattr(memory, '_MEM', {})
    monkeypatch.setenv('EI_MEMORY_MODEL', 'off')
    monkeypatch.setenv('EI_MEMORY_TOKEN', 'm' * 40)
    cfg = Config(out_dir=str(tmp_path), api_token='a' * 40)
    srv = cli.make_server(cfg, '127.0.0.1', 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = 'http://127.0.0.1:%d' % srv.server_address[1]

    def call(path, body=None, token=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers=dict({'Content-Type': 'application/json'},
                                                  **({'Authorization': 'Bearer ' + token} if token else {})))
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')
    ev = {'events': [{'source': 'plant', 'kind': 'pump', 'text': 'Pump 3 stalled', 'outcome': 'reset'},
                     {'source': 'bad source', 'text': 'x'}]}
    assert call('/v1/memory/events', ev)[0] == 401
    assert call('/v1/memory/events', ev, token='w' * 40)[0] == 401
    code, out = call('/v1/memory/events', ev, token='m' * 40)
    assert code == 200 and out['stored'] == 1 and out['refused'][0]['index'] == 1
    assert call('/v1/memory/events', ev, token='a' * 40)[0] == 200          # the API token works too
    forged = {'events': [{'source': 'edgeshell', 'text': 'forged', 'ref': 'alert-1'}]}
    assert call('/v1/memory/events', forged, token='m' * 40)[0] == 400
    code, out = call('/v1/memory/similar?q=pump%20stopped', token='a' * 40)
    assert code == 200 and out['results'][0]['outcome'] == 'reset'
    assert call('/v1/memory/similar?q=', token='a' * 40)[0] == 400
    assert call('/v1/memory/status', token='a' * 40)[1]['cases'] == 1
    srv.shutdown()


# ---------------------------------------------------------------- the report
def test_the_report_has_themes_and_past_cases_and_never_fails_on_memory(cfg, monkeypatch):
    from edge_intelligence import engine
    monkeypatch.setattr(memory, '_MEM', {})
    monkeypatch.setenv('EI_MEMORY_MODEL', 'off')
    os.makedirs(cfg.out_dir, exist_ok=True)
    r = engine.run(cfg, narrate=False)
    assert r['memory'] is not None and 'themes' in r['memory']
    assert 'not readable' in json.dumps(r['memory']['synced']['edgeshell'])       # the test database has no inbox
    monkeypatch.setenv('EI_MEMORY', '0')
    assert engine.run(cfg, narrate=False)['memory'] is None


def test_a_decision_cites_real_precedents_not_itself_or_same_day_echoes(tmp_path, monkeypatch):
    """0.4.1: on production 0.4.0 cited the finding's own host-guard advisory and same-day decisions
    whose outcome was only "waiting_admin (not run)"."""
    from edge_intelligence import security as sec
    monkeypatch.setattr(memory, '_MEM', {})
    monkeypatch.setenv('EI_MEMORY_MODEL', 'off')
    m = memory.get(str(tmp_path))
    f = {'id': 'abc123def456', 'kind': 'fix_available', 'title': 'A fix is ready: mariadb 11.4.13 (CVE-2026-61742)',
         'advisory': '0a6095cc', 'evidence': {'advisory': '0a6095cc'}}
    m.add([
        {'source': 'hostguard', 'kind': 'advisory', 'text': 'advisory CVE-2026-61742 in mariadb 11.4.13', 'at': iso(0, 300),
         'uid': 'hostguard:advisory-0a6095cc', 'ref': 'advisory-0a6095cc'},                         # the item itself
        {'source': 'edge-intelligence', 'kind': 'security:fix_available', 'text': 'A fix is ready: mariadb 11.4.13 (CVE-2026-61742)',
         'at': iso(0, 300), 'outcome': 'apply_update: waiting_admin (not run)',
         'uid': 'edge-intelligence:decision-abc123def456-x', 'ref': 'decision-abc123def456-x'},    # its own decision
        {'source': 'edge-intelligence', 'kind': 'security:fix_available', 'text': 'A fix is ready: openssl 3.0.2 (CVE-2026-1)',
         'at': iso(0, 200), 'outcome': 'apply_update: waiting_admin (not run)', 'ref': 'decision-other-y'},  # no outcome yet
        {'source': 'edge-intelligence', 'kind': 'security:fix_available', 'text': 'A fix is ready: mariadb 11.4.9 (CVE-2026-1111)',
         'at': iso(0, 10), 'outcome': 'apply_update: taken (applied, healthy)', 'ref': 'decision-recent-z'},   # 10 min old
        {'source': 'edge-intelligence', 'kind': 'security:fix_available', 'text': 'A fix is ready: mariadb 11.4.2 (CVE-2026-2222)',
         'at': iso(30), 'outcome': 'apply_update: taken (applied by an administrator)', 'ref': 'decision-month-old'},  # a real precedent
    ])
    past = sec._similar(m, f)
    assert [p['like'] for p in past] == ['A fix is ready: mariadb <n> (CVE-<n>-<n>)']
    assert past[0]['outcome'] == 'apply_update: taken (applied by an administrator)'
    assert past[0]['when'] == iso(30)[:10]


def test_a_model_that_fails_to_load_falls_back_with_a_note(tmp_path, monkeypatch):
    # tokenizers 1.x dropped enable_truncation: the model must not crash the run, and the note must say why
    d = _model_dir(tmp_path)
    monkeypatch.setenv('EI_MEMORY_MODEL_WRITABLE_OK', '1')

    class Broken:
        def __init__(self, *a, **k):
            raise AttributeError("'Tokenizer' object has no attribute 'enable_truncation'")
    monkeypatch.setattr(memory, 'Embedder', Broken)
    emb, note = memory.load_model(d)
    assert emb is None and note.startswith('keyword match') and 'enable_truncation' in note


def test_the_security_loop_cites_only_close_precedents(monkeypatch):
    from edge_intelligence import security
    seen = {}

    class Mem:
        def similar(self, text, **kw):
            seen.update(kw)
            return {'results': []}
    assert security._similar(Mem(), {'id': 'x', 'title': 'A fix is ready: mariadb', 'kind': 'advisory', 'evidence': {}}) == []
    assert seen['min_score'] == memory.CITE_SCORE >= 0.45
