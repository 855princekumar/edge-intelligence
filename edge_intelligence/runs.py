"""Reports for a chosen period (0.2.0): someone picks From and To and presses Generate.

POST /v1/runs {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"} starts one run in the background and answers at
once with its id; GET /v1/runs/<id> shows its progress (each stage: reading, detecting, machine learning,
Kev, the summary, the report); when it is done, /v1/runs/<id>/report.json, .pdf and .html are the report.

The period is [from, to], whole UTC days with To included, compared with the baseline_days before From,
as the scheduled report compares the last recent_days. Every layer runs: the statistics, the machine
learning, Kev and the local model's summary, because someone asked for this report and waits for it.

One run at a time (the CPU is shared with the scheduled runs, which wait for it). The last KEEP runs are
kept on disk under out_dir/runs/, so a report can be opened again later, also after a restart; a run that
a restart interrupted is marked failed. Nothing here changes the scheduled latest.* report.
"""
import json
import math
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta

KEEP = 20
MAX_DAYS = 366
_ID = re.compile(r'^[0-9a-f]{12}$')
FILES = {'json': ('report.json', 'application/json'), 'pdf': ('report.pdf', 'application/pdf'),
         'html': ('report.html', 'text/html; charset=utf-8'), 'md': ('report.md', 'text/markdown; charset=utf-8')}


class Busy(Exception):
    pass


def parse(frm, to, now=None):
    """'YYYY-MM-DD' both, To included -> (since, until, days). ValueError with a plain message."""
    now = now or datetime.utcnow()
    try:
        since = datetime.strptime(str(frm or '').strip(), '%Y-%m-%d')
        until = datetime.strptime(str(to or '').strip(), '%Y-%m-%d') + timedelta(days=1)
    except ValueError:
        raise ValueError('from and to are dates, YYYY-MM-DD') from None
    until = min(until, now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    if since >= until:
        raise ValueError('from must be before to, and not in the future')
    days = math.ceil((until - since).total_seconds() / 86400)
    if days > MAX_DAYS:
        raise ValueError('at most %d days at once' % MAX_DAYS)
    return since, until, days


class Runs:
    def __init__(self, cfg, run_lock=None):
        self.cfg = cfg
        self.dir = os.path.join(cfg.out_dir, 'runs')
        self.lock = threading.Lock()
        self.wlock = threading.Lock()
        self.run_lock = run_lock or threading.Lock()
        self.busy = None
        os.makedirs(self.dir, exist_ok=True)
        for st in self.list():                     # a restart stopped these
            if st.get('state') in ('queued', 'running'):
                self._write(st['id'], dict(st, state='failed', message='Stopped by a restart: generate it again.'))

    def _path(self, rid, name='status.json'):
        if not _ID.match(rid or ''):
            raise KeyError(rid)
        return os.path.join(self.dir, rid, name)

    def _write(self, rid, st):
        p = self._path(rid)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with self.wlock:
            with open(p + '.tmp', 'w', encoding='utf-8') as fh:
                json.dump(st, fh)
            for i in range(20):                    # Windows: a reader may hold the file for a moment
                try:
                    os.replace(p + '.tmp', p)
                    return
                except PermissionError:
                    if i == 19:
                        raise
                    time.sleep(0.05)

    def get(self, rid):
        for i in range(20):                        # Windows: the file may be mid-replace for a moment
            try:
                with open(self._path(rid), encoding='utf-8') as fh:
                    return json.load(fh)
            except PermissionError:
                if i == 19:
                    return None
                time.sleep(0.05)
            except (KeyError, OSError, ValueError):
                return None
        return None

    def list(self):
        out = []
        for rid in os.listdir(self.dir) if os.path.isdir(self.dir) else []:
            st = self.get(rid)
            if st:
                out.append(st)
        return sorted(out, key=lambda s: s.get('created_at') or '', reverse=True)

    def file(self, rid, kind):
        """(path, content type) of a finished run's report, or None."""
        if kind not in FILES:
            return None
        try:
            p = self._path(rid, FILES[kind][0])
        except KeyError:
            return None
        return (p, FILES[kind][1]) if os.path.isfile(p) else None

    def start(self, frm, to, by=None, narrate=True):
        since, until, days = parse(frm, to)
        with self.lock:
            if self.busy:
                raise Busy(self.busy)
            rid = uuid.uuid4().hex[:12]
            self.busy = rid
        st = {'id': rid, 'from': since.strftime('%Y-%m-%d'), 'to': (until - timedelta(seconds=1)).strftime('%Y-%m-%d'),
              'days': days, 'by': (str(by)[:64] if by else None), 'state': 'queued', 'step': 0, 'steps': 6,
              'message': 'Waiting for the CPU', 'created_at': datetime.utcnow().replace(microsecond=0).isoformat() + 'Z',
              'finished_at': None, 'totals': None}
        self._write(rid, st)
        threading.Thread(target=self._work, args=(st, until, days, narrate), name='run-' + rid, daemon=True).start()
        return st

    def _work(self, st, until, days, narrate):
        from edge_intelligence import engine
        rid = st['id']

        def progress(step, total, message):
            st.update(state='running', step=step, steps=total, message=message)
            self._write(rid, st)
        t0 = time.time()
        try:
            with self.run_lock:
                progress(0, 6, 'Starting')
                report = engine.run(self.cfg, now=until, recent_days=days, narrate=narrate, second_opinion=narrate,
                                    progress=progress)
                report['requested'] = {'from': st['from'], 'to': st['to'], 'by': st['by'], 'run': rid}
                progress(6, 6, 'Rendering the report')
                engine.save_run(report, os.path.dirname(self._path(rid)))
            t = report['totals']
            st.update(state='done', step=6, message='Ready in %d s' % round(time.time() - t0),
                      totals={k: t.get(k) for k in ('nodes', 'nodes_flagged', 'critical', 'warning', 'disputed')},
                      pdf=self.file(rid, 'pdf') is not None)
        except Exception as e:                     # noqa: BLE001 - a failed run is reported, never kills the server
            st.update(state='failed', message='The run failed (%s).' % type(e).__name__)
        finally:
            st['finished_at'] = datetime.utcnow().replace(microsecond=0).isoformat() + 'Z'
            self._write(rid, st)
            with self.lock:
                self.busy = None
            self.prune()

    def prune(self):
        for st in self.list()[KEEP:]:
            if st.get('state') not in ('queued', 'running'):
                shutil.rmtree(os.path.dirname(self._path(st['id'])), ignore_errors=True)
