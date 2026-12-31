"""Adapters (0.4.0): each stack's history into the memory layer, read only.

  edgeshell   EdgeShell's database (the data lake replica the engine already reads): the inbox
              (status, heartbeat, alert and hardware items, grouped per node), threshold alerts,
              tickets and visit reports, and hardware faults, each with its outcome when it has one.
              A table the account may not read is skipped and named in the status (docs/DEPLOY.md
              has the GRANTs).
  hostguard   host-guard's export (the status file the security loop reads): open problems and
              advisories, with their outcome when they close.
  sensehive   SenseHive's events API (GET /api/heartbeat/events, its read-only token): every
              heartbeat change of every node; a change's outcome is the next one ("back to online
              after 4 min").
  inbox       a folder of JSON Lines files (EI_MEMORY_INBOX): any other stack drops events there,
              one {"source", "kind", "text", ...} per line (memory.validate_event); a file is
              removed once read, a bad line is counted and skipped.
  the events API (POST /v1/memory/events) takes the same events over HTTP.

Every adapter keeps a cursor in memory.db, so each run reads only what is new; the first run reads
back BACKFILL_DAYS.
"""
import json
import os
import re
import stat
import urllib.error
import urllib.request
from datetime import datetime, timedelta, UTC

from edge_intelligence import memory

BACKFILL_DAYS = 90
MAX_ROWS = 20000
MAX_INBOX_FILE = 4 * 1024 * 1024
MAX_INBOX_FILES = 50


