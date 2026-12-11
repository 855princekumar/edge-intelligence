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
    """The facts for one node, labelled, numbers only (no names: nothing for a prompt to inject)."""
    return {'device': 'single-board computer collecting sensor data in the field',
            'period': 'last %d days compared with the %d days before' % (features['recent_days'], features['baseline_days']),
            'facts': {k: v for k, v in features.items() if k not in ('recent_days', 'baseline_days')}}


def ask(url, api_key, state, timeout):
    if not url.startswith(('http://', 'https://')):
        raise ValueError('Kev URL must be http(s)')
    body = json.dumps({'state': state, 'model': 'kev-latest', 'questions': QUESTIONS}).encode()
    req = urllib.request.Request(url + '/v1/systemone', data=body, method='POST',  # noqa: S310 - http(s) checked above
                                 headers={'Content-Type': 'application/json',
                                          **({'Authorization': 'Bearer ' + api_key} if api_key else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the operator's own Kev URL, http(s) checked in config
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
            if stats and p < AGREE_LOW:
                notes.append({'question': kev_q, 'verdict': 'disputed', 'by': 'statistics only', 'kev_probability': p})
            elif not stats and p >= AGREE_HIGH:
                notes.append({'question': kev_q, 'verdict': 'disputed', 'by': 'Kev only', 'kev_probability': p})
            elif stats or p >= AGREE_HIGH:
                notes.append({'question': kev_q, 'verdict': 'agree', 'kev_probability': p})
        result[nid] = notes
    return result
