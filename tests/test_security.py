"""0.3.0: the security loop. host-guard reports, the rules find, the language model recommends
within each finding's own list, Kev decides under a fixed policy, every decision is logged."""
import json
import os
import time
from datetime import datetime, UTC
from types import SimpleNamespace

import pytest

from edge_intelligence import security as sec


def cfg(tmp_path, **kw):
    return SimpleNamespace(out_dir=str(tmp_path), llm_url=kw.get('llm', ''), llm_model='local', llm_timeout_s=30,
                           kev_url=kw.get('kev', ''), kev_api_key='', kev_timeout_s=30)


def status(tmp_path, age_s=60, **extra):
    gen = datetime.fromtimestamp(time.time() - age_s, UTC).strftime('%Y-%m-%d %H:%M:%S')
    data = dict({'site': 'test', 'generated': gen, 'jails': {}, 'advisories': [], 'open_problems': [], 'sources': []}, **extra)
    p = tmp_path / 'status.json'
    p.write_text(json.dumps(data))
    return str(p)


def go(tmp_path, c=None, **extra):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(exist_ok=True)
    s = sec.run(c or cfg(tmp_path), status_path=status(tmp_path, **extra), inbox=str(inbox), out_dir=str(tmp_path))
    return s, sec.audit(str(tmp_path)), sorted(inbox.glob('*.json'))


REPEAT = {'sshd': {'ips': ['1.2.3.4', '10.0.0.5', '100.64.1.2']}, 'nginx-limit-req': {'ips': ['1.2.3.4']}}


# ---------------------------------------------------------------- the source is checked first

def test_a_missing_link_odd_or_stale_source_is_not_believed(tmp_path):
    c = cfg(tmp_path)
    assert sec.run(c, status_path=str(tmp_path / 'none.json'), inbox='', out_dir=str(tmp_path))['problem']
    (tmp_path / 'bad.json').write_text('not json')
    assert 'not JSON' in sec.run(c, status_path=str(tmp_path / 'bad.json'), inbox='', out_dir=str(tmp_path))['problem']
    (tmp_path / 'other.json').write_text(json.dumps({'hello': 1}))
    assert 'not host-guard' in sec.run(c, status_path=str(tmp_path / 'other.json'), inbox='', out_dir=str(tmp_path))['problem']
    if hasattr(os, 'symlink') and os.name != 'nt':
        os.symlink(status(tmp_path), tmp_path / 'link.json')
        assert sec.run(c, status_path=str(tmp_path / 'link.json'), inbox='', out_dir=str(tmp_path))['problem']
    s, a, _ = go(tmp_path, age_s=3 * 3600)
    assert any(f['kind'] == 'stale_export' for f in a['findings'])


# ---------------------------------------------------------------- rules, policy, actions

def test_a_repeat_offender_waits_for_an_admin_without_kev(tmp_path):
    s, a, sent = go(tmp_path, jails=REPEAT)
    f = [x for x in a['findings'] if x['kind'] == 'repeat_offender']
    assert [x['address'] for x in f] == ['1.2.3.4']                     # private and tailnet addresses: never
    d = a['decisions'][0]
    assert d['recommendation']['action'] == 'ban_address' and d['recommendation']['by'] == 'rules'
    assert d['verdict'] == 'waiting_admin' and 'Kev is not available' in d['reason'] and not sent
    assert d['finding']['evidence'] == {'address': '1.2.3.4', 'jails': ['nginx-limit-req', 'sshd'], 'jail_count': 2,
                                        'runs_banned_last_day': 0}


def test_kev_agreeing_bans_and_disagreeing_does_not(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, 'kev_says', lambda c, f, action: 0.82)
    s, a, sent = go(tmp_path, cfg(tmp_path, kev='http://kev:8009'), jails=REPEAT)
    assert a['decisions'][0]['verdict'] == 'taken' and a['decisions'][0]['kev'] == 0.82
    body = json.loads(sent[0].read_text())
    assert body['action'] == 'ban' and body['ip'] == '1.2.3.4' and set(body) == {'id', 'action', 'reason', 'at', 'ip'}
    other = tmp_path / 'b'
    other.mkdir()
    monkeypatch.setattr(sec, 'kev_says', lambda c, f, action: 0.31)
    s, a, sent = go(other, cfg(other, kev='http://kev:8009'), jails=REPEAT)
    assert a['decisions'][0]['verdict'] == 'waiting_admin' and not sent


