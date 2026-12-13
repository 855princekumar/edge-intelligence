"""Layer 1: the statistics. Every finding compares a node with ITS OWN recent
past (the baseline window just before the recent one), so a node that always
runs warm is not flagged for being warm, only for getting worse.

  power        under-voltage events and dips, and whether they come more often
               (exact Poisson test against the node's own baseline rate); the
               lowest supply voltage trending down over the last two weeks
               (Theil-Sen slope)
  thermal      hot minutes coming more often; running hotter than usual
  throttling   the firmware slowing the CPU
  availability uptime below the node's own normal (median and MAD), reboots
               coming more often
  storage      the disk filling: the days left until 95 %, from the trend (recent readings only)
  silent       no readings at all in the recent window, though it reported before

Every finding carries the numbers that raised it (`evidence`), a severity and
a score from 0 to 1. Nothing here guesses: with too little data a detector
stays silent.
"""
import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import timedelta

CRITICAL, WARNING, INFO = 'critical', 'warning', 'info'
RANK = {CRITICAL: 0, WARNING: 1, INFO: 2}
MAD_SCALE = 1.4826
# Every threshold, in one place. config.toml [rules] overrides any of them (docs/CONFIG.md).
RULES = {
    'p_alert': 0.01,                 # a rise this unlikely by chance is reported (Poisson tail)
    'trend_days': 14,                # supply voltage trend: the last two weeks
    'volts_weak': 4.85,              # input volts: under this the supply is weak
    'volts_under': 4.63,             # the Raspberry Pi firmware's under-voltage level
    'volts_critical': 4.60,          # an event this low is critical
    'volts_slope_per_day': -0.005,   # a falling trend steeper than this is reported
    'hot_minutes_warning': 60,       # hot minutes in the recent window that make a warning
    'hotter_by_c': 5,                # daily peak this much over its usual: running hotter
    'throttled_minutes_warning': 30,
    'uptime_min_drop': 0.02,         # uptime must fall at least this much (and 3 MADs) below normal
    'reboots_warning': 3,
    'disk_critical': 95, 'disk_warning': 90, 'disk_days_left': 30, 'disk_growth_per_day': 0.05,
    'peripheral_events_warning': 3,  # peripheral disconnects or errors in the recent window
}
R = dict(RULES)                      # the rules of the current run (set by detect)


@dataclass
class Finding:
    node_id: int
    node_name: str
    kind: str                        # power, power-trend, thermal, throttling, availability, reboots, storage
    severity: str
    score: float                     # 0..1, how sure and how bad
    title: str
    evidence: dict = field(default_factory=dict)

    def as_dict(self):
        return asdict(self)


# ------------------------------------------------------------------ statistics
def poisson_sf(k, lam):
    """P(X >= k) for X ~ Poisson(lam), exactly (stable for the small counts we see)."""
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    term = math.exp(-lam)
    cdf = term
    for i in range(1, k):
        term *= lam / i
        cdf += term
    return max(0.0, min(1.0, 1.0 - cdf))


def rate_rise(recent, recent_days, base, base_days):
    """(p, recent per day, baseline per day): is the recent count a real rise over the baseline?
    The baseline gets half an event of prior, so 'never before' is not 'impossible'."""
    lam = (base + 0.5) / base_days * recent_days
    return poisson_sf(int(recent), lam), recent / recent_days, base / base_days


