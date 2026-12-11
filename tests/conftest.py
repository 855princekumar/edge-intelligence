"""A small EdgeShell-shaped database (SQLite) with one node per pattern, over
35 days of hourly rows ending at NOW:

  steady  nothing wrong, ever
  psu     under-voltage only in the last week, more and more, voltage sinking
  hot     hot and throttled in the last week, never before
  flaky   down a quarter of the last week and rebooting, steady before
  disk    disk filling about 1.5 % a day, now 85 %
  warm    always warm (a node that runs warm is normal for itself)
"""
import json
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import create_engine, text

NOW = datetime(2026, 12, 1, 0, 0)
DAYS = 35

SCHEMA = """
CREATE TABLE nodes (id INTEGER PRIMARY KEY, name TEXT, node_type TEXT, is_active BOOLEAN, is_deleted BOOLEAN,
                    retired_at DATETIME, password TEXT, ip_address TEXT);
CREATE TABLE metrics_hourly (id INTEGER PRIMARY KEY, node_id INTEGER, hour DATETIME, samples INTEGER, online INTEGER,
    offline INTEGER, heartbeat_only INTEGER, vpn_only INTEGER, reboots INTEGER, cpu_avg REAL, cpu_max REAL,
    temp_avg REAL, temp_max REAL, disk_max REAL, throttled INTEGER, under_voltage INTEGER, temp_warm INTEGER,
    temp_hot INTEGER, core_volts_min REAL, input_volts_min REAL);
CREATE TABLE power_events (id INTEGER PRIMARY KEY, node_id INTEGER, kind TEXT, started_at DATETIME, ended_at DATETIME,
    last_at DATETIME, min_input_volts REAL, min_core_volts REAL, throttled BOOLEAN);
CREATE TABLE thermal_cycles (id INTEGER PRIMARY KEY, node_id INTEGER, started_at DATETIME, hot_at DATETIME,
    ended_at DATETIME, peak REAL, throttled BOOLEAN, under_voltage BOOLEAN);
CREATE TABLE hw_faults (id INTEGER PRIMARY KEY, node_id INTEGER, component TEXT, severity TEXT, started_at DATETIME,
    created_at DATETIME, undervoltage_hint BOOLEAN, description TEXT);
"""
NODES = ['steady', 'psu', 'hot', 'flaky', 'disk', 'warm']


def build(path):
    eng = create_engine('sqlite:///%s' % path, future=True)
    with eng.begin() as c:
        for stmt in SCHEMA.strip().split(';'):
            if stmt.strip():
                c.execute(text(stmt))
        for i, n in enumerate(NODES, 1):
            c.execute(text("INSERT INTO nodes VALUES (:i, :n, 'logger', 1, 0, NULL, 'secret-pw', '10.0.0.' || :i)"),
                      {'i': i, 'n': n})
        rows = []
        start = NOW - timedelta(days=DAYS)
        for h in range(DAYS * 24):
            t = start + timedelta(hours=h)
            day = h // 24
            recent = day >= DAYS - 7
            for i, n in enumerate(NODES, 1):
                r = dict(node_id=i, hour=t, samples=60, online=60, offline=0, heartbeat_only=0, vpn_only=0, reboots=0,
                         cpu_avg=20, cpu_max=40, temp_avg=50, temp_max=55, disk_max=40, throttled=0, under_voltage=0,
                         temp_warm=0, temp_hot=0, core_volts_min=0.85, input_volts_min=5.1)
                if n == 'psu':
                    r['input_volts_min'] = round(5.1 - max(0, day - 20) * 0.025 - (h % 24) * 0.0001, 4)
                    if recent and h % 24 == 12:
                        r['under_voltage'] = 3
                if n == 'hot' and recent and 12 <= h % 24 < 16:
                    r.update(temp_max=79, temp_hot=40, temp_warm=60, throttled=10)
                if n == 'flaky' and recent and h % 24 < 6:
                    r.update(online=0, offline=60)
                if n == 'flaky' and recent and h % 24 == 6 and day % 2 == 0:
                    r['reboots'] = 1
                if n == 'disk':
                    r['disk_max'] = round(85 - (DAYS - 1 - day) * 1.5, 2)
                if n == 'warm':
                    r.update(temp_max=68, temp_warm=60)
                rows.append(r)
        c.execute(text('INSERT INTO metrics_hourly (node_id, hour, samples, online, offline, heartbeat_only, vpn_only, '
                       'reboots, cpu_avg, cpu_max, temp_avg, temp_max, disk_max, throttled, under_voltage, temp_warm, '
                       'temp_hot, core_volts_min, input_volts_min) VALUES (:node_id, :hour, :samples, :online, :offline, '
                       ':heartbeat_only, :vpn_only, :reboots, :cpu_avg, :cpu_max, :temp_avg, :temp_max, :disk_max, '
                       ':throttled, :under_voltage, :temp_warm, :temp_hot, :core_volts_min, :input_volts_min)'), rows)
        for d in range(5):                                         # psu: 5 events in the last week, none before
            s = NOW - timedelta(days=6 - d, hours=12)
            c.execute(text("INSERT INTO power_events (node_id, kind, started_at, ended_at, last_at, min_input_volts, "
                           "min_core_volts, throttled) VALUES (2, :k, :s, :e, :e, :v, 0.8, 0)"),
                      {'k': 'brief dip' if d == 4 else 'under-voltage', 's': s, 'e': s + timedelta(minutes=4),
                       'v': 4.58 - d * 0.01})
        for d in range(4):                                         # hot: throttled hot cycles in the last week
            s = NOW - timedelta(days=5 - d, hours=12)
            c.execute(text('INSERT INTO thermal_cycles (node_id, started_at, hot_at, ended_at, peak, throttled, '
                           'under_voltage) VALUES (3, :s, :h, :e, 79, 1, 0)'),
                      {'s': s, 'h': s + timedelta(minutes=10), 'e': s + timedelta(hours=4)})
        c.execute(text("INSERT INTO hw_faults (node_id, component, severity, started_at, created_at, undervoltage_hint) "
                       "VALUES (2, 'power', 'high', :t, :t, 1)"), {'t': NOW})
    return eng


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'edgeshell.db'
    build(path)
    return 'sqlite:///%s' % path


@pytest.fixture
def cfg(db, tmp_path):
    from edge_intelligence.config import Config
    return Config(database_url=db, out_dir=str(tmp_path / 'reports'))


class Fake:
    """A tiny HTTP server answering like Kev or llama-server; records what it got."""

    def __init__(self, answer):
        self.answer, self.seen = answer, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fake.seen.append({'path': self.path, 'body': body, 'auth': self.headers.get('Authorization')})
                code, out = fake.answer(self.path, body)
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.url = 'http://127.0.0.1:%d' % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def fake():
    made = []

    def make(answer):
        f = Fake(answer)
        made.append(f)
        return f
    yield make
    for f in made:
        f.close()
