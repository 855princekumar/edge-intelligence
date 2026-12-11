"""Layer 3: a second opinion from Kev, an open decision model (Apache-2.0,
github.com/jaredpalmer/kev), served locally (POST /v1/systemone).

Kev answers typed questions (yes/no, a score) with calibrated probabilities.
It gets the same computed facts layer 1 used, for every node that showed any
activity, not only the flagged ones, so it can also catch what the statistics
missed. It is redundant on purpose: the report shows where the two agree and
marks where they disagree as DISPUTED, for a person to look at. Kev never
raises or clears a flag on its own, and the run carries on without it when it
is down.
"""
import json
import urllib.error
import urllib.request

QUESTIONS = {
    'supply_failing': {'type': 'noul', 'instructions': 'Is this device\'s power supply failing or too weak for it?'},
    'needs_visit': {'type': 'noul', 'instructions': 'Does this device need a technician to visit it soon?'},
    'overheating': {'type': 'noul', 'instructions': 'Is this device overheating in a way that will harm it or its work?'},
    'health': {'type': 'score', 'instructions': 'How healthy is this device overall?',
               'criteria': ['Healthy', 'Degrading', 'Failing']},
    'data_trust': {'type': 'score', 'instructions': 'How far can the measurements it collected this week be trusted?',
                   'criteria': ['Fully trustworthy', 'Some readings questionable', 'Many readings unreliable']},
}
AGREE_HIGH, AGREE_LOW = 0.7, 0.3


def state_for(features):
    """The facts for one node as plain sentences, written by code from numbers only (no names, no text from
    the node: nothing for a prompt to inject). Kev answers far better from sentences than from key/value
    numbers: measured on Kev-0.8B, 'supply failing' was 0.45 for every node from keys, 0.83 failing against
    0.22 healthy from sentences."""
    f, rd, bd = features, features['recent_days'], features['baseline_days']
    s = ['A field data logger (a single-board computer reading sensors).']
    uv, uvb = f['under_voltage_events_recent'], f['under_voltage_events_baseline']
    if uv:
        s.append('In the last %d days its power supply dropped below the safe voltage %d time(s); in the %d days before, %s.'
                 % (rd, uv, bd, '%d time(s)' % uvb if uvb else 'never'))
    else:
        s.append('In the last %d days it had no power supply problems.' % rd)
    if f.get('lowest_input_volts_recent') is not None:
        s.append('Its lowest supply voltage was %.2f V (5.10 V is normal, under 4.85 V is weak).' % f['lowest_input_volts_recent'])
    hot, hotb, thr = f['hot_minutes_recent'], f['hot_minutes_baseline'], f['throttled_minutes_recent']
    if hot or thr:
        s.append('It was above 70 C for %d minutes (%d in the %d days before), and the firmware slowed its CPU because of '
                 'heat or power for %d minutes.' % (hot, hotb, bd, thr))
    if f.get('peak_temperature_c_recent') is not None:
        s.append('Peak temperature %.0f C.' % f['peak_temperature_c_recent'])
    up, upb = f['uptime_percent_recent'], f['uptime_percent_baseline']
    if up is not None:
        s.append('It was up %.1f %% of the time%s, with %d reboot(s) (%d before).' % (
            up, ' (usually %.1f %%)' % upb if upb is not None else '', f['reboots_recent'], f['reboots_baseline']))
    if f.get('disk_percent_now') is not None:
        s.append('Its disk is %.0f %% full.' % f['disk_percent_now'])
    return ' '.join(s)


def ask(url, api_key, state, timeout):
    if not url.startswith(('http://', 'https://')):
        raise ValueError('Kev URL must be http(s)')
    body = json.dumps({'state': state, 'model': 'kev-latest', 'questions': QUESTIONS}).encode()
    req = urllib.request.Request(url + '/v1/systemone', data=body, method='POST',  # noqa: S310 - http(s) checked above
                                 headers={'Content-Type': 'application/json',
                                          **({'Authorization': 'Bearer ' + api_key} if api_key else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310  # nosec B310 - http(s) checked above
        data = json.loads(r.read().decode('utf-8'))
    out = {}
    for qid, q in QUESTIONS.items():
        a = (data.get('answers') or {}).get(qid) or {}
        if q['type'] == 'noul' and isinstance(a.get('noul'), (int, float)):
            out[qid] = round(float(a['noul']), 3)
        elif q['type'] == 'score' and isinstance(a.get('score'), (int, float)):
            out[qid] = {'score': round(float(a['score']), 3), 'confidence': a.get('confidence'),
                        'label': q['criteria'][min(len(q['criteria']) - 1, max(0, round(float(a['score']))))]}
    return out


def second_opinion(cfg, features_by_node):
    """{node_id: answers} for every node, or ({}, reason) when Kev is not set up or not reachable."""
    if not cfg.kev_url:
        return {}, 'Kev is not set up (EI_KEV_URL)'
    out, errors = {}, 0
    for nid, feats in features_by_node.items():
        try:
            out[nid] = ask(cfg.kev_url, cfg.kev_api_key, state_for(feats), cfg.kev_timeout_s)
        except (urllib.error.URLError, OSError, ValueError, TimeoutError):
            errors += 1
            if errors >= 3 and not out:
                return {}, 'Kev did not answer (%s)' % cfg.kev_url
    return out, None if not errors else '%d node(s) without an answer from Kev' % errors


def reconcile(findings, opinions):
    """Per node: agree, disputed (statistics only), or disputed (Kev only)."""
    flagged = {}
    for f in findings:
        flagged.setdefault(f.node_id, set()).add(f.kind)
    result = {}
    for nid, ans in opinions.items():
        kinds = flagged.get(nid, set())
        notes = []
        for kev_q, stat_kinds in (('supply_failing', {'power', 'power-trend'}), ('overheating', {'thermal', 'throttling'})):
            p = ans.get(kev_q)
            if p is None:
                continue
            stats = bool(kinds & stat_kinds)
            if stats and p >= AGREE_HIGH:
                notes.append({'question': kev_q, 'verdict': 'agree', 'kev_probability': p})
            elif stats and p <= AGREE_LOW:
                notes.append({'question': kev_q, 'verdict': 'disputed', 'by': 'statistics only', 'kev_probability': p})
            elif stats:
                notes.append({'question': kev_q, 'verdict': 'uncertain', 'kev_probability': p})   # Kev not sure either way
            elif p >= AGREE_HIGH:
                notes.append({'question': kev_q, 'verdict': 'disputed', 'by': 'Kev only', 'kev_probability': p})
        result[nid] = notes
    return result
