"""Fetch the memory layer's embedding model at a pinned revision and check every file's SHA-256.

    python fetch_model.py DEST

all-MiniLM-L6-v2 (sentence-transformers, Apache-2.0), revision pinned below; the ONNX export and
the tokenizer only. A file that does not match its SHA-256 stops the build: the image never holds
a model that was not checked. edge-intelligence checks the files again (model.json) when it loads.
"""
import hashlib
import json
import os
import sys
import urllib.request

REPO = 'sentence-transformers/all-MiniLM-L6-v2'
REVISION = '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
FILES = {
    'model.onnx': ('onnx/model.onnx', '6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452'),
    'tokenizer.json': ('tokenizer.json', 'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037'),
}


def main(dest):
    os.makedirs(dest, exist_ok=True)
    for name, (path, want) in FILES.items():
        url = 'https://huggingface.co/%s/resolve/%s/%s' % (REPO, REVISION, path)
        h = hashlib.sha256()
        tmp = os.path.join(dest, name + '.part')
        with urllib.request.urlopen(url, timeout=300) as r, open(tmp, 'wb') as out:  # noqa: S310  # nosec B310
            for chunk in iter(lambda: r.read(1 << 20), b''):
                h.update(chunk)
                out.write(chunk)
        if h.hexdigest() != want:
            os.remove(tmp)
            raise SystemExit('%s: SHA-256 %s, expected %s: not used' % (name, h.hexdigest(), want))
        os.replace(tmp, os.path.join(dest, name))
        print('%s ok (%s)' % (name, want[:16]))
    with open(os.path.join(dest, 'model.json'), 'w', encoding='utf-8') as fh:
        json.dump({'name': 'all-MiniLM-L6-v2', 'repo': REPO, 'revision': REVISION, 'license': 'apache-2.0', 'dim': 384,
                   'sha256': {n: s for n, (_p, s) in FILES.items()}}, fh, indent=1)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '/opt/models/all-MiniLM-L6-v2')