def test_alerts_are_always_taken_and_updates_never(tmp_path):
    adv = [{'id': 'a1b2c3d4', 'tier': 'P1', 'status': 'open', 'name': 'openssl', 'vuln': 'CVE-2026-0001', 'fixable': True},
           {'id': 'e5f6a7b8', 'tier': 'P2', 'status': 'open', 'name': 'libfoo', 'vuln': 'CVE-2026-0002', 'fixable': False}]
    s, a, sent = go(tmp_path, advisories=adv, mails=[{'subject': '[P2 High] Advisory | x | libfoo: CVE-2026-0002'}])
    by = {d['finding']['kind']: d for d in a['decisions']}
    assert by['fix_available']['recommendation']['action'] == 'apply_update'
    assert by['fix_available']['verdict'] == 'waiting_admin' and 'only an administrator' in by['fix_available']['reason']
    assert by['no_fix_yet']['verdict'] == 'taken'
    assert by['no_fix_yet']['result'].startswith('recorded only')       # host-guard mailed it already (0.4.0)
    assert sent == []


def test_an_alert_host_guard_did_not_mail_is_sent(tmp_path):
    adv = [{'id': 'e5f6a7b8', 'tier': 'Critical', 'status': 'open', 'name': 'libfoo', 'vuln': 'CVE-2026-0002', 'fixable': False}]
    s, a, sent = go(tmp_path, advisories=adv, mails=[{'subject': 'Daily report: 3 open problem(s)'}])
    assert [json.loads(p.read_text())['action'] for p in sent] == ['alert']


def test_the_language_model_cannot_turn_an_admin_action_into_an_alert(tmp_path, monkeypatch):
    adv = [{'id': 'a1b2c3d4', 'tier': 'Critical', 'status': 'open', 'name': 'openssl', 'vuln': 'CVE-2026-0001', 'fixable': True}]
    monkeypatch.setattr(sec, 'recommend', lambda cfg, f, past=None: ('raise_alert', 'just tell them', 'language model'))
    s, a, sent = go(tmp_path, advisories=adv)
    d = a['decisions'][0]
    assert d['recommendation']['action'] == 'apply_update' and d['verdict'] == 'waiting_admin'


@pytest.mark.parametrize('gen', [time.time() + 3600, 1e13, float('inf')])
def test_a_future_or_odd_export_time_is_not_believed(tmp_path, gen):
    p = tmp_path / 'status.json'
    p.write_text(json.dumps({'generated': gen if gen != float('inf') else 'Infinity', 'gui': {'jails': ['x']}}))
    st, problem = sec.read_status(str(p))
    assert st is None and problem


def test_an_alert_host_guard_cannot_send_itself_is_sent(tmp_path):
    s, a, sent = go(tmp_path, age_s=3 * 3600)                            # host-guard stopped exporting
    assert a['decisions'][0]['finding']['kind'] == 'stale_export'
    assert [json.loads(p.read_text())['action'] for p in sent] == ['alert']


def test_a_due_fix_on_failing_sources_is_held_only_with_kev(tmp_path, monkeypatch):
    adv = [{'id': 'a1b2c3d4', 'tier': 'P1', 'status': 'open', 'name': 'openssl', 'vuln': 'CVE-2026-0001', 'fixable': True,
            'due': '2026-12-25T03:30:00Z'}]
    monkeypatch.setattr(sec, 'kev_says', lambda c, f, action: 0.9)
    s, a, sent = go(tmp_path, cfg(tmp_path, kev='http://kev'), advisories=adv, sources=[{'id': 'debian-dsa', 'failing': True}])
    d = a['decisions'][0]
    assert d['finding']['kind'] == 'unverified_fix' and d['verdict'] == 'taken'
    assert json.loads(sent[0].read_text()) | {'id': None, 'at': None} == {
        'id': None, 'at': None, 'action': 'hold', 'target': 'a1b2c3d4', 'reason': d['finding']['title']}


def test_bans_are_not_counted_as_problems_and_backups_are(tmp_path):
    probs = [{'key': 'ban-sshd-1', 'subject': 'Blocked 1 address(es)'}, {'key': 'backup', 'subject': 'Backup failed'}]
    s, a, _ = go(tmp_path, open_problems=probs)
    kinds = [(d['finding']['title'], d['recommendation']['action']) for d in a['decisions']]
    assert kinds == [('Backup failed', 'check_backups')]


