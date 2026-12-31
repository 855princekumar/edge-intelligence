"""edge-intelligence command line.

  edge-intelligence run [--no-narrative] [--stdout] [--from D --to D]   one run (any period with --from/--to)
  edge-intelligence evaluate [--days 180]             backtest against the recorded faults
  edge-intelligence serve                             the web view, the API, and runs on a schedule
  edge-intelligence check                             show the settings (no secrets) and test the source
  edge-intelligence quiet --types a,b --at 2 --tz +05:30   nodes idle, cool and online at that hour (maintenance)
  edge-intelligence memory status|sync|similar TEXT|themes   the memory layer (0.4.0, docs/MEMORY.md)
"""
import argparse
import hmac
import json
import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from edge_intelligence import __version__, authlimit, engine, evaluate, files, quiet, runs, settings
from edge_intelligence.config import Config

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')
STATIC = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
          '/style.css': ('style.css', 'text/css; charset=utf-8'), '/logo.svg': ('logo.svg', 'image/svg+xml'),
          '/security.html': ('security.html', 'text/html; charset=utf-8'),
          '/security.js': ('security.js', 'text/javascript; charset=utf-8'),
          '/memory.html': ('memory.html', 'text/html; charset=utf-8'),
          '/memory.js': ('memory.js', 'text/javascript; charset=utf-8')}
MAX_INGEST_BYTES = 2 * 1024 * 1024
MAX_EVENTS_BYTES = 512 * 1024
MAX_EVENTS = 1000
RUN_GAP_S = 60


def cmd_run(cfg, args):
    cfg.require_db()
    if args.date_from or args.date_to:                    # a chosen period (0.2.0), saved apart from latest.*
        since, until, days = runs.parse(args.date_from, args.date_to)
        report = engine.run(cfg, now=until, recent_days=days, narrate=not args.no_narrative)
        if not args.stdout:
            for p in engine.save_run(report, os.path.join(cfg.out_dir, 'range-%s-%s' % (args.date_from, args.date_to))):
                print(p)
    else:
        report = engine.run(cfg, narrate=not args.no_narrative)
    if args.stdout:
        sys.stdout.write(engine.markdown(report))
    else:
        if not (args.date_from or args.date_to):
            for p in engine.save(report, cfg.out_dir):
                print(p)
    t = report['totals']
    print('%d nodes, %d flagged (%d critical, %d warning), %d disputed' % (
        t['nodes'], t['nodes_flagged'], t['critical'], t['warning'], t['disputed']), file=sys.stderr)
    return 0


def cmd_evaluate(cfg, args):
    cfg.require_db()
    print(json.dumps(evaluate.backtest(cfg, days=args.days), indent=1, default=str))
    return 0


def cmd_check(cfg, _args):
    shown = {k: v for k, v in vars(cfg).items() if k not in ('kev_api_key', 'api_token', 'database_url', 'ingest_token')}
    shown['database'] = 'set' if cfg.database_url else 'not set'
    shown['api_token'] = 'set' if cfg.api_token else 'not set (serve refuses to start)'
    shown['ingest_token'] = 'set' if cfg.ingest_token else 'not set (POST /v1/ingest is off)'
    print(json.dumps(shown, indent=1))
    if cfg.database_url or cfg.data_dir:
        f = engine.load(cfg)
        print('source ok: %d node(s), %d with hourly data' % (len(f.nodes), len(f.hourly)))
    return 0


