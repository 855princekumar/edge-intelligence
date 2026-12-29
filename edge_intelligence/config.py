"""Settings: a config file for the pipeline, the environment for secrets.

EI_CONFIG points at a TOML file (docs/CONFIG.md, config.example.toml): the
source, the windows, every rule, which detectors and ML parts run, the models,
the schedule and the report's branding. Environment variables override it, and
secrets (database URL, tokens, Kev key) belong in the environment only.
"""
import os
import tomllib
from dataclasses import dataclass, field


def _int(name, default, lo, hi, raw=None):
    raw = os.environ.get(name, '') if raw is None else raw
    try:
        v = int(raw) if raw not in ('', None) else default
    except (TypeError, ValueError):
        raise SystemExit('%s must be a whole number' % name) from None
    if not lo <= v <= hi:
        raise SystemExit('%s must be between %d and %d' % (name, lo, hi))
    return v


@dataclass
class Config:
    database_url: str = ''
    data_dir: str = ''                # standalone: a folder of CSV files (edge_intelligence/files.py)
    ingest_token: str = field(default='', repr=False)   # bearer token for POST /v1/ingest (separate from api_token)
    recent_days: int = 7              # the window being judged
    baseline_days: int = 28           # how the node normally behaves, just before it
    out_dir: str = '/data/reports'
    llm_url: str = ''                 # llama.cpp llama-server (OpenAI-compatible), e.g. http://llm:8080
    llm_model: str = 'local'
    llm_timeout_s: int = 900
    kev_url: str = ''                 # a Kev server (POST /v1/systemone), e.g. http://kev:8009
    kev_api_key: str = field(default='', repr=False)
    kev_timeout_s: int = 300
    api_token: str = field(default='', repr=False)   # bearer token for `serve` (web view and API)
    auth_max_failures: int = 10       # failed token checks from one address within auth_window_s, then 429
    auth_window_s: int = 300
    report_hour_utc: int = 1
    interval_min: int = 60
    rules: dict = field(default_factory=dict)          # overrides of detectors.RULES
    detectors: list = None                             # built-in detectors to run (None: all)
    plugins: list = field(default_factory=list)        # entry point names in the group edge_intelligence.detectors
    ml: dict = field(default_factory=lambda: {'enabled': True, 'clusters': 0, 'forest': True, 'min_faults_for_forest': 6})
    report: dict = field(default_factory=dict)         # branding: organisation, title, prepared_for
    config_path: str = ''

    @classmethod
    def from_env(cls):
        path = os.environ.get('EI_CONFIG', '')
        f = {}
        if path:
            try:
                with open(path, 'rb') as fh:
                    f = tomllib.load(fh)
            except FileNotFoundError:
                raise SystemExit('EI_CONFIG: %s does not exist' % path) from None
            except tomllib.TOMLDecodeError as e:
                raise SystemExit('EI_CONFIG: %s is not valid TOML (%s)' % (path, e)) from None
        c = cls.from_dict(f)
        c.config_path = path
        env = os.environ
        c.database_url = env.get('EI_DATABASE_URL', c.database_url)
        c.data_dir = env.get('EI_DATA_DIR', c.data_dir)
        c.ingest_token = env.get('EI_INGEST_TOKEN', '')
        c.out_dir = env.get('EI_OUT_DIR', c.out_dir)
        c.llm_url = env.get('EI_LLM_URL', c.llm_url).rstrip('/')
        c.llm_model = env.get('EI_LLM_MODEL', c.llm_model)
        c.kev_url = env.get('EI_KEV_URL', c.kev_url).rstrip('/')
        c.kev_api_key = env.get('EI_KEV_API_KEY', '')
        c.api_token = env.get('EI_API_TOKEN', '')
        c.recent_days = _int('EI_RECENT_DAYS', c.recent_days, 1, 30)
        c.baseline_days = _int('EI_BASELINE_DAYS', c.baseline_days, 7, 180)
        c.llm_timeout_s = _int('EI_LLM_TIMEOUT_S', c.llm_timeout_s, 10, 7200)
        c.kev_timeout_s = _int('EI_KEV_TIMEOUT_S', c.kev_timeout_s, 5, 3600)
        c.report_hour_utc = _int('EI_REPORT_HOUR_UTC', c.report_hour_utc, 0, 23)
        c.interval_min = _int('EI_INTERVAL_MIN', c.interval_min, 5, 1440)
        c.auth_max_failures = _int('EI_AUTH_MAX_FAILURES', c.auth_max_failures, 1, 1000)
        c.auth_window_s = _int('EI_AUTH_WINDOW_S', c.auth_window_s, 10, 86400)
        c.check()
        return c

    @classmethod
    def from_dict(cls, f):
        """From a parsed config file. Secrets are refused here: they belong in the environment."""
        for section, keys in (('source', ('database_url',)), ('kev', ('api_key',)), ('serve', ('api_token', 'ingest_token'))):
            for k in keys:
                if (f.get(section) or {}).get(k):
                    raise SystemExit('config file: %s.%s is a secret; set it in the environment instead' % (section, k))
        from edge_intelligence import detectors
        c = cls()
        src, win, llm, kv, sch = (f.get(k) or {} for k in ('source', 'windows', 'llm', 'kev', 'schedule'))
        c.data_dir = src.get('data_dir', '')
        c.out_dir = src.get('out_dir', c.out_dir)
        c.recent_days = _int('windows.recent_days', c.recent_days, 1, 30, win.get('recent_days'))
        c.baseline_days = _int('windows.baseline_days', c.baseline_days, 7, 180, win.get('baseline_days'))
        c.llm_url, c.llm_model = llm.get('url', ''), llm.get('model', c.llm_model)
        c.kev_url = kv.get('url', '')
        c.report_hour_utc = _int('schedule.report_hour_utc', c.report_hour_utc, 0, 23, sch.get('report_hour_utc'))
        c.interval_min = _int('schedule.interval_min', c.interval_min, 5, 1440, sch.get('interval_min'))
        rules = f.get('rules') or {}
        unknown = sorted(set(rules) - set(detectors.RULES))
        if unknown:
            raise SystemExit('config file: unknown rule(s) %s (see docs/CONFIG.md)' % ', '.join(unknown))
        for k, v in rules.items():
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise SystemExit('config file: rules.%s must be a number' % k)
        c.rules = dict(rules)
        det = f.get('detectors') or {}
        if 'enabled' in det:
            bad = sorted(set(det['enabled']) - set(detectors.DETECTORS))
            if bad:
                raise SystemExit('config file: unknown detector(s) %s' % ', '.join(bad))
            c.detectors = list(det['enabled'])
        c.plugins = list(det.get('plugins') or [])
        c.ml = dict(c.ml, **(f.get('ml') or {}))
        c.report = dict(f.get('report') or {})
        return c

    def check(self):
        for name, url in (('llm url', self.llm_url), ('kev url', self.kev_url)):
            if url and not url.startswith(('http://', 'https://')):
                raise SystemExit('%s must start with http:// or https://' % name)

    def require_db(self):
        if not self.database_url and not self.data_dir:
            raise SystemExit('Set EI_DATABASE_URL (EdgeShell: a read-only account on the data lake replica) '
                             'or EI_DATA_DIR (standalone: a folder of CSV files, docs/STANDALONE.md)')
        if self.database_url and self.data_dir:
            raise SystemExit('Set EI_DATABASE_URL or EI_DATA_DIR, not both')

    def plugin_detectors(self):
        """Detector functions from installed packages (entry point group edge_intelligence.detectors)."""
        if not self.plugins:
            return []
        from importlib.metadata import entry_points
        eps = {ep.name: ep for ep in entry_points(group='edge_intelligence.detectors')}
        missing = [p for p in self.plugins if p not in eps]
        if missing:
            raise SystemExit('detector plugin(s) not installed: %s' % ', '.join(missing))
        return [eps[p].load() for p in self.plugins]