def test_one_decision_a_day_per_finding(tmp_path):
    go(tmp_path, jails=REPEAT)
    s, a, _ = go(tmp_path, jails=REPEAT)
    assert len([d for d in a['decisions'] if d['finding']['kind'] == 'repeat_offender']) == 1


def test_an_address_seen_banned_run_after_run_becomes_a_repeat_offender(tmp_path):
    one = {'sshd': {'ips': ['5.6.7.8']}}
    for _ in range(sec.REPEAT_RUNS):
        s, a, _ = go(tmp_path, jails=one)
        assert not any(f['kind'] == 'repeat_offender' for f in a['findings'])
    s, a, _ = go(tmp_path, jails=one)
    assert [f['address'] for f in a['findings'] if f['kind'] == 'repeat_offender'] == ['5.6.7.8']


# ---------------------------------------------------------------- the language model stays inside the rules

@pytest.mark.parametrize('answer,by', [
    ({'action': 'ban_address', 'why': 'Banned in 2 jails: ban it.'}, 'language model'),
    ({'action': 'reboot_server', 'why': 'Reboot.'}, 'rules (the language model picked an action not allowed here)'),
    ({'action': 'ban_address', 'why': 'It attacked 500 times.'}, 'rules (the language model used numbers not in the evidence)'),
])
def test_the_language_model_only_picks_from_the_list_with_the_evidence_numbers(tmp_path, monkeypatch, answer, by):
    import io
    import urllib.request

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    body = json.dumps({'choices': [{'message': {'content': json.dumps(answer)}}]}).encode()
    monkeypatch.setattr(urllib.request, 'urlopen', lambda req, timeout=None: Resp(body))
    s, a, _ = go(tmp_path, cfg(tmp_path, llm='http://llm:8080'), jails=REPEAT)
    d = [x for x in a['decisions'] if x['finding']['kind'] == 'repeat_offender'][0]
    assert d['recommendation']['by'] == by and d['recommendation']['action'] == 'ban_address'


def test_the_policy_is_fixed():
    assert sec.decide('raise_alert', None)[0] == 'taken'
    assert sec.decide('ban_address', None)[0] == 'waiting_admin'
    assert sec.decide('hold_update', 0.6)[0] == 'taken' and sec.decide('hold_update', 0.59)[0] == 'waiting_admin'
    for admin in ('apply_update', 'check_backups', 'review_settings', 'anything_else'):
        assert sec.decide(admin, 1.0)[0] == 'waiting_admin'


# ---------------------------------------------------------------- 0.4.0: host-guard's real export
def test_the_real_export_shape_is_read(tmp_path):
    """host-guard writes "generated" as epoch seconds, keeps the bans under gui.jails, and names tiers
    Critical, Moderate and Low. 0.3.0 refused this shape ("status time is not readable") and decided nothing."""
    data = {'site': 'test', 'generated': time.time() - 30, 'advisories': [
                {'id': '0a6095cc', 'name': 'nginx', 'vuln': 'CVE-2026-1', 'tier': 'Critical', 'status': 'open',
                 'fixable': True, 'due': None, 'held_by': '', 'where': 'container'},
                {'id': '1b2c3d4e', 'name': 'curl', 'vuln': 'CVE-2026-2', 'tier': 'Moderate', 'status': 'open',
                 'fixable': True, 'due': None, 'held_by': '', 'where': 'host'}],
            'open_problems': [{'key': 'backup-stale', 'subject': 'Backups are old', 'at': time.time() - 600}],
            'sources': [{'id': 'nvd', 'failing': False}], 'reboot_needed': False, 'bans': None,
            'gui': {'jails': {'sshd': {'now': 1, 'total': 3, 'ips': ['1.2.3.4']},
                              'recidive': {'now': 1, 'total': 1, 'ips': ['1.2.3.4']}}}}
    p = tmp_path / 'status.json'
    p.write_text(json.dumps(data))
    status, problem = sec.read_status(str(p))
    assert problem is None and 25 <= status['_age_s'] <= 120
    kinds = sorted(f['kind'] for f in sec.rules(status, {}))
    assert kinds == ['fix_available', 'open_problem', 'repeat_offender']   # Moderate is not acted on here
    assert sec.export_time('2026-12-31 10:00:00') == sec.export_time('2026-12-31T10:00:00')
    assert sec.export_time('soon') is None and sec.export_time(True) is None
