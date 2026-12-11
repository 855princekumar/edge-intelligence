"""edge-intelligence command line.

  edge-intelligence run [--no-narrative] [--stdout]   one run: read, analyse, write the report
  edge-intelligence evaluate [--days 180]             backtest against the faults on the Hardware page
  edge-intelligence serve                             run on a schedule and answer GET /v1/report/latest
  edge-intelligence check                             show the settings (no secrets) and test the database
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

from edge_intelligence import __version__, engine, evaluate, source
from edge_intelligence.config import Config


def cmd_run(cfg, args):
    cfg.require_db()
    report = engine.run(cfg, narrate=not args.no_narrative)
    if args.stdout:
        sys.stdout.write(engine.markdown(report))
    else:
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
    shown = {k: v for k, v in vars(cfg).items() if k not in ('kev_api_key', 'api_token', 'database_url')}
    shown['database'] = 'set' if cfg.database_url else 'NOT SET'
    shown['api_token'] = 'set' if cfg.api_token else 'not set (serve refuses to start)'
    print(json.dumps(shown, indent=1))
    if cfg.database_url:
        f = source.load(source.engine(cfg.database_url), recent_days=cfg.recent_days, baseline_days=cfg.baseline_days)
        print('database ok: %d active node(s), %d with hourly data' % (len(f.nodes), len(f.hourly)))
    return 0


class Handler(BaseHTTPRequestHandler):
    server_version = 'edge-intelligence'
    sys_version = ''

    def _send(self, code, body, ctype='application/json'):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 - the http.server name
        if self.path == '/health':
            return self._send(200, '{"ok": true}')
        auth = self.headers.get('Authorization', '')
        if not hmac.compare_digest(auth.encode(), ('Bearer ' + self.server.token).encode()):
            return self._send(401, '{"error": "unauthorized"}')
        names = {'/v1/report/latest': ('latest.json', 'application/json'),
                 '/v1/report/latest.md': ('latest.md', 'text/markdown; charset=utf-8')}
        if self.path not in names:
            return self._send(404, '{"error": "not found"}')
        fname, ctype = names[self.path]
        try:
            with open(os.path.join(self.server.out_dir, fname), 'rb') as fh:
                return self._send(200, fh.read(), ctype)
        except FileNotFoundError:
            return self._send(404, '{"error": "no report yet"}')

    def log_message(self, fmt, *args):
        sys.stderr.write('%s %s\n' % (self.address_string(), fmt % args))


def cmd_serve(cfg, _args):
    cfg.require_db()
    if len(cfg.api_token) < 32:
        raise SystemExit('EI_API_TOKEN must be set, at least 32 characters (EdgeShell sends it to read the report)')

    def loop():
        last_narrated = None
        while True:
            now = datetime.utcnow()
            narrate = now.hour == cfg.report_hour_utc and last_narrated != now.date()
            try:
                engine.save(engine.run(cfg, narrate=narrate), cfg.out_dir)
                if narrate:
                    last_narrated = now.date()
            except Exception as e:                        # noqa: BLE001 - keep serving the last report
                print('run failed: %s' % type(e).__name__, file=sys.stderr)
            time.sleep(cfg.interval_min * 60)
    threading.Thread(target=loop, daemon=True).start()
    # all interfaces of the container: reached on the stack's private network only (no published port); token required
    srv = ThreadingHTTPServer((os.environ.get('EI_BIND', '0.0.0.0'), int(os.environ.get('EI_PORT', '8077'))), Handler)  # nosec B104
    srv.token, srv.out_dir = cfg.api_token, cfg.out_dir
    print('edge-intelligence %s serving on %s:%d' % (__version__, *srv.server_address), file=sys.stderr)
    srv.serve_forever()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='edge-intelligence', description='The analytical engine of the edge fleet ecosystem')
    ap.add_argument('--version', action='version', version=__version__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--no-narrative', action='store_true')
    r.add_argument('--stdout', action='store_true')
    e = sub.add_parser('evaluate')
    e.add_argument('--days', type=int, default=180)
    sub.add_parser('serve')
    sub.add_parser('check')
    args = ap.parse_args(argv)
    cfg = Config.from_env()
    return {'run': cmd_run, 'evaluate': cmd_evaluate, 'serve': cmd_serve, 'check': cmd_check}[args.cmd](cfg, args)


if __name__ == '__main__':
    sys.exit(main())