def _since(mem, name, days=BACKFILL_DAYS):
    return mem.cursor(name) or (datetime.now(UTC) - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')


def _db_time(v):
    """A cursor value in the form MariaDB and SQLite both compare correctly, fractions of a second
    kept (a cursor without them would read the last row again on every run)."""
    if isinstance(v, datetime):
        return (v.replace(tzinfo=None) if v.tzinfo else v).strftime('%Y-%m-%d %H:%M:%S.%f')
    if isinstance(v, str) and v[:4].isdigit():
        return v.replace('T', ' ').replace('Z', '')[:26]
    s = memory.iso(v)
    return s.replace('T', ' ').replace('Z', '') if s else None


def _minutes(a, b):
    try:
        da, db = (datetime.fromisoformat(memory.iso(x).replace('Z', '')) for x in (a, b))
    except (TypeError, ValueError, AttributeError):
        return None
    return max(0, int((db - da).total_seconds() // 60))


# ------------------------------------------------------------------ EdgeShell
def _inbox_case(r):
    first, last = r.get('first_text') or '', r.get('last_text') or ''
    settled = (r.get('state') or '') == 'info' and (r.get('level') or '') in ('critical', 'warning')
    outcome = None
    if settled and last and last != first:
        mins = _minutes(r.get('first_at'), r.get('last_at'))
        outcome = '%s%s' % (last, ' after %d min' % mins if mins is not None else '')
    return {'source': 'edgeshell', 'kind': 'inbox:%s' % (r.get('family') or 'event'), 'text': first or last,
            'subject': r.get('node_name') or '', 'severity': r.get('level') or '', 'outcome': outcome,
            'at': memory.iso(r.get('first_at')) or memory.iso(r.get('last_at')), 'ref': 'inbox-%s' % r['id']}


METRIC_WORDS = {'disk': 'disk space used (storage filling up)', 'temp': 'temperature (running hot)',
                'cpu': 'CPU load (processor busy)', 'mem': 'memory used', 'memory': 'memory used',
                'load': 'system load', 'volts': 'supply voltage', 'swap': 'swap used'}


def _alert_case(r):
    mins = _minutes(r.get('opened_at'), r.get('cleared_at')) if r.get('cleared_at') else None
    metric = r.get('metric') or 'metric'
    words = METRIC_WORDS.get(metric) or METRIC_WORDS.get(metric.split('_')[0].lower()) or metric.replace('_', ' ')
    text = '%s alert, %s: %s over the threshold %s (peak %s)' % (
        r.get('level') or '', words, r.get('value'), r.get('threshold'), r.get('peak'))
    return {'source': 'edgeshell', 'kind': 'alert:%s' % (r.get('metric') or 'metric'), 'text': text,
            'subject': r.get('node_name') or '', 'severity': r.get('level') or '',
            'outcome': ('cleared after %d min' % mins) if mins is not None else None,
            'at': memory.iso(r.get('opened_at')), 'ref': 'alert-%s' % r['id']}


def _issue_case(r):
    kind = (r.get('kind') or 'issue').lower()
    status = (r.get('status') or '').lower()
    bits = [b for b in (status if status in ('closed', 'resolved', 'done') else None,
                        'cause: %s' % r['cause'] if r.get('cause') else None) if b]
    return {'source': 'edgeshell', 'kind': 'ticket:%s' % kind,
            'text': '%s%s' % (r.get('subject') or '', ' (%s)' % r['category'] if r.get('category') else ''),
            'subject': r.get('node_name') or '', 'severity': 'high' if (r.get('priority') or '') in ('high', 'urgent') else '',
            'outcome': '; '.join(bits) or None, 'at': memory.iso(r.get('created_at')), 'ref': 'issue-%s' % r['id']}


def _fault_case(r):
    outcome = None
    if r.get('resolved_at'):
        hrs = _minutes(r.get('started_at') or r.get('created_at'), r.get('resolved_at'))
        outcome = '%s%s' % (r.get('resolution') or 'resolved', ' after %.1f h' % (hrs / 60) if hrs is not None else '')
    return {'source': 'edgeshell', 'kind': 'hardware:%s' % (r.get('component') or 'part').lower()[:30],
            'text': '%s: %s' % (r.get('component') or 'part', r.get('symptom') or ''), 'subject': r.get('node_name') or '',
            'severity': r.get('severity') if r.get('severity') in memory.SEVERITIES else '', 'outcome': outcome,
            'at': memory.iso(r.get('started_at') or r.get('created_at')), 'ref': 'fault-%s' % r['id']}


EDGESHELL_TABLES = (
    # name, SQL (named columns only, newest change first is not needed: ordered by the cursor column), case
    ('inbox', 'SELECT id, node_name, family, level, state, first_at, last_at, first_text, last_text, count '
              'FROM inbox_items WHERE last_at > :c ORDER BY last_at LIMIT :n', 'last_at', _inbox_case),
    ('alerts', 'SELECT id, node_name, metric, level, value, threshold, peak, opened_at, cleared_at, last_at '
               'FROM node_alerts WHERE last_at > :c OR opened_at > :c OR cleared_at > :c '
               'ORDER BY coalesce(last_at, opened_at) LIMIT :n', 'last_at', _alert_case),
    ('tickets', 'SELECT id, subject, category, priority, status, kind, cause, node_name, created_at, updated_at '
                'FROM issues WHERE updated_at > :c ORDER BY updated_at LIMIT :n', 'updated_at', _issue_case),
    ('faults', 'SELECT id, node_name, component, symptom, severity, status, resolution, started_at, created_at, '
               'updated_at, resolved_at FROM hw_faults WHERE updated_at > :c OR created_at > :c '
               'ORDER BY coalesce(updated_at, created_at) LIMIT :n', 'updated_at', _fault_case),
)


def edgeshell(mem, eng):
    """Read what changed in EdgeShell since the last run. Returns {table: rows or error}."""
    from sqlalchemy import text
    out = {}
    for name, sql, col, make in EDGESHELL_TABLES:
        cur = 'edgeshell.' + name
        since = _since(mem, cur)
        try:
            with eng.connect() as c:
                rows = [dict(r._mapping) for r in c.execute(text(sql), {'c': since, 'n': MAX_ROWS})]
        except Exception as e:                         # noqa: BLE001 - one table never stops the others
            msg = str(getattr(e, 'orig', e)).lower()
            note = ('not granted to this account (docs/DEPLOY.md)' if 'denied' in msg or 'command denied' in msg
                    else 'not readable (%s)' % type(e).__name__)
            mem.cursor(cur, note=note)
            out[name] = note
            continue
        cases = [x for x in (make(r) for r in rows) if x.get('at') and x.get('text')]
        new, upd = mem.add(cases)
        last = max((r.get(col) or r.get('created_at') or r.get('opened_at') for r in rows), default=None,
                   key=lambda v: _db_time(v) or '')
        mem.cursor(cur, _db_time(last) if last else None, note='%d new, %d updated' % (new, upd))
        out[name] = len(rows)
    return out


# ------------------------------------------------------------------ host-guard
def hostguard(mem, status):
    """Problems and advisories from host-guard's export (security.read_status already checked it)."""
    if not status:
        return 0
    from edge_intelligence import security
    gen = security.export_time(status.get('generated', ''))
    at = memory.iso(gen) if gen else memory._now()
    cases = []
    open_now = set()
    for p in status.get('open_problems') or []:
        if not isinstance(p, dict):
            continue
        key = str(p.get('key', ''))[:80]
        if re.search(r'ban|blocked', key + str(p.get('subject', '')), re.I):
            continue                                   # bans are events (host-guard 0.6.0), not problems
        opened = memory.iso(p.get('at') or p.get('since')) or at
        ref = 'problem-%s-%s' % (key[:40], opened.replace('-', '').replace(':', '')[:15])   # each time it opens: a case
        open_now.add(ref)
        cases.append({'source': 'hostguard', 'kind': 'problem', 'text': str(p.get('subject') or key)[:300],
                      'severity': 'high' if re.search(r'backup|restore', key + str(p.get('subject', '')), re.I) else 'medium',
                      'at': opened, 'ref': ref})
    for a in status.get('advisories') or []:
        if not isinstance(a, dict) or not a.get('id'):
            continue
        st = str(a.get('status', ''))
        cases.append({'source': 'hostguard', 'kind': 'advisory',
                      'text': 'advisory %s in %s' % (str(a.get('vuln', ''))[:80], str(a.get('name', ''))[:80]),
                      'severity': ('critical' if str(a.get('tier', '')).lower() in ('p1', 'critical')
                                   else 'high' if str(a.get('tier', '')).lower() in ('p2', 'high') else 'medium'),
                      'outcome': st if st not in ('open', 'not applied', '') else None,
                      'at': memory.iso(a.get('seen') or a.get('first_seen')) or at, 'ref': 'advisory-%s' % str(a['id'])[:16]})
    new, _upd = mem.add([dict(c, text=c['text'] or c['kind']) for c in cases])
    if not isinstance(status.get('open_problems'), list):
        mem.cursor('hostguard.export', at, note='%d new; no problem list in this export, none closed' % new)
        return new
    # a problem that is no longer open got resolved: its outcome
    with mem.db() as c:
        rows = c.execute("SELECT uid, ref, at FROM cases WHERE source = 'hostguard' AND kind = 'problem' "
                         "AND (outcome IS NULL OR outcome = '')").fetchall()
    closed = []
    for r in rows:
        if r['ref'] not in open_now:
            mins = _minutes(r['at'], at)
            closed.append((('resolved after %d min' % mins) if mins is not None else 'resolved', r['uid']))
    if closed:
        with mem.lock, mem.db() as c:
            c.executemany('UPDATE cases SET outcome = ? WHERE uid = ?', closed)
    mem.cursor('hostguard.export', at, note='%d new, %d resolved' % (new, len(closed)))
    return new


def decisions(mem, rows):
    """The security loop's own decisions: what was found, what was done, with what result."""
    cases = []
    for r in rows:
        f = r.get('finding') or {}
        rec = r.get('recommendation') or {}
        cases.append({'source': 'edge-intelligence', 'kind': 'security:%s' % f.get('kind', 'finding'),
                      'text': str(f.get('title', ''))[:300],
                      'severity': f.get('severity', '') if f.get('severity') in memory.SEVERITIES else '',
                      'outcome': '%s: %s (%s)' % (rec.get('action', ''), r.get('verdict', ''), r.get('result', '')),
                      'at': memory.iso(r.get('at')) or memory._now(),
                      'ref': 'decision-%s-%s' % (f.get('id', ''), str(r.get('at', ''))[:19])})
    return mem.add([c for c in cases if c['text']])


# ------------------------------------------------------------------ SenseHive
def sensehive(mem, url, token, timeout=20):
    """Heartbeat changes from SenseHive's read-only API. Returns the number of events read."""
    if not url or not url.startswith(('http://', 'https://')):
        return 'not set up (EI_SENSEHIVE_URL)'
    if len(token or '') < 32:
        return 'no token (EI_SENSEHIVE_TOKEN, SenseHive\'s read-only HEARTBEAT_API_TOKEN)'
    since = float(mem.cursor('sensehive.events') or (datetime.now(UTC) - timedelta(days=BACKFILL_DAYS)).timestamp())
    req = urllib.request.Request('%s/api/heartbeat/events?since=%.3f' % (url.rstrip('/'), since),  # noqa: S310
                                 headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310  # nosec B310
            data = json.loads(r.read(8 * 1024 * 1024).decode('utf-8'))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        note = 'not reachable (%s)' % type(e).__name__
        mem.cursor('sensehive.events', note=note)
        return note
    raw = data.get('events') if isinstance(data, dict) else None
    events = []
    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict) or not e.get('name'):
            continue
        try:
            t = float(e.get('at'))
        except (TypeError, ValueError):
            continue
        if memory.iso(t):                                 # a sane time (memory.iso refuses the rest)
            events.append(dict(e, at=t))
    events.sort(key=lambda e: e['at'])
    cases = []
    prev = {}
    with mem.db() as c:                                  # each node's last change, to give it an outcome
        for r in c.execute("SELECT subject, uid, at, text FROM cases WHERE source = 'sensehive' AND "
                           "(outcome IS NULL OR outcome = '') ORDER BY at"):
            prev[r['subject']] = (r['uid'], r['at'])
    outcomes = []
    for e in events:
        name, status, at = str(e['name'])[:64], str(e.get('status') or '')[:20], memory.iso(float(e['at']))
        if name in prev:
            mins = _minutes(prev[name][1], at)
            outcomes.append(('back to %s after %s min' % (status, mins if mins is not None else '?'), prev[name][0]))
        uid = 'sensehive:event-%s' % e.get('id', '%s-%s' % (name, e['at']))
        cases.append({'source': 'sensehive', 'kind': 'heartbeat', 'text': 'heartbeat %s' % status, 'subject': name,
                      'severity': 'warning' if status in ('silent', 'offline', 'late') else 'info', 'at': at,
                      'uid': uid, 'ref': str(e.get('id', ''))[:32]})
        prev[name] = (uid, at)
    new, _upd = mem.add(cases)
    if outcomes:
        with mem.lock, mem.db() as c:
            c.executemany("UPDATE cases SET outcome = ? WHERE uid = ? AND (outcome IS NULL OR outcome = '')", outcomes)
    if events:
        mem.cursor('sensehive.events', '%.3f' % (float(events[-1]['at']) + 0.001), note='%d new' % new)
    else:
        mem.cursor('sensehive.events', note='nothing new')
    return len(events)


# ------------------------------------------------------------------ the inbox folder
def inbox(mem, folder):
    """Events dropped as JSON Lines files by any stack. Returns (stored, refused)."""
    if not folder or not os.path.isdir(folder):
        return 0, 0
    stored = refused = 0
    names = sorted(n for n in os.listdir(folder) if n.endswith('.jsonl') and not n.startswith('.'))[:MAX_INBOX_FILES]
    for n in names:
        path = os.path.join(folder, n)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        except OSError:
            refused += 1
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_INBOX_FILE:
                refused += 1
                continue
            raw = os.read(fd, MAX_INBOX_FILE + 1).decode('utf-8', 'replace')
        finally:
            os.close(fd)
        cases = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                cases.append(memory.validate_event(json.loads(line)))
            except Exception:                             # noqa: BLE001 - one bad line never blocks the file
                refused += 1
        try:
            os.remove(path)                               # read once, whatever was in it
        except OSError:
            pass
        room = mem.external_room()
        if len(cases) > room:
            refused += len(cases) - room
            cases = cases[:room]
        if cases:
            stored += mem.add(cases)[0]
    if names:
        mem.cursor('inbox.folder', memory._now(), note='%d stored, %d refused' % (stored, refused))
    return stored, refused


# ------------------------------------------------------------------ one sync
def sync(cfg, mem, eng=None):
    """Every adapter that is set up, then the embeddings and the clean-up. Returns what each read."""
    out = {}
    if getattr(cfg, 'database_url', ''):
        from edge_intelligence import source
        try:
            out['edgeshell'] = edgeshell(mem, eng or source.engine(cfg.database_url))
        except Exception as e:                          # noqa: BLE001 - the other adapters still run
            out['edgeshell'] = 'failed (%s)' % type(e).__name__
    steps = (('sensehive', lambda: sensehive(mem, os.environ.get('EI_SENSEHIVE_URL', ''), os.environ.get('EI_SENSEHIVE_TOKEN', ''))),
             ('inbox', lambda: inbox(mem, os.environ.get('EI_MEMORY_INBOX', ''))),
             ('embedded', mem.embed_pending),
             ('pruned', lambda: mem.prune(keep_days=max(1, min(3650, int(os.environ.get('EI_MEMORY_KEEP_DAYS') or memory.KEEP_DAYS))))))
    for name, step in steps:
        try:
            out[name] = step()
        except Exception as e:                          # noqa: BLE001 - one adapter never stops the others
            out[name] = 'failed (%s)' % type(e).__name__
    return out
