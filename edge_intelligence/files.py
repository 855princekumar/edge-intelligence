"""Standalone input: any system can feed edge-intelligence, no EdgeShell needed.

Point EI_DATA_DIR at a folder with CSV files (or let edge-intelligence fill it
through POST /v1/ingest). Raw readings, at any rate, are rolled up into the
same hourly shape the engine reads from EdgeShell, so every detector works
the same way.

  readings.csv  (required)  timestamp, node, then any of:
                            online (1 or 0), temperature_c, throttled (1 or 0),
                            under_voltage (1 or 0), input_volts, core_volts,
                            disk_percent, cpu_percent, reboot (1 when it booted)
  events.csv    (optional)  node, kind (under-voltage | brief dip | hot | throttled),
                            start, end, min_input_volts
  faults.csv    (optional)  node, component (power | storage | board | network |
                            peripheral | enclosure), started_at   (for `evaluate`)
  peripherals.csv (optional) timestamp, node, bus (usb | serial | lan | gpio | i2c | spi),
                            device (a name: an adapter, a meter, an IP), event
                            (disconnect | error | timeout | crc), count (default 1)

timestamp: ISO 8601 (UTC when no zone is given) or Unix seconds. Unknown
columns are ignored, missing ones are simply not judged.
"""
import csv
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, UTC

from edge_intelligence.source import Fleet

NAME_RE = re.compile(r'[^A-Za-z0-9._ -]')
HOT_C = 70.0
KINDS = ('under-voltage', 'brief dip', 'hot', 'throttled')
COMPONENTS = ('power', 'storage', 'board', 'network', 'peripheral', 'enclosure', 'other')
BUSES = ('usb', 'serial', 'lan', 'gpio', 'i2c', 'spi')
PERIPHERAL_EVENTS = ('disconnect', 'error', 'timeout', 'crc')
READING_FIELDS = ('timestamp', 'node', 'online', 'temperature_c', 'throttled', 'under_voltage', 'input_volts',
                  'core_volts', 'disk_percent', 'cpu_percent', 'reboot')


def parse_time(text):
    text = str(text or '').strip()
    if not text:
        raise ValueError('no time')
    try:
        return datetime.fromtimestamp(float(text), tz=UTC).replace(tzinfo=None)
    except ValueError:
        pass
    t = datetime.fromisoformat(text.replace('Z', '+00:00'))
    return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo else t


def _f(v):
    try:
        return float(v) if v not in (None, '') else None
    except ValueError:
        return None


def clean_name(n):
    return NAME_RE.sub('_', str(n or '').strip())[:64]


_CACHE = {}


def _rows(path):
    """The rows of a CSV file, parsed once per change of the file (the backtest and the forest load it many times)."""
    if not os.path.isfile(path):
        return []
    st = os.stat(path)
    key = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    with open(path, newline='', encoding='utf-8') as fh:
        rows = list(csv.DictReader(fh))
    if len(_CACHE) > 16:
        _CACHE.clear()
    _CACHE[path] = (key, rows)
    return rows


