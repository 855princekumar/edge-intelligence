"""The memory layer's own quality check: the same data and queries as bench.py, through
edge_intelligence.memory itself (templates, then the model or the keyword match).

    python templates_check.py REPO DATA.jsonl QUERIES.json MODEL_DIR

DATA.jsonl is private (never committed); MODEL_DIR holds model.onnx, tokenizer.json and model.json
as docker/fetch_model.py writes them. Prints cases, templates, hit@5 and MRR for each mode.
"""
import json
import re
import shutil
import sys
import tempfile
import time


def main(repo, data, queries, model_dir):
    sys.path.insert(0, repo)
    from edge_intelligence import memory
    rows = [json.loads(line) for line in open(data, encoding='utf-8')]
    rows = [r for r in rows if r['src'] in ('inbox', 'hostguard-mail') and r['label']]
    qs = json.load(open(queries, encoding='utf-8'))
    for mode in ('model', 'keyword'):
        d = tempfile.mkdtemp()
        emb, note = memory.load_model(model_dir, threads=2) if mode == 'model' else (None, 'keyword')
        if mode == 'model' and emb is None:
            raise SystemExit('model not loaded: %s' % note)
        m = memory.Memory(d, emb, note)
        t0 = time.perf_counter()
        cases = [{'source': 'edgeshell', 'kind': r['label'], 'text': re.sub(r'^[^:]{1,40}:\s*', '', r['text']),
                  'at': '2026-12-01T00:00:00Z', 'ref': str(i)} for i, r in enumerate(rows)]   # label prefix stripped
        m.add(cases)
        n = m.embed_pending()
        load_s = time.perf_counter() - t0
        hit = mrr = 0.0
        ms = []
        for q in qs:
            res = m.similar(q['q'], k=5, min_score=0)
            ms.append(res['ms'])
            labels = [x['kind'] for x in res['results']]
            if q['label'] in labels:
                hit += 1
                mrr += 1 / (labels.index(q['label']) + 1)
        st = m.status()
        print('%s | cases %d templates %d embedded %d | ingest+embed %.1fs | hit@5 %.3f MRR %.3f over %d queries | '
              'query ms median %.1f' % (mode, st['cases'], st['templates'], n, load_s, hit / len(qs), mrr / len(qs),
                                        len(qs), sorted(ms)[len(ms) // 2]))
        shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    main(*sys.argv[1:5])
