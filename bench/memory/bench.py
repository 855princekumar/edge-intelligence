"""Embedding benchmark for edge-intelligence's memory layer, on real fleet texts.

    python bench.py DATA.jsonl QUERIES.json OUT.json [model ...]

DATA.jsonl rows: {"src", "label", "text"} (private, never committed).
QUERIES.json: [{"q": "...", "src": "inbox", "label": "low_power"}] (public, hand written).
Each model runs in its own process (clean memory numbers). Quality:
  - leave-one-out precision@5 within each source: of a text's 5 nearest other texts, how many
    share its label (exact duplicates of the text are removed first, so copies do not count);
  - cross-wording: for each human-written query, hit@5 (a text with the expected label among
    the 5 nearest) and the reciprocal rank of the first one.
Speed and memory: model load time, texts per second on the CPUs given, peak memory (RSS).
"""
import json
import math
import os
import re
import resource
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict

EMBED = {
    'bge-small-en-v1.5': ('BAAI/bge-small-en-v1.5', 'MIT'),
    'all-MiniLM-L6-v2': ('sentence-transformers/all-MiniLM-L6-v2', 'Apache-2.0'),
    'jina-v2-small-en': ('jinaai/jina-embeddings-v2-small-en', 'Apache-2.0'),
    'jina-v2-base-en': ('jinaai/jina-embeddings-v2-base-en', 'Apache-2.0'),
}
TOKEN = re.compile(r"[a-z0-9]+")


def load(path):
    rows = [json.loads(line) for line in open(path, encoding='utf-8')]
    by = defaultdict(dict)
    for r in rows:
        if r['src'] in ('activity', 'hostguard-ledger') or not r['label']:
            continue                     # activity: labels are outcomes; ledger: the text is the label
        t = r['text']
        if r['src'] == 'inbox':          # "Heartbeat: silent to online": the prefix names the label
            t = re.sub(r'^\s*[A-Za-z ]+:\s*', '', t, count=1)
        elif r['src'] == 'hostguard-mail':   # "[P2 Attention] Attack | host | subject": keep the subject
            t = t.rsplit(' | ', 1)[-1]
        if t.strip():
            by[r['src']].setdefault(t.strip(), r['label'])   # unique texts only
    out = {}
    for src, d in by.items():
        counts = Counter(d.values())
        keep = [(t, lab) for t, lab in d.items() if counts[lab] >= 3]   # a label needs neighbours
        if len(keep) >= 8:
            out[src] = keep
    return out


def speed_texts(path, n=2000):
    """Distinct real texts for the speed test (all sources, activity included)."""
    seen = []
    for line in open(path, encoding='utf-8'):
        t = json.loads(line)['text']
        if t not in seen:
            seen.append(t)
        if len(seen) >= n:
            break
    return seen


def cos_matrix(vecs):
    import numpy as np
    v = np.asarray(vecs, dtype='float32')
    v /= (np.linalg.norm(v, axis=1, keepdims=True) + 1e-12)
    return v


def quality(vecs_by_src, labels_by_src, qvecs, queries):
    import numpy as np
    res = {}
    for src, v in vecs_by_src.items():
        labs = labels_by_src[src]
        sim = v @ v.T
        np.fill_diagonal(sim, -9)
        top = np.argsort(-sim, axis=1)[:, :5]
        p5 = float(np.mean([[labs[j] == labs[i] for j in row] for i, row in enumerate(top)]))
        res[src] = {'texts': len(labs), 'labels': len(set(labs)), 'precision_at_5': round(p5, 3)}
    hits, rr = [], []
    for q, qv in zip(queries, qvecs, strict=True):
        v = vecs_by_src[q['src']]
        labs = labels_by_src[q['src']]
        order = np.argsort(-(v @ qv))
        ranks = [k for k, j in enumerate(order[:50]) if labs[j] == q['label']]
        hits.append(bool(ranks) and ranks[0] < 5)
        rr.append(1.0 / (ranks[0] + 1) if ranks else 0.0)
    res['cross_wording'] = {'queries': len(queries), 'hit_at_5': round(sum(hits) / len(hits), 3),
                            'mrr': round(sum(rr) / len(rr), 3)}
    return res


def tfidf_vectors(docs_all, fit_docs):
    from sklearn.feature_extraction.text import TfidfVectorizer
    vz = TfidfVectorizer(lowercase=True, ngram_range=(1, 2), sublinear_tf=True, min_df=1)
    vz.fit(fit_docs)
    return lambda texts: vz.transform(texts).toarray()


def bm25_scorer(corpus):
    docs = [TOKEN.findall(t.lower()) for t in corpus]
    n = len(docs)
    avg = sum(len(d) for d in docs) / max(1, n)
    df = Counter(w for d in docs for w in set(d))
    idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
    tfs = [Counter(d) for d in docs]

    def score(q):
        qt = TOKEN.findall(q.lower())
        out = []
        for d, tf in zip(docs, tfs, strict=True):
            s = 0.0
            for w in qt:
                if w in tf:
                    f = tf[w]
                    s += idf[w] * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(d) / avg))
            out.append(s)
        return out
    return score


