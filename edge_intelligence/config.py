"""Settings, from the environment only (no file with secrets in the image)."""
import os
from dataclasses import dataclass, field


def _int(name, default, lo, hi):
    raw = os.environ.get(name, '')
    try:
        v = int(raw) if raw else default
    except ValueError:
        raise SystemExit('%s must be a whole number' % name) from None
    if not lo <= v <= hi:
        raise SystemExit('%s must be between %d and %d' % (name, lo, hi))
    return v


@dataclass
class Config:
    database_url: str = ''
    recent_days: int = 7              # the window being judged
    baseline_days: int = 28           # how the node normally behaves, just before it
    out_dir: str = '/data/reports'
    llm_url: str = ''                 # llama.cpp llama-server (OpenAI-compatible), e.g. http://llm:8080
    llm_model: str = 'local'
    llm_timeout_s: int = 900
    kev_url: str = ''                 # a Kev server (POST /v1/systemone), e.g. http://kev:8009
    kev_api_key: str = field(default='', repr=False)
    kev_timeout_s: int = 300
    api_token: str = field(default='', repr=False)   # bearer token for `serve` (EdgeShell reads the report)
    report_hour_utc: int = 1
    interval_min: int = 60

    @classmethod
    def from_env(cls):
        c = cls(
            database_url=os.environ.get('EI_DATABASE_URL', ''),
            recent_days=_int('EI_RECENT_DAYS', 7, 1, 30),
            baseline_days=_int('EI_BASELINE_DAYS', 28, 7, 180),
            out_dir=os.environ.get('EI_OUT_DIR', '/data/reports'),
            llm_url=os.environ.get('EI_LLM_URL', '').rstrip('/'),
            llm_model=os.environ.get('EI_LLM_MODEL', 'local'),
            llm_timeout_s=_int('EI_LLM_TIMEOUT_S', 900, 10, 7200),
            kev_url=os.environ.get('EI_KEV_URL', '').rstrip('/'),
            kev_api_key=os.environ.get('EI_KEV_API_KEY', ''),
            kev_timeout_s=_int('EI_KEV_TIMEOUT_S', 300, 5, 3600),
            api_token=os.environ.get('EI_API_TOKEN', ''),
            report_hour_utc=_int('EI_REPORT_HOUR_UTC', 1, 0, 23),
            interval_min=_int('EI_INTERVAL_MIN', 60, 5, 1440),
        )
        for name, url in (('EI_LLM_URL', c.llm_url), ('EI_KEV_URL', c.kev_url)):
            if url and not url.startswith(('http://', 'https://')):
                raise SystemExit('%s must start with http:// or https://' % name)
        return c

    def require_db(self):
        if not self.database_url:
            raise SystemExit('EI_DATABASE_URL is not set (a read-only account on the data lake replica)')