def theil_sen(points):
    """Median of pairwise slopes: robust to a few wild readings. points: [(x, y)]."""
    slopes = [(y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(points) for x2, y2 in points[i + 1:] if x2 != x1]
    if not slopes:
        return None, None
    s = statistics.median(slopes)
    b = statistics.median(y - s * x for x, y in points)
    return s, b


def mad(values):
    m = statistics.median(values)
    return m, statistics.median(abs(v - m) for v in values)


# ------------------------------------------------------------------ features
def daily(rows, start, days):
    """Per-day sums and extremes from hourly rows, for the days [start, start + days)."""
    out = []
    for d in range(days):
        a, b = start + timedelta(days=d), start + timedelta(days=d + 1)
        hrs = [r for r in rows if a <= r['hour'] < b]
        if not hrs:
            out.append(None)
            continue
        s = sum(r['samples'] or 0 for r in hrs)

        def tot(k, hrs=hrs):
            return sum((r.get(k) or 0) for r in hrs)

        def lo(k, hrs=hrs):
            v = [r[k] for r in hrs if r.get(k) is not None]
            return min(v) if v else None

        def hi(k, hrs=hrs):
            v = [r[k] for r in hrs if r.get(k) is not None]
            return max(v) if v else None
        out.append({'day': d, 'samples': s, 'up': tot('online'), 'reboots': tot('reboots'),
                    'hot': tot('temp_hot'), 'throttled': tot('throttled'), 'under_voltage': tot('under_voltage'),
                    # throttling in hours without under-voltage: a Pi's firmware also slows the CPU when the
                    # supply sags, so throttling during under-voltage is the power problem, counted there
                    'throttled_alone': sum(max(0, (r.get('throttled') or 0) - (r.get('under_voltage') or 0)) for r in hrs),
                    'temp_max': hi('temp_max'), 'disk_max': hi('disk_max'), 'input_volts_min': lo('input_volts_min'),
                    'core_volts_min': lo('core_volts_min')})
    return out


def _present(days):
    return [d for d in days if d and d['samples']]


# ------------------------------------------------------------------ detectors
DETECTORS = ('power', 'thermal', 'availability', 'storage', 'peripherals')


def detect(fleet, recent_days, baseline_days, rules=None, enabled=None, plugins=None):
    """All findings for the fleet. rules: overrides of RULES; enabled: which built-in detectors run (all by
    default); plugins: extra detector functions f(fleet, recent_days, baseline_days, rules) -> [Finding]."""
    global R
    R = dict(RULES, **(rules or {}))
    on = set(DETECTORS if enabled is None else enabled)
    found = []
    for nid, node in sorted(fleet.nodes.items(), key=lambda x: x[1]['name']):
        rows = fleet.hourly.get(nid, [])
        base = daily(rows, fleet.start, baseline_days)
        rec = daily(rows, fleet.split, recent_days)
        name = node['name']
        if 'power' in on:
            found += _power(nid, name, fleet, base, rec, recent_days, baseline_days)
        if 'thermal' in on:
            found += _thermal(nid, name, fleet, base, rec, recent_days, baseline_days)
        if 'availability' in on:
            found += _availability(nid, name, base, rec, recent_days, baseline_days)
        if 'storage' in on:
            found += _storage(nid, name, base + rec, baseline_days)
        if 'peripherals' in on:
            found += _peripherals(nid, name, fleet, recent_days, baseline_days)
    for plugin in plugins or ():
        found += list(plugin(fleet, recent_days, baseline_days, R))
    found.sort(key=lambda f: (RANK[f.severity], -f.score, f.node_name, f.kind))
    return found


def _power(nid, name, fleet, base, rec, rd, bd):
    out = []
    ev = fleet.power.get(nid, [])
    r_ev = [e for e in ev if e['started_at'] >= fleet.split]
    b_ev = [e for e in ev if e['started_at'] < fleet.split]
    if r_ev:
        p, r_rate, b_rate = rate_rise(len(r_ev), rd, len(b_ev), bd)
        dips = sum(1 for e in r_ev if e['kind'] == 'brief dip')
        lows = [e['min_input_volts'] for e in r_ev if e.get('min_input_volts')]
        rising = p < R['p_alert'] and len(r_ev) >= 2
        sev = CRITICAL if (rising and len(r_ev) >= 3) or (lows and min(lows) < R['volts_critical']) else WARNING
        out.append(Finding(nid, name, 'power', sev, round(max(1 - p, 0.5) if rising else 0.5, 3),
                           'Supply too weak: %d under-voltage event(s) in %d days%s' % (
                               len(r_ev), rd, ', more often than before' if rising else ''),
                           {'events_recent': len(r_ev), 'brief_dips_recent': dips, 'events_baseline': len(b_ev),
                            'per_day_recent': round(r_rate, 3), 'per_day_baseline': round(b_rate, 3),
                            'p_value': round(p, 5), 'lowest_input_volts': min(lows) if lows else None}))
    else:
        # no event on record (a source that keeps only readings): the minutes the readings say under-voltage
        rp, bp = _present(rec), _present(base)
        r_uv, b_uv = sum(d['under_voltage'] for d in rp), sum(d['under_voltage'] for d in bp)
        if r_uv:
            p, r_rate, b_rate = rate_rise(r_uv, rd, b_uv, bd)
            rising = p < R['p_alert']
            days_with = sum(1 for d in rp if d['under_voltage'])
            lows = [d['input_volts_min'] for d in rp if d['input_volts_min'] is not None]
            sev = CRITICAL if rising and days_with >= 3 else WARNING
            out.append(Finding(nid, name, 'power', sev, round(1 - p if rising else 0.5, 3),
                               'Supply too weak: under-voltage for %d min on %d of the last %d days%s' % (
                                   r_uv, days_with, rd, ', more than before' if rising else ''),
                               {'under_voltage_minutes_recent': r_uv, 'under_voltage_minutes_baseline': b_uv,
                                'days_with_under_voltage': days_with, 'p_value': round(p, 5),
                                'lowest_input_volts': min(lows) if lows else None}))
    # the trend of the last TREND_DAYS only: a supply that starts sinking is a recent change, and a line
    # through weeks of steady readings would hide it
    allv = _days_all(base, rec)
    pts = [(i, d['input_volts_min']) for i, d in enumerate(allv) if i >= len(allv) - R['trend_days'] and d and d.get('input_volts_min')]
    if len(pts) >= 7:
        slope, icept = theil_sen(pts)
        last = pts[-1][0]
        now_v = slope * last + icept
        if slope is not None and slope < R['volts_slope_per_day'] and now_v < R['volts_weak']:
            days_to = (now_v - R['volts_under']) / -slope if now_v > R['volts_under'] else 0
            out.append(Finding(nid, name, 'power-trend', WARNING if days_to > 7 else CRITICAL,
                               round(min(1.0, 0.6 + (-slope) * 20), 3),
                               'Supply voltage falling about %.3f V a day; at this rate it reaches the %.2f V '
                               'under-voltage level in about %d day(s)' % (-slope, R['volts_under'], round(days_to)),
                               {'slope_v_per_day': round(slope, 4), 'estimated_now_v': round(now_v, 3),
                                'days_to_under_voltage': round(days_to, 1), 'days_with_readings': len(pts)}))
    return out


def _days_all(base, rec):
    return list(base) + list(rec)


def _thermal(nid, name, fleet, base, rec, rd, bd):
    out = []
    rp, bp = _present(rec), _present(base)
    r_hot, b_hot = sum(d['hot'] for d in rp), sum(d['hot'] for d in bp)
    if r_hot:
        p, r_rate, b_rate = rate_rise(r_hot, rd, b_hot, bd)
        rising = p < R['p_alert']
        peaks = [c['peak'] for c in fleet.thermal.get(nid, []) if c['started_at'] >= fleet.split and c.get('peak')]
        sev = WARNING if rising or r_hot >= R['hot_minutes_warning'] else INFO
        out.append(Finding(nid, name, 'thermal', sev, round(1 - p if rising else 0.4, 3),
                           'Hot (70 degrees C and over) for %d min in %d days%s' % (r_hot, rd, ', more than usual' if rising else ''),
                           {'hot_minutes_recent': r_hot, 'hot_minutes_baseline': b_hot, 'p_value': round(p, 5),
                            'peak_c': max(peaks) if peaks else None, 'per_day_recent': round(r_rate, 1),
                            'per_day_baseline': round(b_rate, 1)}))
    rt = [d['temp_max'] for d in rp if d['temp_max'] is not None]
    bt = [d['temp_max'] for d in bp if d['temp_max'] is not None]
    if len(rt) >= 3 and len(bt) >= 7:
        rm, bm = statistics.median(rt), statistics.median(bt)
        if rm - bm >= R['hotter_by_c']:
            out.append(Finding(nid, name, 'thermal', INFO, round(min(1.0, (rm - bm) / 15), 3),
                               'Running hotter: daily peak %.1f degrees C, usually %.1f' % (rm, bm),
                               {'daily_peak_median_recent': rm, 'daily_peak_median_baseline': bm}))
    r_thr = sum(d.get('throttled_alone', d['throttled']) for d in rp)
    if r_thr:
        b_thr = sum(d.get('throttled_alone', d['throttled']) for d in bp)
        with_uv = sum(d['throttled'] for d in rp) - r_thr
        p, _, _ = rate_rise(r_thr, rd, b_thr, bd)
        out.append(Finding(nid, name, 'throttling', WARNING if r_thr >= R['throttled_minutes_warning'] or p < R['p_alert'] else INFO,
                           round(1 - p if p < R['p_alert'] else 0.4, 3),
                           'The firmware slowed the CPU for %d min in %d days without under-voltage '
                           '(heat or load; readings may be late or missing)' % (r_thr, rd),
                           {'throttled_minutes_recent': r_thr, 'throttled_minutes_baseline': b_thr, 'p_value': round(p, 5),
                            'throttled_minutes_during_under_voltage': with_uv}))
    return out


def _availability(nid, name, base, rec, rd, bd):
    out = []
    rp, bp = _present(rec), _present(base)
    if not rp and bp:
        last = max(d['day'] for d in bp)
        return [Finding(nid, name, 'silent', WARNING, 0.8,
                        'No readings at all in the last %d days (it reported until %d day(s) before that)' % (rd, bd - 1 - last),
                        {'days_without_readings': rd, 'baseline_days_with_readings': len(bp)})]
    if len(rp) >= 2 and len(bp) >= 7:
        bu = [d['up'] / d['samples'] for d in bp]
        ru = sum(d['up'] for d in rp) / sum(d['samples'] for d in rp)
        m, dv = mad(bu)
        floor = m - max(3 * MAD_SCALE * dv, R['uptime_min_drop'])
        if ru < floor:
            out.append(Finding(nid, name, 'availability', CRITICAL if ru < m - 0.2 else WARNING,
                               round(min(1.0, (m - ru) * 5), 3),
                               'Up %.1f %% of the time, usually %.1f %%' % (ru * 100, m * 100),
                               {'uptime_recent_percent': round(ru * 100, 2), 'uptime_usual_percent': round(m * 100, 2),
                                'usual_spread_percent': round(MAD_SCALE * dv * 100, 2)}))
    r_rb, b_rb = sum(d['reboots'] for d in rp), sum(d['reboots'] for d in bp)
    if r_rb >= 2:
        p, r_rate, b_rate = rate_rise(r_rb, rd, b_rb, bd)
        if p < R['p_alert'] or r_rb >= R['reboots_warning']:
            out.append(Finding(nid, name, 'reboots', WARNING, round(1 - p if p < R['p_alert'] else 0.5, 3),
                               '%d reboots in %d days%s' % (r_rb, rd, ', more than usual' if p < R['p_alert'] else ''),
                               {'reboots_recent': r_rb, 'reboots_baseline': b_rb, 'p_value': round(p, 5)}))
    return out


def _storage(nid, name, days, recent_from):
    pts = [(i, d['disk_max']) for i, d in enumerate(days) if d and d.get('disk_max') is not None]
    if len(pts) < 7 or pts[-1][0] < recent_from:
        return []                                   # nothing read lately: an old trend says nothing now
    last_x, last_v = pts[-1]
    slope, _ = theil_sen(pts)
    if last_v >= R['disk_critical']:
        return [Finding(nid, name, 'storage', CRITICAL, 0.95, 'Disk %.0f %% full' % last_v, {'disk_percent': last_v})]
    if slope and slope > R['disk_growth_per_day']:
        days_left = (R['disk_critical'] - last_v) / slope
        if days_left <= R['disk_days_left']:
            return [Finding(nid, name, 'storage', WARNING if days_left > 7 else CRITICAL,
                            round(min(1.0, 0.5 + 15 / max(days_left, 1)), 3),
                            'Disk %.0f %% full and filling %.2f %% a day: 95 %% in about %d day(s)' % (last_v, slope, round(days_left)),
                            {'disk_percent': last_v, 'growth_percent_per_day': round(slope, 3),
                             'days_to_95_percent': round(days_left, 1)})]
    if last_v >= R['disk_warning']:
        return [Finding(nid, name, 'storage', WARNING, 0.7, 'Disk %.0f %% full' % last_v, {'disk_percent': last_v})]
    return []


# Device events that are a problem (EdgeShell 1.25.0 also records connect, recovered, moved, ...: context only).
# An event without a kind (CSV files, older EdgeShell) counts, as before.
PROBLEMS = {'disconnect', 'timeout', 'replug', 'renamed', 'swapped', 'error', 'crc', '', None}
HARDWARE_BUSES = {'board', 'storage', 'network', 'os'}


def _peripherals(nid, name, fleet, rd, bd):
    """USB, serial, LAN or GPIO devices on the node: disconnects and errors coming more often (Poisson), per device.
    A root file system gone read-only (a failing SD card) is critical on its own."""
    out = []
    by_dev = {}
    for e in fleet.peripherals.get(nid, []):
        if e['bus'] == 'storage' and e.get('kind') == 'read-only' and e['at'] >= fleet.split:
            out.append(Finding(nid, name, 'storage', CRITICAL, 0.95,
                               'The root file system went read-only: the SD card or disk is failing',
                               {'device': e['device'], 'at': e['at'].isoformat() + 'Z'}))
            continue
        if e['bus'] in HARDWARE_BUSES or e.get('kind') not in PROBLEMS:
            continue
        by_dev.setdefault((e['bus'], e['device']), []).append(e)
    for (bus, dev), evs in sorted(by_dev.items()):
        rec = sum(e['count'] for e in evs if e['at'] >= fleet.split)
        base = sum(e['count'] for e in evs if e['at'] < fleet.split)
        if not rec:
            continue
        p, r_rate, b_rate = rate_rise(rec, rd, base, bd)
        if p < R['p_alert'] or rec >= R['peripheral_events_warning']:
            out.append(Finding(nid, name, 'peripheral', WARNING if p < R['p_alert'] else INFO,
                               round(1 - p if p < R['p_alert'] else 0.4, 3),
                               '%s device %s: %d disconnect(s), re-plug(s) or error(s) in %d days%s' % (
                                   bus.upper(), dev, rec, rd, ', more than usual' if p < R['p_alert'] else ''),
                               {'bus': bus, 'device': dev, 'events_recent': rec, 'events_baseline': base,
                                'p_value': round(p, 5), 'per_day_recent': round(r_rate, 2),
                                'per_day_baseline': round(b_rate, 2)}))
    return out
