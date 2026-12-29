"""The brake on wrong tokens (found 28 Dec 2026 by the red team, edge-redteam WEB-AUTH-LOCKOUT)."""
import threading
import urllib.error
import urllib.request

import pytest

from edge_intelligence import authlimit, cli
from edge_intelligence.config import Config

TOKEN = 'a' * 40


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_ten_failures_limit_the_address_until_the_window_passes():
    clock = Clock()
    lim = authlimit.AuthLimiter(10, 300, clock=clock)
    for _ in range(9):
        lim.failed('192.0.2.1')
    assert lim.retry_after('192.0.2.1') == 0                 # nine is not yet the limit
    lim.failed('192.0.2.1')
    assert lim.retry_after('192.0.2.1') == 300
    assert lim.retry_after('192.0.2.2') == 0                 # another address is not affected
    clock.t += 299
    assert lim.retry_after('192.0.2.1') == 1
    clock.t += 1
    assert lim.retry_after('192.0.2.1') == 0 and len(lim) == 0   # expired entries are dropped


def test_memory_stays_bounded():
    lim = authlimit.AuthLimiter(10, 300, max_clients=64, clock=Clock())
    for i in range(1000):
        lim.failed('198.51.100.%d:%d' % (i % 250, i))
    assert len(lim) <= 64


@pytest.fixture
def server(tmp_path):
    cfg = Config(data_dir=str(tmp_path), out_dir=str(tmp_path / 'r'), api_token=TOKEN)
    srv = cli.make_server(cfg, '127.0.0.1', 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, 'http://127.0.0.1:%d/v1/config' % srv.server_address[1]
    srv.shutdown()


def get(url, token=None):
    req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token} if token else {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers


def test_429_with_retry_after_after_ten_wrong_tokens(server):
    _, url = server
    assert [get(url, 'wrong-%d' % i)[0] for i in range(10)] == [401] * 10
    code, h = get(url, 'wrong-10')
    assert code == 429 and 0 < int(h['Retry-After']) <= 300
    assert get(url, TOKEN)[0] == 429                          # limited until the window passes, even the right token


def test_success_and_no_token_are_not_counted(server):
    srv, url = server
    for _ in range(20):
        assert get(url, TOKEN)[0] == 200
        assert get(url)[0] == 401                             # the web view's "signed in by a proxy?" probe
    assert len(srv.auth_limiter) == 0
    assert [get(url, 'wrong-%d' % i)[0] for i in range(10)] == [401] * 10
    assert get(url, 'wrong')[0] == 429


def test_the_limit_is_configurable(monkeypatch):
    monkeypatch.setenv('EI_AUTH_MAX_FAILURES', '3')
    monkeypatch.setenv('EI_AUTH_WINDOW_S', '60')
    cfg = Config.from_env()
    assert (cfg.auth_max_failures, cfg.auth_window_s) == (3, 60)
    monkeypatch.setenv('EI_AUTH_MAX_FAILURES', '0')
    with pytest.raises(SystemExit):
        Config.from_env()
