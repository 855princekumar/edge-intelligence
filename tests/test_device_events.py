"""0.1.3: EdgeShell 1.25.0's device events. Only problems count, a read-only root is critical, and the swaps
and read-only roots EdgeShell records by itself are faults the forest and `evaluate` can learn from."""
import sqlite3
from datetime import datetime, timedelta

from sqlalchemy import create_engine

from edge_intelligence import detectors, source
from edge_intelligence.source import Fleet

NOW = datetime(2026, 12, 13)


def _fleet(events):
    f = Fleet(now=NOW, start=NOW - timedelta(days=35), split=NOW - timedelta(days=7))
    f.nodes[1] = {'id': 1, 'name': 'n1', 'node_type': 'logger'}
    f.peripherals[1] = events
    return f


def ev(bus, device, kind, days_ago):
    return {'bus': bus, 'device': device, 'kind': kind, 'count': 1, 'at': NOW - timedelta(days=days_ago)}


def test_only_problems_count_and_context_is_ignored():
    meter = [ev('usb', 'meter (0403:6001)', k, d) for d in (1, 2, 3) for k in ('disconnect', 'connect')]
    calm = [ev('lan', '192.168.1.5', k, d) for d in (1, 2, 3, 4) for k in ('recovered', 'moved')]
    found = detectors._peripherals(1, 'n1', _fleet(meter + calm), 7, 28)
    assert [f.evidence['events_recent'] for f in found] == [3]                # 3 disconnects, not 6 events
    assert found[0].evidence['device'] == 'meter (0403:6001)'


def test_a_read_only_root_is_critical_and_swaps_are_not_peripherals():
    found = detectors._peripherals(1, 'n1', _fleet([ev('storage', '/ (root file system)', 'read-only', 1),
                                                     ev('board', 'Board 1000...a1 to 1000...b2', 'replaced', 2)]), 7, 28)
    assert [(f.kind, f.severity) for f in found] == [('storage', detectors.CRITICAL)]


def test_swaps_and_read_only_roots_become_detected_faults(tmp_path):
    db = tmp_path / 'e.db'
    con = sqlite3.connect(db)
    con.executescript('''
    CREATE TABLE nodes (id, name, node_type, is_active, is_deleted, retired_at);
    CREATE TABLE metrics_hourly (node_id, hour, samples, online, offline, heartbeat_only, vpn_only, reboots, cpu_avg, cpu_max,
      temp_avg, temp_max, disk_max, throttled, under_voltage, temp_warm, temp_hot, core_volts_min, input_volts_min);
    CREATE TABLE power_events (node_id, kind, started_at, ended_at, last_at, min_input_volts, min_core_volts, throttled);
    CREATE TABLE thermal_cycles (node_id, started_at, hot_at, ended_at, peak, throttled, under_voltage);
    CREATE TABLE peripheral_events (node_id, bus, device, kind, count, at);
    CREATE TABLE hw_faults (node_id, component, severity, started_at, created_at, undervoltage_hint);
    INSERT INTO nodes VALUES (1, 'n1', 'logger', 1, 0, NULL);
    INSERT INTO peripheral_events VALUES (1, 'storage', '/', 'read-only', 1, '2026-10-01 10:00:00');
    INSERT INTO peripheral_events VALUES (1, 'board', 'Board a to b', 'replaced', 1, '2026-11-20 10:00:00');
    INSERT INTO peripheral_events VALUES (1, 'usb', 'meter', 'disconnect', 1, '2026-12-10 10:00:00');
    INSERT INTO hw_faults VALUES (1, 'power', 'normal', '2026-09-01 00:00:00', '2026-09-01 00:00:00', 0);
    ''')
    con.commit()
    f = source.load(create_engine('sqlite:///%s' % db), now=NOW)
    got = sorted((x['component'], x['detected']) for x in f.faults)
    assert got == [('board', True), ('power', False), ('storage', True)]       # the old read-only too: all history