def run_one(name, data_path, q_path):
    data = load(data_path)
    queries = [q for q in json.load(open(q_path, encoding='utf-8')) if q['src'] in data]
    labels = {s: [lab for _, lab in rows] for s, rows in data.items()}
    texts = {s: [t for t, _ in rows] for s, rows in data.items()}
    all_texts = [t for s in texts for t in texts[s]]
    t0 = time.perf_counter()
    info = {'model': name}
    if name in EMBED:
        from fastembed import TextEmbedding
        repo, lic = EMBED[name]
        m = TextEmbedding(model_name=repo, threads=int(os.environ.get('BENCH_THREADS', '2')))
        info['license'] = lic
        info['load_s'] = round(time.perf_counter() - t0, 2)
        sp = speed_texts(data_path)
        list(m.embed(sp[:32]))                              # warm-up
        t1 = time.perf_counter()
        list(m.embed(sp, batch_size=64))
        dt = time.perf_counter() - t1
        all_texts = sp
        vecs = {s: cos_matrix(list(m.embed(texts[s], batch_size=64))) for s in texts}
        qv = cos_matrix(list(m.embed([q['q'] for q in queries])))
        info['dims'] = int(next(iter(vecs.values())).shape[1])
        cache = os.environ['FASTEMBED_CACHE_PATH']
        info['model_mb'] = round(sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(cache)
                                     for f in fs if not os.path.islink(os.path.join(d, f))) / 1e6, 1)
    elif name == 'tfidf':
        info['license'] = 'BSD-3-Clause (scikit-learn)'
        enc = tfidf_vectors(None, all_texts)
        info['load_s'] = round(time.perf_counter() - t0, 2)
        t1 = time.perf_counter()
        sp = speed_texts(data_path)
        enc(sp)
        dt = time.perf_counter() - t1
        all_texts = sp
        vecs = {s: cos_matrix(enc(texts[s])) for s in texts}
        qv = cos_matrix(enc([q['q'] for q in queries]))
    elif name == 'bm25':
        info['license'] = 'stdlib'
        t1 = time.perf_counter()
        res = {}
        for s in texts:
            sc = bm25_scorer(texts[s])
            labs = labels[s]
            p = []
            for i, t in enumerate(texts[s][:800]):          # leave-one-out on up to 800 texts per source
                r = sc(t)
                r[i] = -1
                top = sorted(range(len(r)), key=lambda j: -r[j])[:5]
                p.append(sum(labs[j] == labs[i] for j in top) / 5)
            res[s] = {'texts': len(labs), 'labels': len(set(labs)), 'precision_at_5': round(sum(p) / len(p), 3)}
        hits, rr = [], []
        for q in queries:
            r = bm25_scorer(texts[q['src']])(q['q'])
            labs = labels[q['src']]
            order = sorted(range(len(r)), key=lambda j: -r[j])
            ranks = [k for k, j in enumerate(order[:50]) if labs[j] == q['label'] and r[j] > 0]
            hits.append(bool(ranks) and ranks[0] < 5)
            rr.append(1.0 / (ranks[0] + 1) if ranks else 0.0)
        res['cross_wording'] = {'queries': len(queries), 'hit_at_5': round(sum(hits) / len(hits), 3),
                                'mrr': round(sum(rr) / len(rr), 3)}
        info.update(res)
        info['texts_per_s'] = None
        info['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
        return info
    info['texts'] = len(all_texts)
    info['texts_per_s'] = round(len(all_texts) / dt, 1)
    info.update(quality(vecs, labels, qv, queries))
    info['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    return info


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--one':
        print(json.dumps(run_one(sys.argv[2], sys.argv[3], sys.argv[4])))
        sys.exit(0)
    data_path, q_path, out_path = sys.argv[1:4]
    names = sys.argv[4:] or ['bm25', 'tfidf', *EMBED]
    results = []
    for n in names:
        cache = os.environ.get('BENCH_CACHE', os.path.join(tempfile.gettempdir(), 'fe'))
        env = dict(os.environ, FASTEMBED_CACHE_PATH=os.path.join(cache, n))
        p = subprocess.run([sys.executable, __file__, '--one', n, data_path, q_path],
                           capture_output=True, text=True, env=env)
        line = (p.stdout.strip().splitlines() or ['{}'])[-1]
        try:
            r = json.loads(line)
        except ValueError:
            r = {'model': n, 'error': (p.stderr or p.stdout)[-500:]}
        print(json.dumps(r), flush=True)
        results.append(r)
    json.dump(results, open(out_path, 'w'), indent=1)
