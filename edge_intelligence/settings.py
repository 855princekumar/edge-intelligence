"""The pipeline settings the web view can show and change: rules, detectors, ML, windows, report branding.
Never a secret, a source or a model URL (those stay in the environment or the file, set by an operator)."""
import os
import tomllib

from edge_intelligence import detectors

EDITABLE = ('windows', 'rules', 'detectors', 'ml', 'report')
TEXT_MAX = 120


def current(cfg):
    return {'path': cfg.config_path, 'writable': bool(cfg.config_path) and _writable(cfg.config_path),
            'windows': {'recent_days': cfg.recent_days, 'baseline_days': cfg.baseline_days},
            'rules': dict(detectors.RULES, **cfg.rules), 'defaults': dict(detectors.RULES),
            'detectors': {'enabled': list(cfg.detectors) if cfg.detectors is not None else list(detectors.DETECTORS),
                          'all': list(detectors.DETECTORS)},
            'ml': dict(cfg.ml), 'report': dict(cfg.report)}


def _writable(path):
    return os.access(path, os.W_OK) if os.path.exists(path) else os.access(os.path.dirname(os.path.abspath(path)), os.W_OK)


def clean(body):
    """The editable part of a settings change, type-checked; raises ValueError."""
    if not isinstance(body, dict) or set(body) - set(EDITABLE):
        raise ValueError('only %s can be changed here' % ', '.join(EDITABLE))
    out = {}
    if 'windows' in body:
        w = body['windows']
        out['windows'] = {k: int(w[k]) for k in ('recent_days', 'baseline_days') if k in w}
    if 'rules' in body:
        r = body['rules']
        if not isinstance(r, dict) or set(r) - set(detectors.RULES):
            raise ValueError('unknown rule')
        out['rules'] = {k: float(v) if isinstance(detectors.RULES[k], float) else int(v) for k, v in r.items()}
    if 'detectors' in body:
        en = body['detectors'].get('enabled', [])
        if not isinstance(en, list) or set(en) - set(detectors.DETECTORS):
            raise ValueError('unknown detector')
        out['detectors'] = {'enabled': [d for d in detectors.DETECTORS if d in en]}
    if 'ml' in body:
        m = body['ml']
        out['ml'] = {'enabled': bool(m.get('enabled', True)), 'forest': bool(m.get('forest', True)),
                     'clusters': int(m.get('clusters', 0)), 'min_faults_for_forest': int(m.get('min_faults_for_forest', 6))}
        if not 0 <= out['ml']['clusters'] <= 10 or not 3 <= out['ml']['min_faults_for_forest'] <= 1000:
            raise ValueError('ml: clusters 0 to 10, min_faults_for_forest 3 to 1000')
    if 'report' in body:
        rp = body['report']
        out['report'] = {k: str(rp[k]).strip()[:TEXT_MAX] for k in ('organisation', 'title', 'prepared_for') if rp.get(k)}
    return out


def _toml_value(v):
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return '[' + ', '.join(_toml_value(x) for x in v) + ']'
    s = str(v).replace('\\', '\\\\').replace('"', '\\"')
    return '"' + ''.join(ch for ch in s if ch >= ' ') + '"'


def dump(data):
    lines = ['# edge-intelligence settings (docs/CONFIG.md). Secrets belong in the environment, not here.', '']
    for section, values in data.items():
        if not isinstance(values, dict) or not values:
            continue
        lines.append('[%s]' % section)
        lines += ['%s = %s' % (k, _toml_value(v)) for k, v in values.items()]
        lines.append('')
    return '\n'.join(lines)


def save(cfg, change):
    """Merge a cleaned change into the config file, check the whole file loads, write it, and apply it."""
    from edge_intelligence.config import Config
    if not cfg.config_path:
        raise PermissionError('set EI_CONFIG to a writable file to change settings from the web view')
    old = {}
    if os.path.exists(cfg.config_path):
        with open(cfg.config_path, 'rb') as fh:
            old = tomllib.load(fh)
    merged = dict(old)
    for k, v in change.items():
        merged[k] = dict(old.get(k) or {}, **v) if k != 'detectors' else dict(old.get(k) or {}, **v)
    new = Config.from_dict(merged)                       # the same checks as at start (raises SystemExit)
    tmp = cfg.config_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(dump(merged))
    os.replace(tmp, cfg.config_path)
    cfg.rules, cfg.detectors, cfg.ml, cfg.report = new.rules, new.detectors, new.ml, new.report
    cfg.recent_days, cfg.baseline_days = new.recent_days, new.baseline_days
    return current(cfg)
