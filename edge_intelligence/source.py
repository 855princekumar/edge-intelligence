"""Reading an EdgeShell database, and only reading it.

Point EI_DATABASE_URL at the data lake replica with an account that has
SELECT on the columns below and nothing else (docs/DEPLOY.md has the GRANT).
On top of that every session is set read only, and only named columns are
selected: never a node's password, address or login.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import create_engine, event, text

HOURLY = ('node_id', 'hour', 'samples', 'online', 'offline', 'heartbeat_only', 'vpn_only', 'reboots',
          'cpu_avg', 'cpu_max', 'temp_avg', 'temp_max', 'disk_max', 'throttled', 'under_voltage',
          'temp_warm', 'temp_hot', 'core_volts_min', 'input_volts_min')


@dataclass
class Fleet:
    """Everything the engine looks at, for one run."""
    now: datetime
    start: datetime
    split: datetime                    # baseline is [start, split), recent is [split, now)
    nodes: dict = field(default_factory=dict)          # id -> {'id', 'name', 'node_type'}
    hourly: dict = field(default_factory=dict)         # id -> [row dict, ...] sorted by hour
    power: dict = field(default_factory=dict)          # id -> [event dict, ...]
    thermal: dict = field(default_factory=dict)        # id -> [cycle dict, ...]
    faults: list = field(default_factory=list)         # hardware faults (ground truth for `evaluate`)
    peripherals: dict = field(default_factory=dict)    # id -> [{'bus', 'device', 'at', 'count', 'kind'}, ...]


def engine(url):
    eng = create_engine(url, pool_pre_ping=True, future=True)
    if eng.dialect.name in ('mysql', 'mariadb'):
        @event.listens_for(eng, 'connect')
        def _read_only(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute('SET SESSION TRANSACTION READ ONLY')
            cur.close()
    elif eng.dialect.name == 'sqlite':
        @event.listens_for(eng, 'connect')
        def _read_only_sqlite(dbapi_conn, _record):
            dbapi_conn.execute('PRAGMA query_only = ON')
    return eng


def _rows(conn, sql, **params):
    return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def _naive(v):
    if isinstance(v, str):
        v = datetime.fromisoformat(v.replace('Z', ''))
    return v.replace(tzinfo=None) if isinstance(v, datetime) and v.tzinfo else v


def load(eng, now=None, recent_days=7, baseline_days=28):
    now = (now or datetime.utcnow()).replace(minute=0, second=0, microsecond=0)
    split = now - timedelta(days=recent_days)
    start = split - timedelta(days=baseline_days)
    f = Fleet(now=now, start=start, split=split)
    with eng.connect() as c:
        for n in _rows(c, 'SELECT id, name, node_type FROM nodes WHERE is_active = :t AND '
                          '(is_deleted IS NULL OR is_deleted = :f) AND retired_at IS NULL', t=True, f=False):
            # names go into the report and to the models: plain characters only
            n['name'] = re.sub(r'[^A-Za-z0-9._ -]', '_', str(n['name'] or 'node-%s' % n['id']))[:64]
            f.nodes[n['id']] = n
        ids = list(f.nodes)
        if not ids:
            return f
        # the column list is the constant HOURLY above; the values are bound parameters
        sql = 'SELECT %s FROM metrics_hourly WHERE hour >= :s AND hour < :e ORDER BY node_id, hour' % ', '.join(HOURLY)  # noqa: S608  # nosec B608
        for r in _rows(c, sql, s=start, e=now):
            if r['node_id'] in f.nodes:
                r['hour'] = _naive(r['hour'])
                f.hourly.setdefault(r['node_id'], []).append({k: _num(v) for k, v in r.items()})
        for e in _rows(c, 'SELECT node_id, kind, started_at, ended_at, last_at, min_input_volts, min_core_volts, throttled '
                          'FROM power_events WHERE started_at >= :s AND started_at < :e', s=start, e=now):
            if e['node_id'] in f.nodes:
                e.update(started_at=_naive(e['started_at']), ended_at=_naive(e['ended_at']), last_at=_naive(e['last_at']))
                f.power.setdefault(e['node_id'], []).append({k: _num(v) for k, v in e.items()})
        for t in _rows(c, 'SELECT node_id, started_at, hot_at, ended_at, peak, throttled, under_voltage '
                          'FROM thermal_cycles WHERE started_at >= :s AND started_at < :e', s=start, e=now):
            if t['node_id'] in f.nodes:
                t.update(started_at=_naive(t['started_at']), hot_at=_naive(t['hot_at']), ended_at=_naive(t['ended_at']))
                f.thermal.setdefault(t['node_id'], []).append({k: _num(v) for k, v in t.items()})
        try:                                       # EdgeShell 1.23.0 and later: USB, serial and LAN changes
            for e in _rows(c, 'SELECT node_id, bus, device, kind, count, at FROM peripheral_events '
                              'WHERE at >= :s AND at < :e', s=start, e=now):
                if e['node_id'] in f.nodes:
                    f.peripherals.setdefault(e['node_id'], []).append(
                        {'bus': e['bus'], 'device': e['device'], 'kind': e['kind'], 'count': int(e['count'] or 1),
                         'at': _naive(e['at'])})
        except Exception:                          # noqa: BLE001 - an older EdgeShell has no such table
            c.rollback()
        f.faults = [dict(x, started_at=_naive(x['started_at']), created_at=_naive(x['created_at']), detected=False)
                    for x in _rows(c, 'SELECT node_id, component, severity, started_at, created_at, undervoltage_hint '
                                      'FROM hw_faults')]
        try:                                       # EdgeShell 1.25.0: swaps and a read-only root, recorded by the machine
            for e in _rows(c, 'SELECT node_id, bus, kind, at FROM peripheral_events WHERE bus IN (:b, :s) '
                              'AND kind IN (:r, :m, :ro) AND at < :e', b='board', s='storage', r='replaced', m='moved-in',
                           ro='read-only', e=now):
                f.faults.append(detected_fault(e['node_id'], e['bus'], e['kind'], _naive(e['at'])))
        except Exception:                          # noqa: BLE001 - an older EdgeShell
            c.rollback()
    return f


def detected_fault(node_id, bus, kind, at):
    """A fault the machine saw (EdgeShell 1.25.0 device events), not one a person recorded: a board or SD card
    replaced, or the root file system gone read-only. Independent of the signals the detectors score."""
    return {'node_id': node_id, 'component': 'storage' if bus == 'storage' else 'board', 'severity': 'normal',
            'started_at': at, 'created_at': at, 'undervoltage_hint': None, 'detected': True, 'kind': kind}


def _num(v):
    """Database numbers as plain Python numbers (MariaDB answers SUM() as Decimal)."""
    from decimal import Decimal
    return float(v) if isinstance(v, Decimal) else v
