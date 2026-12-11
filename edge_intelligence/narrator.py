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

# The model writes only the summary paragraph; the lists (act now, watch, trust less, disagreements) are written
# by code from the findings (engine.markdown), so even a small model on a Raspberry Pi cannot get them wrong.
SYSTEM = ('You are the fleet analyst for a network of field data loggers (single-board computers reading sensors '
          'over Modbus, serial and GPIO). From the facts you are given and nothing else, write ONE paragraph of 3 to 5 '
          'sentences for the operations team: which nodes need attention first and why, naming each node exactly as '
          'given, and, only when the facts include a second_opinion, what it added or disputed. Rules: use only numbers '
          'that appear in the facts; '
          'never invent a node, a number or a cause; copy the severity of each node exactly; when the facts do not show a '
          'cause, say so. No headings, no lists, no preamble.')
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
    messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': json.dumps(facts, default=str)}]
    flagged = [n['node'] for n in facts.get('nodes_to_act_on', [])]
    note = None
    for attempt in (1, 2):                      # one retry, told exactly which numbers were not in the facts
        text, note = _ask(cfg, messages)
        if text is None:
            return None, note
        ok, bad = grounded(text, facts)
        why = None if ok else 'numbers that are not in the facts: %s' % ', '.join(bad[:5])
        why = why or usable(text, flagged)
        if not why and 'second_opinion' not in facts and re.search(r'kev|second opinion', text, re.I):
            why = 'it talks about a second opinion that was not given'
        if not why:
            return text, ('written on the second try' if attempt == 2 else None)
        note = 'the language model\'s text was not used (%s); a larger model writes better' % why
        messages = messages + [{'role': 'assistant', 'content': text},
                               {'role': 'user', 'content': 'That paragraph was rejected: %s. Write it again: one paragraph, '
                                                           'only numbers copied exactly from the facts, no arithmetic.' % why}]
    return None, note


def _ask(cfg, messages):
    body = json.dumps({'model': cfg.llm_model, 'temperature': 0.2, 'max_tokens': 400, 'repeat_penalty': 1.15,
                       'frequency_penalty': 0.3, 'messages': messages}).encode()
    req = urllib.request.Request(cfg.llm_url + '/v1/chat/completions', data=body, method='POST',  # noqa: S310 - http(s) checked
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=cfg.llm_timeout_s) as r:  # noqa: S310  # nosec B310 - http(s) checked above
            data = json.loads(r.read().decode('utf-8'))
        text = data['choices'][0]['message']['content']
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TimeoutError) as e:
        return None, 'the language model did not answer (%s)' % type(e).__name__
    text = re.sub(r'<think>.*?</think>', '', text or '', flags=re.S).strip()   # reasoning models: keep the answer only
    text = '\n'.join(ln for ln in text.splitlines() if not ln.lstrip().startswith('#')).strip()   # the paragraph only
    if not text:
        return None, 'the language model wrote nothing usable'
    return text, None


def usable(text, flagged):
    """Why the paragraph is not fit to show, or None. Small models ramble, repeat or make lists."""
    if len(text) > 1500:
        return 'too long'
    if re.search(r'^\s*([-*]|\d+\.)\s', text, re.M) or '**' in text:
        return 'a list or formatting instead of a paragraph'
    words = re.findall(r'\w+', text.lower())
    grams = [' '.join(words[i:i + 3]) for i in range(len(words) - 2)]
    if grams and max(grams.count(g) for g in set(grams)) > 3:
        return 'it repeats itself'
    if flagged and not any(n.lower() in text.lower() for n in flagged):
        return 'it names none of the flagged nodes'
    return None
