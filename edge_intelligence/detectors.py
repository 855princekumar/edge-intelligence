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
P_ALERT = 0.01                      # a rise this unlikely by chance is reported
TREND_DAYS = 14                     # voltage trend: the last two weeks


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
                    'temp_max': hi('temp_max'), 'disk_max': hi('disk_max'), 'input_volts_min': lo('input_volts_min'),
                    'core_volts_min': lo('core_volts_min')})
    return out


def _present(days):
    return [d for d in days if d and d['samples']]


# ------------------------------------------------------------------ detectors
def detect(fleet, recent_days, baseline_days):
    found = []
    for nid, node in sorted(fleet.nodes.items(), key=lambda x: x[1]['name']):
        rows = fleet.hourly.get(nid, [])
        base = daily(rows, fleet.start, baseline_days)
        rec = daily(rows, fleet.split, recent_days)
        name = node['name']
        found += _power(nid, name, fleet, base, rec, recent_days, baseline_days)
        found += _thermal(nid, name, fleet, base, rec, recent_days, baseline_days)
        found += _availability(nid, name, base, rec, recent_days, baseline_days)
        found += _storage(nid, name, base + rec, baseline_days)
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
        rising = p < P_ALERT and len(r_ev) >= 2
        sev = CRITICAL if (rising and len(r_ev) >= 3) or (lows and min(lows) < 4.6) else WARNING
        out.append(Finding(nid, name, 'power', sev, round(max(1 - p, 0.5) if rising else 0.5, 3),
                           'Supply too weak: %d under-voltage event(s) in %d days%s' % (
                               len(r_ev), rd, ', more often than before' if rising else ''),
                           {'events_recent': len(r_ev), 'brief_dips_recent': dips, 'events_baseline': len(b_ev),
                            'per_day_recent': round(r_rate, 3), 'per_day_baseline': round(b_rate, 3),
                            'p_value': round(p, 5), 'lowest_input_volts': min(lows) if lows else None}))
    # the trend of the last TREND_DAYS only: a supply that starts sinking is a recent change, and a line
    # through weeks of steady readings would hide it
    allv = _days_all(base, rec)
    pts = [(i, d['input_volts_min']) for i, d in enumerate(allv) if i >= len(allv) - TREND_DAYS and d and d.get('input_volts_min')]
    if len(pts) >= 7:
        slope, icept = theil_sen(pts)
        last = pts[-1][0]
        now_v = slope * last + icept
        if slope is not None and slope < -0.005 and now_v < 4.85:
            days_to = (now_v - 4.63) / -slope if now_v > 4.63 else 0
            out.append(Finding(nid, name, 'power-trend', WARNING if days_to > 7 else CRITICAL,
                               round(min(1.0, 0.6 + (-slope) * 20), 3),
                               'Supply voltage falling about %.3f V a day; at this rate it reaches the 4.63 V '
                               'under-voltage level in about %d day(s)' % (-slope, round(days_to)),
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
        rising = p < P_ALERT
        peaks = [c['peak'] for c in fleet.thermal.get(nid, []) if c['started_at'] >= fleet.split and c.get('peak')]
        sev = WARNING if rising or r_hot >= 60 else INFO
        out.append(Finding(nid, name, 'thermal', sev, round(1 - p if rising else 0.4, 3),
                           'Hot (70 degrees C and over) for %d min in %d days%s' % (r_hot, rd, ', more than usual' if rising else ''),
                           {'hot_minutes_recent': r_hot, 'hot_minutes_baseline': b_hot, 'p_value': round(p, 5),
                            'peak_c': max(peaks) if peaks else None, 'per_day_recent': round(r_rate, 1),
                            'per_day_baseline': round(b_rate, 1)}))
    rt = [d['temp_max'] for d in rp if d['temp_max'] is not None]
    bt = [d['temp_max'] for d in bp if d['temp_max'] is not None]
    if len(rt) >= 3 and len(bt) >= 7:
        rm, bm = statistics.median(rt), statistics.median(bt)
        if rm - bm >= 5:
            out.append(Finding(nid, name, 'thermal', INFO, round(min(1.0, (rm - bm) / 15), 3),
                               'Running hotter: daily peak %.1f degrees C, usually %.1f' % (rm, bm),
                               {'daily_peak_median_recent': rm, 'daily_peak_median_baseline': bm}))
    r_thr = sum(d['throttled'] for d in rp)
    if r_thr:
        b_thr = sum(d['throttled'] for d in bp)
        p, _, _ = rate_rise(r_thr, rd, b_thr, bd)
        out.append(Finding(nid, name, 'throttling', WARNING if r_thr >= 30 or p < P_ALERT else INFO,
                           round(1 - p if p < P_ALERT else 0.4, 3),
                           'The firmware slowed the CPU for %d min in %d days (readings may be late or missing)' % (r_thr, rd),
                           {'throttled_minutes_recent': r_thr, 'throttled_minutes_baseline': b_thr, 'p_value': round(p, 5)}))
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
        floor = m - max(3 * MAD_SCALE * dv, 0.02)
        if ru < floor:
            out.append(Finding(nid, name, 'availability', CRITICAL if ru < m - 0.2 else WARNING,
                               round(min(1.0, (m - ru) * 5), 3),
                               'Up %.1f %% of the time, usually %.1f %%' % (ru * 100, m * 100),
                               {'uptime_recent_percent': round(ru * 100, 2), 'uptime_usual_percent': round(m * 100, 2),
                                'usual_spread_percent': round(MAD_SCALE * dv * 100, 2)}))
    r_rb, b_rb = sum(d['reboots'] for d in rp), sum(d['reboots'] for d in bp)
    if r_rb >= 2:
        p, r_rate, b_rate = rate_rise(r_rb, rd, b_rb, bd)
        if p < P_ALERT or r_rb >= 3:
            out.append(Finding(nid, name, 'reboots', WARNING, round(1 - p if p < P_ALERT else 0.5, 3),
                               '%d reboots in %d days%s' % (r_rb, rd, ', more than usual' if p < P_ALERT else ''),
                               {'reboots_recent': r_rb, 'reboots_baseline': b_rb, 'p_value': round(p, 5)}))
    return out


def _storage(nid, name, days, recent_from):
    pts = [(i, d['disk_max']) for i, d in enumerate(days) if d and d.get('disk_max') is not None]
    if len(pts) < 7 or pts[-1][0] < recent_from:
        return []                                   # nothing read lately: an old trend says nothing now
    last_x, last_v = pts[-1]
    slope, _ = theil_sen(pts)
    if last_v >= 95:
        return [Finding(nid, name, 'storage', CRITICAL, 0.95, 'Disk %.0f %% full' % last_v, {'disk_percent': last_v})]
    if slope and slope > 0.05:
        days_left = (95 - last_v) / slope
        if days_left <= 30:
            return [Finding(nid, name, 'storage', WARNING if days_left > 7 else CRITICAL,
                            round(min(1.0, 0.5 + 15 / max(days_left, 1)), 3),
                            'Disk %.0f %% full and filling %.2f %% a day: 95 %% in about %d day(s)' % (last_v, slope, round(days_left)),
                            {'disk_percent': last_v, 'growth_percent_per_day': round(slope, 3),
                             'days_to_95_percent': round(days_left, 1)})]
    if last_v >= 90:
        return [Finding(nid, name, 'storage', WARNING, 0.7, 'Disk %.0f %% full' % last_v, {'disk_percent': last_v})]
    return []