class Handler(BaseHTTPRequestHandler):
    server_version = 'edge-intelligence'
    sys_version = ''

    def _send(self, code, body, ctype='application/json', csp=None, extra=None):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', csp or ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                                            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                                                            "base-uri 'none'; form-action 'none'"))
        self.end_headers()
        self.wfile.write(data)

    def _token_ok(self, token):
        auth = self.headers.get('Authorization', '')
        return bool(token) and hmac.compare_digest(auth.encode(), ('Bearer ' + token).encode())

    def _authorized_any(self, tokens):
        """_authorized with any of several tokens (each at least 32 characters)."""
        good = [t for t in tokens if t and len(t) >= 32]
        auth = self.headers.get('Authorization', '')
        for t in good:
            if hmac.compare_digest(auth.encode(), ('Bearer ' + t).encode()):
                return self._authorized(t)
        return self._authorized(good[0] if good else '')

    def _authorized(self, token):
        """The token check with a brake (authlimit.py): True, or the 401/429 answer is already sent."""
        limiter, addr = getattr(self.server, 'auth_limiter', None), self.client_address[0]
        if limiter is None:                               # a server not made by make_server: the defaults
            limiter = self.server.auth_limiter = authlimit.AuthLimiter()
        wait = limiter.retry_after(addr)
        if wait:
            self._send(429, json.dumps({'error': 'too many failed sign-ins from this address, try again later',
                                        'retry_after_s': wait}), extra={'Retry-After': str(wait)})
            return False
        if self._token_ok(token):
            return True
        if self.headers.get('Authorization'):           # a wrong token is a guess; no token at all is not
            limiter.failed(addr)
        self._send(401, '{"error": "unauthorized"}')
        return False

    def do_GET(self):  # noqa: N802 - the http.server name
        path = self.path.split('?', 1)[0]
        if path == '/health':
            return self._send(200, '{"ok": true}')
        if path in STATIC:
            fname, ctype = STATIC[path]
            with open(os.path.join(WEB, fname), 'rb') as fh:
                return self._send(200, fh.read(), ctype)
        if not self._authorized(self.server.token):
            return None
        if path == '/v1/config':
            return self._send(200, json.dumps(settings.current(self.server.cfg)))
        if path == '/v1/runs':
            return self._send(200, json.dumps({'runs': self.server.runs.list(), 'busy': self.server.runs.busy}))
        if path == '/v1/security':                         # 0.3.0: the security loop's decisions (audit log)
            from edge_intelligence import security
            return self._send(200, json.dumps(security.audit(self.server.out_dir)))
        if path.startswith('/v1/runs/'):
            return self._run_get(path[len('/v1/runs/'):])
        if path.startswith('/v1/memory/'):                 # 0.4.0: the memory layer
            return self._memory_get(path[len('/v1/memory/'):])
        names = {'/v1/report/latest': ('latest.json', 'application/json'),
                 '/v1/report/latest.md': ('latest.md', 'text/markdown; charset=utf-8'),
                 '/v1/report/latest.html': ('latest.html', 'text/html; charset=utf-8'),
                 '/v1/report/latest.pdf': ('latest.pdf', 'application/pdf')}
        if path not in names:
            return self._send(404, '{"error": "not found"}')
        fname, ctype = names[path]
        # the HTML report has no script at all: only its own inline styles are allowed
        csp = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; base-uri 'none'; "
               "form-action 'none'") if fname.endswith('.html') else None
        try:
            with open(os.path.join(self.server.out_dir, fname), 'rb') as fh:
                return self._send(200, fh.read(), ctype, csp)
        except FileNotFoundError:
            return self._send(404, '{"error": "no report yet"}')

    def do_POST(self):  # noqa: N802
        path = self.path.split('?', 1)[0]
        if path == '/v1/ingest':
            return self._ingest()
        if path == '/v1/memory/events':
            return self._memory_events()
        if path == '/v1/config':
            return self._config()
        if path == '/v1/runs':
            return self._run_start()
        if path == '/v1/run':
            if not self._authorized(self.server.token):
                return None
            if time.time() - self.server.last_manual < RUN_GAP_S:
                return self._send(429, '{"error": "a run was started less than a minute ago"}')
            self.server.last_manual = time.time()
            self.server.wake.set()
            return self._send(202, '{"ok": true, "message": "run started"}')
        return self._send(404, '{"error": "not found"}')

    def _json_body(self, limit=64 * 1024):
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            n = -1
        if not 0 < n <= limit or 'application/json' not in (self.headers.get('Content-Type') or ''):
            raise ValueError('send JSON, at most %d KB' % (limit // 1024))
        body = json.loads(self.rfile.read(n).decode('utf-8'))
        if not isinstance(body, dict):
            raise ValueError('send a JSON object')
        return body

    def _run_start(self):
        """A report for a chosen period (runs.py), started by hand: 202 with its id, then poll it."""
        if not self._authorized(self.server.token):
            return None
        try:
            body = self._json_body()
            st = self.server.runs.start(body.get('from'), body.get('to'), by=body.get('by'),
                                        narrate=body.get('narrate', True) is not False)
        except runs.Busy as b:
            return self._send(409, json.dumps({'error': 'a report is being generated already', 'run': str(b)}))
        except (ValueError, UnicodeDecodeError) as e:
            return self._send(400, json.dumps({'error': str(e)[:200]}))
        return self._send(202, json.dumps(st))

    def _run_get(self, rest):
        rid, _, kind = rest.partition('/')
        if not kind:
            st = self.server.runs.get(rid)
            return self._send(200, json.dumps(st)) if st else self._send(404, '{"error": "no such run"}')
        if not kind.startswith('report.'):
            return self._send(404, '{"error": "not found"}')
        f = self.server.runs.file(rid, kind[len('report.'):])
        if not f:
            return self._send(404, '{"error": "not ready, or no such run"}')
        csp = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; base-uri 'none'; "
               "form-action 'none'") if f[0].endswith('.html') else None
        with open(f[0], 'rb') as fh:
            return self._send(200, fh.read(), f[1], csp)

    def _config(self):
        if not self._authorized(self.server.token):
            return None
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            n = -1
        if not 0 < n <= 64 * 1024 or 'application/json' not in (self.headers.get('Content-Type') or ''):
            return self._send(400, '{"error": "send the settings as JSON, at most 64 KB"}')
        try:
            change = settings.clean(json.loads(self.rfile.read(n).decode('utf-8')))
            with self.server.lock:
                out = settings.save(self.server.cfg, change)
        except PermissionError as e:
            return self._send(409, json.dumps({'error': str(e)}))
        except (ValueError, TypeError, KeyError, UnicodeDecodeError) as e:
            return self._send(400, json.dumps({'error': 'not saved: %s' % str(e)[:200]}))
        except SystemExit as e:                           # the same checks as at start refused it
            return self._send(400, json.dumps({'error': 'not saved: %s' % str(e)[:200]}))
        return self._send(200, json.dumps(dict(out, saved=True)))

    def _memory(self):
        from edge_intelligence import memory
        if not memory.enabled():
            self._send(404, '{"error": "the memory layer is off (EI_MEMORY=0)"}')
            return None
        return memory.get(self.server.out_dir)

    def _memory_get(self, what):
        from urllib.parse import parse_qs
        mem = self._memory()
        if mem is None:
            return None
        q = {k: v[0] for k, v in parse_qs(self.path.split('?', 1)[1] if '?' in self.path else '').items()}
        if what == 'status':
            return self._send(200, json.dumps(mem.status()))
        if what == 'similar':
            text = (q.get('q') or '').strip()
            if not 0 < len(text) <= 400:
                return self._send(400, '{"error": "q: the text to look up, 1 to 400 characters"}')
            try:
                k = min(20, max(1, int(q.get('k', '5'))))
            except ValueError:
                k = 5
            src = q.get('source') or None
            if src and not memory_source_ok(src):
                return self._send(400, '{"error": "source: a source name"}')
            return self._send(200, json.dumps(mem.similar(text, subject=(q.get('subject') or '')[:64], k=k, source=src)))
        if what == 'themes':
            from datetime import timedelta
            try:
                days = min(90, max(1, int(q.get('days', '7'))))
            except ValueError:
                days = 7
            since = (datetime.utcnow() - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')
            return self._send(200, json.dumps(mem.themes(since)))
        return self._send(404, '{"error": "not found"}')

    def _memory_events(self):
        """POST /v1/memory/events: {"events": [...]} or a list; each memory.validate_event. Token:
        EI_MEMORY_TOKEN when set (give it to the other stacks), else the API token."""
        from edge_intelligence import memory
        if not self._authorized_any([os.environ.get('EI_MEMORY_TOKEN', ''), self.server.token]):
            return None
        mem = self._memory()
        if mem is None:
            return None
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            n = -1
        if not 0 < n <= MAX_EVENTS_BYTES:
            return self._send(413, '{"error": "send 1 byte to 512 KB"}')
        if 'application/json' not in (self.headers.get('Content-Type') or ''):
            return self._send(415, '{"error": "Content-Type: application/json"}')
        try:
            body = json.loads(self.rfile.read(n).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, '{"error": "not JSON"}')
        events = body.get('events') if isinstance(body, dict) else body
        if not isinstance(events, list) or not 0 < len(events) <= MAX_EVENTS:
            return self._send(400, json.dumps({'error': 'events: a list of 1 to %d' % MAX_EVENTS}))
        good, bad = [], []
        for i, ev in enumerate(events):
            try:
                good.append(memory.validate_event(ev))
            except ValueError as e:
                bad.append({'index': i, 'error': str(e)[:120]})
        room = mem.external_room()
        if good and room <= 0:
            return self._send(429, json.dumps({'error': 'too many events this hour (%d), try later' % memory.MAX_EXTERNAL_PER_HOUR}),
                              extra={'Retry-After': '600'})
        over = len(good) - room if len(good) > room else 0
        new, updated = mem.add(good[:room]) if good else (0, 0)
        return self._send(200 if good else 400, json.dumps({'stored': new, 'updated': updated, 'refused': bad[:50],
                                                            'over_quota': over}))

    def _ingest(self):
        cfg = self.server.cfg
        if not cfg.data_dir or not cfg.ingest_token:
            return self._send(404, '{"error": "ingest is off (set EI_DATA_DIR and EI_INGEST_TOKEN)"}')
        if not self._authorized(cfg.ingest_token):
            return None
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            n = -1
        if not 0 < n <= MAX_INGEST_BYTES:
            return self._send(413, '{"error": "send 1 byte to 2 MB"}')
        if 'application/json' not in (self.headers.get('Content-Type') or ''):
            return self._send(415, '{"error": "Content-Type: application/json"}')
        try:
            rows = files.validate(json.loads(self.rfile.read(n).decode('utf-8')))
        except (ValueError, UnicodeDecodeError) as e:
            return self._send(400, json.dumps({'error': str(e)[:200]}))
        with self.server.lock:
            count = files.append(cfg.data_dir, rows)
        return self._send(200, json.dumps({'ok': True, 'stored': count}))

    def log_message(self, fmt, *args):
        sys.stderr.write('%s %s\n' % (self.address_string(), fmt % args))


def memory_source_ok(src):
    from edge_intelligence import memory
    return bool(memory.SOURCE_RE.match(src))


def make_server(cfg, bind, port):
    srv = ThreadingHTTPServer((bind, port), Handler)
    srv.token, srv.out_dir, srv.cfg = cfg.api_token, cfg.out_dir, cfg
    srv.lock, srv.wake, srv.last_manual = threading.Lock(), threading.Event(), 0.0
    srv.run_lock = threading.Lock()                        # one analysis at a time: scheduled or by hand
    srv.runs = runs.Runs(cfg, srv.run_lock)
    srv.auth_limiter = authlimit.AuthLimiter(cfg.auth_max_failures, cfg.auth_window_s)
    return srv


def cmd_serve(cfg, _args):
    cfg.require_db()
    if len(cfg.api_token) < 32:
        raise SystemExit('EI_API_TOKEN must be set, at least 32 characters (it signs in to the web view and the API)')
    if cfg.ingest_token and len(cfg.ingest_token) < 32:
        raise SystemExit('EI_INGEST_TOKEN must be at least 32 characters')
    if os.environ.get('EI_MEMORY_TOKEN') and len(os.environ['EI_MEMORY_TOKEN']) < 32:
        raise SystemExit('EI_MEMORY_TOKEN must be at least 32 characters')
    # all interfaces of the container or host; put it behind a firewall or a TLS proxy (docs/STANDALONE.md)
    srv = make_server(cfg, os.environ.get('EI_BIND', '0.0.0.0'), int(os.environ.get('EI_PORT', '8077')))  # nosec B104

    def loop():
        last_narrated = None
        while True:
            now = datetime.utcnow()
            narrate = now.hour == cfg.report_hour_utc and last_narrated != now.date()
            try:
                with srv.lock:
                    pass                                  # wait for an ingest in progress to finish
                with srv.run_lock:
                    report = engine.run(cfg, narrate=narrate)
                engine.save(report, cfg.out_dir)
                if narrate:
                    last_narrated = now.date()
            except Exception as e:                        # noqa: BLE001 - keep serving the last report
                print('run failed: %s' % type(e).__name__, file=sys.stderr)
            try:                                          # 0.3.0: host-guard reports, we recommend, Kev decides
                from edge_intelligence import security
                security.run(cfg)
            except Exception as e:                        # noqa: BLE001 - the fleet report never waits on it
                print('security run failed: %s' % type(e).__name__, file=sys.stderr)
            srv.wake.wait(cfg.interval_min * 60)
            srv.wake.clear()
    threading.Thread(target=loop, daemon=True).start()
    print('edge-intelligence %s serving on %s:%d' % (__version__, *srv.server_address), file=sys.stderr)
    srv.serve_forever()


def cmd_memory(cfg, args):
    """edge-intelligence memory status | sync | similar "TEXT" | themes [--days 7]"""
    from datetime import timedelta
    from edge_intelligence import adapters, memory
    mem = memory.get(cfg.out_dir)
    if args.what == 'sync':
        out = adapters.sync(cfg, mem)
    elif args.what == 'similar':
        if not args.text:
            raise SystemExit('memory similar "TEXT": the text to look up')
        out = mem.similar(args.text, k=max(1, min(20, args.k)))
    elif args.what == 'themes':
        out = mem.themes((datetime.utcnow() - timedelta(days=max(1, min(90, args.days)))).strftime('%Y-%m-%dT%H:%M:%SZ'))
    else:
        out = mem.status()
    print(json.dumps(out, indent=1, default=str))
    return 0


def cmd_quiet(cfg, args):
    """Rank the nodes that are quiet at a local hour (see quiet.py); --json for the full answer."""
    fleet = engine.load(cfg, recent_days=min(args.days, 30))
    r = quiet.rank(fleet, types=args.types.split(',') if args.types else (), local_hour=args.at, hours=args.hours,
                   tz=args.tz, days=args.days, rules=cfg.rules, enabled=cfg.detectors)
    if args.json:
        print(json.dumps(r, indent=1, default=str))
        return 0
    print('Quiet at %02d:00 %s for %d h (UTC hours %s), last %d days, types %s' % (
        r['local_hour'], r['tz'], r['hours'], r['utc_hours'], r['days'], ', '.join(r['types']) or 'all'))
    for x in r['eligible']:
        print('  OK   %-40s cpu %5s%%  peak p90 %5s%%  temp %5s C  online %5s%%  days %d' % (
            x['node'], x['cpu_median'], x['cpu_peak_p90'], x['temp_median'], x['online_pct'], x['days_seen']))
    for x in r['left_out']:
        print('  --   %-40s %s' % (x['node'], '; '.join(x['why_not'])))
    return 0 if r['eligible'] else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog='edge-intelligence', description='The analytical engine of the edge fleet ecosystem')
    ap.add_argument('--version', action='version', version=__version__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--no-narrative', action='store_true')
    r.add_argument('--stdout', action='store_true')
    r.add_argument('--from', dest='date_from', help='a chosen period: first day, YYYY-MM-DD (UTC)')
    r.add_argument('--to', dest='date_to', help='last day, included')
    e = sub.add_parser('evaluate')
    e.add_argument('--days', type=int, default=180)
    q = sub.add_parser('quiet')
    q.add_argument('--types', default='', help='node types, comma separated (default: all)')
    q.add_argument('--at', type=int, default=2, choices=range(24), metavar='HOUR', help='local hour, 0-23 (default 2)')
    q.add_argument('--hours', type=int, default=1, choices=range(1, 9), metavar='N')
    q.add_argument('--tz', default='UTC', help='UTC offset, e.g. +05:30')
    q.add_argument('--days', type=int, default=14, choices=range(7, 57), metavar='DAYS')
    q.add_argument('--json', action='store_true')
    sub.add_parser('serve')
    sub.add_parser('check')
    m = sub.add_parser('memory', help='the memory layer: status, sync, similar TEXT, themes')
    m.add_argument('what', choices=('status', 'sync', 'similar', 'themes'))
    m.add_argument('text', nargs='?', default='')
    m.add_argument('--k', type=int, default=5)
    m.add_argument('--days', type=int, default=7)
    args = ap.parse_args(argv)
    cfg = Config.from_env()
    return {'run': cmd_run, 'evaluate': cmd_evaluate, 'serve': cmd_serve, 'check': cmd_check, 'quiet': cmd_quiet,
            'memory': cmd_memory}[args.cmd](cfg, args)


if __name__ == '__main__':
    sys.exit(main())
