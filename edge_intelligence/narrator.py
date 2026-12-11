"""Layer 2: a small local language model writes the report's text from layer
1's findings and Kev's answers, through llama.cpp's llama-server (its
OpenAI-compatible /v1/chat/completions; any server with that API works).

It reads only computed facts (no raw logs, so nothing from a node can steer
it), has no tools, and its text is checked before it is used: every number in
it must be one of the facts' numbers (allowing for rounding). A narrative that
makes up a number is thrown away and the plain summary is used instead.
"""
import json
import re
import urllib.error
import urllib.request

SYSTEM = ('You are the fleet analyst for a network of field data loggers (single-board computers reading sensors '
          'over Modbus, serial and GPIO). Write a short report for the operations team from the JSON facts you are '
          'given and nothing else. Rules: use only numbers that appear in the facts; never invent a node, a number '
          'or a cause; say plainly when the facts do not show a cause; where the statistics and the second opinion '
          '(Kev) disagree, say so. Sections in Markdown: "## Summary" (3 to 5 sentences), "## Act now", '
          '"## Watch", "## Data you can trust less" (the time spans when readings may be wrong), "## Disagreements". '
          'Use node names exactly as given. No preamble.')
NUM = re.compile(r'(?<![\w.])-?\d+(?:\.\d+)?')


def numbers_in(obj):
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out |= numbers_in(k) | numbers_in(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out |= numbers_in(v)
    elif isinstance(obj, bool):
        pass
    elif isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, str):
        out |= {float(m) for m in NUM.findall(obj)}
    return out


def grounded(text, facts, allowed=(0, 1, 2, 3, 4, 5)):
    """(ok, numbers not found in the facts). Rounding of a fact (to fewer decimals) is allowed."""
    known = numbers_in(facts) | {float(a) for a in allowed}
    bad = []
    for m in NUM.findall(text):
        v = float(m)
        decimals = len(m.split('.')[1]) if '.' in m else 0
        if any(abs(v - k) <= 0.5 * 10 ** -decimals + 1e-9 for k in known):
            continue
        bad.append(m)
    return not bad, bad


def write(cfg, facts):
    """(markdown, note). markdown is None when no model is set up or its text was not grounded."""
    if not cfg.llm_url:
        return None, 'no language model set up (EI_LLM_URL)'
    if not cfg.llm_url.startswith(('http://', 'https://')):
        return None, 'EI_LLM_URL must be http(s)'
    body = json.dumps({'model': cfg.llm_model, 'temperature': 0.2, 'max_tokens': 900,
                       'messages': [{'role': 'system', 'content': SYSTEM},
                                    {'role': 'user', 'content': json.dumps(facts, default=str)}]}).encode()
    req = urllib.request.Request(cfg.llm_url + '/v1/chat/completions', data=body, method='POST',  # noqa: S310 - http(s) checked
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=cfg.llm_timeout_s) as r:  # noqa: S310  # nosec B310 - http(s) checked above
            data = json.loads(r.read().decode('utf-8'))
        text = data['choices'][0]['message']['content']
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TimeoutError) as e:
        return None, 'the language model did not answer (%s)' % type(e).__name__
    text = re.sub(r'<think>.*?</think>', '', text or '', flags=re.S).strip()   # reasoning models: keep the answer only
    ok, bad = grounded(text, facts)
    if not ok:
        return None, 'the language model wrote numbers that are not in the facts (%s); its text was not used' % ', '.join(bad[:5])
    return text, None