def load(data_dir, now=None, recent_days=7, baseline_days=28):
    now = (now or datetime.utcnow()).replace(minute=0, second=0, microsecond=0)
    split = now - timedelta(days=recent_days)
    start = split - timedelta(days=baseline_days)
    f = Fleet(now=now, start=start, split=split)
    ids = {}

    def node_id(name):
        name = clean_name(name)
        if not name:
            return None
        if name not in ids:
            ids[name] = len(ids) + 1
            f.nodes[ids[name]] = {'id': ids[name], 'name': name, 'node_type': ''}
        return ids[name]

    buckets = defaultdict(lambda: defaultdict(list))            # node -> hour -> readings
    for r in _rows(os.path.join(data_dir, 'readings.csv')):
        t = r.get('_t')
        if t is None:                                   # parsed once, kept with the cached row
            try:
                t = r['_t'] = parse_time(r.get('timestamp'))
            except ValueError:
                r['_t'] = False
                continue
        if t is False:
            continue
        nid = node_id(r.get('node'))
        if nid is None or not start <= t < now:
            continue
        buckets[nid][t.replace(minute=0, second=0, microsecond=0)].append(r)
    for nid, hours in buckets.items():
        rows = []
        for hour, rs in sorted(hours.items()):
            temps = [x for x in (_f(r.get('temperature_c')) for r in rs) if x is not None]
            online = [x for x in (_f(r.get('online')) for r in rs) if x is not None]
            # each reading counts for its share of the hour, so the minute counts match EdgeShell's (one a minute)
            per = 60.0 / len(rs)

            def flag(k, rs=rs, per=per):
                return round(sum(per for r in rs if (_f(r.get(k)) or 0) > 0))

            def lo(k, rs=rs):
                v = [x for x in (_f(r.get(k)) for r in rs) if x is not None]
                return min(v) if v else None

            def hi(k, rs=rs):
                v = [x for x in (_f(r.get(k)) for r in rs) if x is not None]
                return max(v) if v else None
            n_on = sum(1 for x in online if x > 0) if online else len(rs)
            rows.append({'node_id': nid, 'hour': hour, 'samples': 60, 'online': round(n_on * per),
                         'offline': 60 - round(n_on * per), 'heartbeat_only': 0, 'vpn_only': 0,
                         'reboots': sum(1 for r in rs if (_f(r.get('reboot')) or 0) > 0),
                         'cpu_avg': None, 'cpu_max': hi('cpu_percent'), 'temp_avg': None,
                         'temp_max': max(temps) if temps else None, 'disk_max': hi('disk_percent'),
                         'throttled': flag('throttled'), 'under_voltage': flag('under_voltage'),
                         'temp_warm': 0, 'temp_hot': round(sum(per for x in temps if x >= HOT_C)),
                         'core_volts_min': lo('core_volts'), 'input_volts_min': lo('input_volts')})
        f.hourly[nid] = rows
    for e in _rows(os.path.join(data_dir, 'events.csv')):
        nid = node_id(e.get('node'))
        kind = (e.get('kind') or '').strip().lower()
        try:
            s = parse_time(e.get('start'))
            end = parse_time(e.get('end')) if e.get('end') else None
        except ValueError:
            continue
        if nid is None or kind not in KINDS or not start <= s < now:
            continue
        if kind in ('under-voltage', 'brief dip'):
            f.power.setdefault(nid, []).append({'node_id': nid, 'kind': kind, 'started_at': s, 'ended_at': end, 'last_at': end,
                                                'min_input_volts': _f(e.get('min_input_volts')), 'min_core_volts': None,
                                                'throttled': False})
        else:
            f.thermal.setdefault(nid, []).append({'node_id': nid, 'started_at': s, 'hot_at': s, 'ended_at': end,
                                                  'peak': None, 'throttled': kind == 'throttled', 'under_voltage': False})
    for x in _rows(os.path.join(data_dir, 'peripherals.csv')):
        nid = node_id(x.get('node'))
        bus = (x.get('bus') or '').strip().lower()
        event = (x.get('event') or '').strip().lower()
        try:
            t = parse_time(x.get('timestamp'))
        except ValueError:
            continue
        if nid is None or bus not in BUSES or event not in PERIPHERAL_EVENTS or not start <= t < now:
            continue
        count = int(_f(x.get('count')) or 1)
        f.peripherals.setdefault(nid, []).append({'bus': bus, 'device': clean_name(x.get('device'))[:48] or 'unknown',
                                                  'at': t, 'count': max(1, min(count, 100000)), 'kind': event})
    for x in _rows(os.path.join(data_dir, 'faults.csv')):
        nid = node_id(x.get('node'))
        comp = (x.get('component') or '').strip().lower()
        try:
            t = parse_time(x.get('started_at'))
        except ValueError:
            continue
        if nid is not None and comp in COMPONENTS:
            f.faults.append({'node_id': nid, 'component': comp, 'severity': '', 'started_at': t, 'created_at': t,
                             'undervoltage_hint': False})
    return f


# ------------------------------------------------------------------ ingest (POST /v1/ingest)
MAX_BATCH = 5000


def validate(items):
    """Checked readings from a JSON list; raises ValueError with what is wrong."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
        raise ValueError('send a JSON list of 1 to %d readings' % MAX_BATCH)
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError('reading %d is not an object' % i)
        try:
            t = parse_time(it.get('timestamp'))
        except ValueError:
            raise ValueError('reading %d: timestamp (ISO 8601 or Unix seconds)' % i) from None
        name = clean_name(it.get('node'))
        if not name:
            raise ValueError('reading %d: node' % i)
        row = {'timestamp': t.isoformat() + 'Z', 'node': name}
        for k in READING_FIELDS[2:]:
            v = it.get(k)
            if v is None:
                row[k] = ''
                continue
            if isinstance(v, bool):
                v = int(v)
            if not isinstance(v, (int, float)) or v != v or abs(v) > 1e6:
                raise ValueError('reading %d: %s must be a number' % (i, k))
            row[k] = v
        out.append(row)
    return out


def append(data_dir, rows):
    """Add checked readings to readings.csv (created with its header the first time)."""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, 'readings.csv')
    new = not os.path.exists(path)
    with open(path, 'a', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=READING_FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)
    return len(rows)
