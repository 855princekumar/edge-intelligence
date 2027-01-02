"""The memory layer (0.4.0): what happened before, and what was done about it.

Every stack that reports something (EdgeShell's alerts and tickets, host-guard's problems and
advisories, SenseHive's heartbeats, the security loop's own decisions, or any other source through
the events API) becomes a *case*: a short text, where it came from, when, and later its outcome.

Cases are masked into *templates* first (numbers, addresses, ids, times and the node's own name are
replaced), so ten thousand "under-voltage on node-17 at 4.71 V" alerts are one template, embedded
once. A small embedding model on the server's CPU (all-MiniLM-L6-v2, Apache-2.0, baked into the
image and checked against its SHA-256 before use) turns each template into a vector; without the
model, a keyword (TF-IDF) match is used instead, so the layer always works.

What it answers:
  similar(text)   the closest past cases, each with its outcome when one is known: the security loop
                  cites them in every decision, EdgeShell shows them next to an alert or a ticket;
  themes(period)  the period's cases grouped by meaning, with how many nodes, which sources, and
                  whether the theme is new: the report's "Themes" section.

Everything stays on the server, in one SQLite file next to the reports (memory.db).
"""
import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, UTC

DB = 'memory.db'
MODEL_DIR = '/opt/models/all-MiniLM-L6-v2'
# The default model's files, pinned here (docker/fetch_model.py has the same): model.json beside
# them is not trusted for these. Another model folder needs EI_MEMORY_MODEL_SHA256 (environment).
PINNED = {'model.onnx': '6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452',
          'tokenizer.json': 'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037'}
KEYWORD = 'keyword-tfidf'
ALLOWED_LICENSES = ('apache-2.0', 'mit', 'bsd-3-clause', 'bsd-2-clause')
MAX_TEXT = 400
MAX_OUTCOME = 300
KEEP_DAYS = 365
MAX_CASES = 300000
MAX_CASES_PER_EXTERNAL_SOURCE = 50000
MAX_EXTERNAL_PER_HOUR = 5000          # outside events, all sources together
THEME_SIMILARITY = 0.80        # two templates closer than this are one theme (embeddings)
THEME_SIMILARITY_KEYWORD = 0.60
MAX_THEME_TEMPLATES = 2000     # the most frequent wordings grouped; the rest counted as "other"
MIN_SCORE = 0.35               # below this a "similar" case is not shown
CITE_SCORE = 0.45              # a past case is cited as a precedent (a decision, a node card, the report) only this close:
                               # at 0.35 to 0.45 the wrong kind matched (an openssh case for a mariadb fix, disk for uptime)
SOURCE_RE = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
# The built-in adapters' sources: nobody can send cases as them (the events API, the inbox folder)
RESERVED = ('edgeshell', 'hostguard', 'sensehive', 'edge-intelligence')
EXTERNAL_PREFIX = 'ext:'
KIND_RE = re.compile(r'^[a-z][a-z0-9_:.-]{0,47}$')
SEVERITIES = ('critical', 'high', 'warning', 'medium', 'low', 'info', '')
CONTROL = re.compile(r'[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]')   # line breaks and bidi too
TOKEN = re.compile(r'[a-z][a-z0-9]+')

_MASKS = (
    (re.compile(r'\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z?\b'), '<time>'),
    (re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b'), '<ip>'),
    (re.compile(r'\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b', re.I), '<mac>'),
    (re.compile(r'\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b', re.I), '<id>'),
    (re.compile(r'\b[0-9a-f:]{2,}:[0-9a-f:]+\b', re.I), '<ip>'),
    (re.compile(r'(?<![\w<])[-+]?\d+(?:[.,:]\d+)*(?![\w>])'), '<n>'),
)


def _now():
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def iso(v):
    """A time from a database row, an epoch number or a string, as ISO UTC; None if unreadable."""
    if v is None or v == '':
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if not 946684800 <= float(v) <= time.time() + 86400 * 2:      # 2000-01-01 to two days ahead
            return None
        try:
            return datetime.fromtimestamp(float(v), UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(v, datetime):
        v = v.replace(tzinfo=None) if v.tzinfo else v
        return v.strftime('%Y-%m-%dT%H:%M:%SZ')
    try:
        d = datetime.fromisoformat(str(v).strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if d.tzinfo:
        d = d.astimezone(UTC).replace(tzinfo=None)
    return d.strftime('%Y-%m-%dT%H:%M:%SZ')


def clean(s, limit):
    return CONTROL.sub(' ', str(s or '')).strip()[:limit]


def template(text, subject=''):
    """The text with its particulars masked: what makes two cases 'the same kind of thing'."""
    t = clean(text, MAX_TEXT)
    if subject and len(subject) >= 3:
        t = re.sub(re.escape(subject), '<node>', t, flags=re.I)
    for rx, mark in _MASKS:
        t = rx.sub(mark, t)
    return re.sub(r'\s+', ' ', t).strip()[:300]


def validate_event(d):
    """One case from outside (the events API or the inbox folder), checked; raises ValueError."""
    if not isinstance(d, dict):
        raise ValueError('each event is a JSON object')
    source, kind = str(d.get('source', '')).lower(), str(d.get('kind', 'event')).lower()
    if not SOURCE_RE.match(source):
        raise ValueError('source: lower-case letters, digits, - and _, up to 32')
    if source in RESERVED:
        raise ValueError('source: %s is a built-in adapter; choose your own name' % source)
    if not KIND_RE.match(kind):
        raise ValueError('kind: lower-case letters, digits and - _ : ., up to 48')
    text = clean(d.get('text'), MAX_TEXT)
    if not text:
        raise ValueError('text is required')
    sev = str(d.get('severity') or '').lower()
    if sev not in SEVERITIES:
        raise ValueError('severity: one of %s' % ', '.join(s for s in SEVERITIES if s))
    at = iso(d.get('at')) if d.get('at') else _now()
    if not at:
        raise ValueError('at: an ISO 8601 time or epoch seconds')
    if at > (datetime.now(UTC) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ'):
        raise ValueError('at is in the future')
    if at < (datetime.now(UTC) - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%dT%H:%M:%SZ'):
        raise ValueError('at is older than the memory keeps (%d days)' % KEEP_DAYS)
    subject, ref = clean(d.get('subject'), 64), clean(d.get('ref'), 64)
    ev = {'source': source, 'kind': kind, 'text': text, 'subject': subject, 'severity': sev,
          'outcome': clean(d.get('outcome'), MAX_OUTCOME) or None, 'at': at, 'ref': ref}
    # its own uid space: an outside event can only ever update outside events of its own source
    ev['uid'] = '%s%s:%s' % (EXTERNAL_PREFIX, source, ref or hashlib.sha256(
        json.dumps([kind, subject, text, at]).encode()).hexdigest()[:20])
    return ev


# ------------------------------------------------------------------ the model
class ModelRefused(Exception):
    pass


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


class Embedder:
    """A sentence-embedding model in ONNX form, on the CPU: mean pooling, unit length.

    model_dir holds model.onnx, tokenizer.json and model.json: {"name", "revision", "license",
    "dim", "sha256": {file: hex}}. The license must be one of ALLOWED_LICENSES (EI_MEMORY_ALLOW_LICENSE
    adds one, for a model you hold a license for), and every file must match its SHA-256."""

    def __init__(self, model_dir, threads=1):
        try:
            with open(os.path.join(model_dir, 'model.json'), encoding='utf-8') as fh:
                info = json.load(fh)
        except (OSError, ValueError) as e:
            raise ModelRefused('no readable model.json in %s (%s)' % (model_dir, type(e).__name__)) from None
        lic = str(info.get('license', '')).lower()
        extra = os.environ.get('EI_MEMORY_ALLOW_LICENSE', '').lower()
        if lic not in ALLOWED_LICENSES and not (extra and lic == extra):
            raise ModelRefused('model license %r is not allowed here (Apache-2.0, MIT or BSD only)' % lic)
        if os.access(model_dir, os.W_OK) and os.environ.get('EI_MEMORY_MODEL_WRITABLE_OK') != '1':
            raise ModelRefused('the model folder is writable by this process: a model must be read only')
        if os.path.realpath(model_dir) == os.path.realpath(MODEL_DIR):
            pins = PINNED
        else:
            raw = os.environ.get('EI_MEMORY_MODEL_SHA256', '')
            pins = dict(x.split('=', 1) for x in raw.split(',') if '=' in x)
            if set(pins) != {'model.onnx', 'tokenizer.json'}:
                raise ModelRefused('a model outside %s needs EI_MEMORY_MODEL_SHA256="model.onnx=HEX,tokenizer.json=HEX"'
                                   % MODEL_DIR)
        for fname in ('model.onnx', 'tokenizer.json'):
            want = pins.get(fname)
            path = os.path.join(model_dir, fname)
            if not want or not os.path.isfile(path) or _sha256(path) != want:
                raise ModelRefused('%s does not match its pinned SHA-256' % fname)
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        try:
            ort.set_default_logger_severity(3)        # errors only: no notice about a telemetry device id
            ort.disable_telemetry_events()            # nothing leaves the server, onnxruntime's telemetry included
        except AttributeError:
            pass
        so = ort.SessionOptions()
        so.intra_op_num_threads, so.inter_op_num_threads = max(1, int(threads)), 1
        self.np = np
        self.session = ort.InferenceSession(os.path.join(model_dir, 'model.onnx'), so,
                                            providers=['CPUExecutionProvider'])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tok = Tokenizer.from_file(os.path.join(model_dir, 'tokenizer.json'))
        self.tok.enable_truncation(max_length=128)
        self.tok.enable_padding(pad_id=0, pad_token='[PAD]')  # noqa: S106 - a token name, not a password  # nosec B106
        self.name = '%s@%s' % (info.get('name', 'model'), str(info.get('revision', ''))[:8])
        self.license, self.dim = lic, int(info.get('dim') or 384)

    def embed(self, texts, batch=32):
        np = self.np
        out = []
        for i in range(0, len(texts), batch):
            enc = self.tok.encode_batch(list(texts[i:i + batch]))
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed = {'input_ids': ids, 'attention_mask': mask}
            if 'token_type_ids' in self.inputs:
                feed['token_type_ids'] = np.zeros_like(ids)
            hidden = self.session.run(None, feed)[0]
            m = mask[..., None].astype(np.float32)
            v = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
            v /= np.clip(np.linalg.norm(v, axis=1, keepdims=True), 1e-12, None)
            out.append(v.astype(np.float32))
        return np.concatenate(out) if out else np.zeros((0, self.dim), dtype=np.float32)


def load_model(model_dir=None, threads=1):
    """(embedder or None, note). Never raises: the keyword match takes over."""
    model_dir = model_dir or os.environ.get('EI_MEMORY_MODEL_DIR', MODEL_DIR)
    if os.environ.get('EI_MEMORY_MODEL', '').lower() in ('off', 'keyword', '0'):
        return None, 'keyword match (the model is switched off: EI_MEMORY_MODEL=off)'
    if not os.path.isdir(model_dir):
        return None, 'keyword match (no model at %s)' % model_dir
    try:
        return Embedder(model_dir, threads), None
    except ModelRefused as e:
        return None, 'keyword match (model refused: %s)' % e
    except ImportError as e:
        return None, 'keyword match (%s is not installed: pip install edge-intelligence[memory])' % e.name
    except Exception as e:                              # noqa: BLE001 - e.g. tokenizers 1.x changed its interface
        return None, 'keyword match (the model did not load: %s: %s)' % (type(e).__name__, str(e)[:120])


# ------------------------------------------------------------------ the keyword match
def _tokens(t):
    return [w for w in TOKEN.findall(t.lower()) if w not in ('the', 'and', 'for', 'was', 'from', 'with')]


class Keywords:
    """TF-IDF over the templates, cosine similarity: no dependencies."""

    def __init__(self, templates):
        self.docs = {tid: Counter(_tokens(t)) for tid, t in templates.items()}
        df = Counter(w for c in self.docs.values() for w in c)
        n = max(1, len(self.docs))
        self.idf = {w: math.log((1 + n) / (1 + k)) + 1 for w, k in df.items()}
        self.vec = {tid: self._vec(c) for tid, c in self.docs.items()}

    def _vec(self, counts):
        v = {w: (1 + math.log(k)) * self.idf.get(w, 1.0) for w, k in counts.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {w: x / norm for w, x in v.items()}

    def scores(self, text):
        q = self._vec(Counter(_tokens(text)))
        return {tid: sum(q.get(w, 0.0) * x for w, x in v.items()) for tid, v in self.vec.items()}

    def pair(self, a, b):
        va, vb = self.vec.get(a, {}), self.vec.get(b, {})
        return sum(x * vb.get(w, 0.0) for w, x in va.items())


# ------------------------------------------------------------------ the store
SCHEMA = '''
CREATE TABLE IF NOT EXISTS templates (id INTEGER PRIMARY KEY, hash TEXT UNIQUE NOT NULL, text TEXT NOT NULL,
  model TEXT, vec BLOB, cases INTEGER NOT NULL DEFAULT 0, first_at TEXT, last_at TEXT);
CREATE TABLE IF NOT EXISTS cases (id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, source TEXT NOT NULL,
  kind TEXT NOT NULL, subject TEXT, text TEXT NOT NULL, template INTEGER NOT NULL, severity TEXT,
  outcome TEXT, at TEXT NOT NULL, ref TEXT);
CREATE INDEX IF NOT EXISTS cases_template ON cases (template, at);
CREATE INDEX IF NOT EXISTS cases_at ON cases (at);
CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, value TEXT, note TEXT, at TEXT);
'''


class Memory:
    """One memory.db. Thread safe (one lock); every method opens its own connection."""

    def __init__(self, out_dir, embedder=None, note=None):
        self.path = os.path.join(out_dir, DB)
        self.embedder, self.note = embedder, note
        self.lock = threading.RLock()
        self._index = None                         # (model, ids, matrix or Keywords, texts)
        with self.db() as c:
            c.executescript(SCHEMA)

    @property
    def model(self):
        return self.embedder.name if self.embedder else KEYWORD

    @contextlib.contextmanager
    def db(self):
        """One connection: committed on success, rolled back on error, always closed."""
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA journal_mode=WAL')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    # -------------------------------------------------------------- writing
    def add(self, cases):
        """Insert or update cases (validated dicts with source, kind, text, at; optional subject,
        severity, outcome, ref, uid). Returns (new, updated)."""
        new = updated = 0
        with self.lock, self.db() as c:
            for x in cases:
                tpl = template(x['text'], x.get('subject') or '')
                if not tpl:
                    continue
                h = hashlib.sha256(tpl.lower().encode()).hexdigest()[:24]
                row = c.execute('SELECT id FROM templates WHERE hash = ?', (h,)).fetchone()
                if row:
                    tid = row['id']
                    c.execute('UPDATE templates SET last_at = max(coalesce(last_at, ?), ?), '
                              'first_at = min(coalesce(first_at, ?), ?) WHERE id = ?', (x['at'],) * 4 + (tid,))
                else:
                    tid = c.execute('INSERT INTO templates (hash, text, first_at, last_at) VALUES (?, ?, ?, ?)',
                                    (h, tpl, x['at'], x['at'])).lastrowid
                    self._index = None
                uid = x.get('uid') or '%s:%s' % (x['source'], x['ref'] if x.get('ref') else hashlib.sha256(
                    json.dumps([x['kind'], x.get('subject'), x['text'], x['at']]).encode()).hexdigest()[:20])
                old = c.execute('SELECT id, template, outcome, severity, text FROM cases WHERE uid = ?', (uid,)).fetchone()
                if old is None:
                    c.execute('INSERT INTO cases (uid, source, kind, subject, text, template, severity, outcome, at, ref) '
                              'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                              (uid, x['source'], x['kind'], x.get('subject') or '', clean(x['text'], MAX_TEXT), tid,
                               x.get('severity') or '', x.get('outcome'), x['at'], x.get('ref') or ''))
                    c.execute('UPDATE templates SET cases = cases + 1 WHERE id = ?', (tid,))
                    new += 1
                elif (old['outcome'] or None) != (x.get('outcome') or None) or old['template'] != tid \
                        or (old['severity'] or '') != (x.get('severity') or ''):
                    c.execute('UPDATE cases SET outcome = coalesce(?, outcome), template = ?, severity = ?, text = ? '
                              'WHERE id = ?', (x.get('outcome'), tid, x.get('severity') or '',
                                               clean(x['text'], MAX_TEXT), old['id']))
                    if old['template'] != tid:
                        c.execute('UPDATE templates SET cases = cases - 1 WHERE id = ?', (old['template'],))
                        c.execute('UPDATE templates SET cases = cases + 1 WHERE id = ?', (tid,))
                    updated += 1
        return new, updated

    def embed_pending(self, limit=5000):
        """Embed the templates the current model has not seen. Returns how many."""
        if not self.embedder:
            return 0
        with self.lock, self.db() as c:
            rows = c.execute('SELECT id, text FROM templates WHERE vec IS NULL OR model IS NOT ? LIMIT ?',
                             (self.model, limit)).fetchall()
            if not rows:
                return 0
            vecs = self.embedder.embed([r['text'] for r in rows])
            c.executemany('UPDATE templates SET vec = ?, model = ? WHERE id = ?',
                          [(vecs[i].tobytes(), self.model, r['id']) for i, r in enumerate(rows)])
            self._index = None
            return len(rows)

    def external_room(self):
        """How many more outside events may be stored in the current hour (MAX_EXTERNAL_PER_HOUR,
        all outside sources together). The hour starts at the first outside event after the last one."""
        with self.lock, self.db() as c:
            row = c.execute("SELECT value, at FROM cursors WHERE name = 'ext.hour'").fetchone()
            hour_ago = (datetime.now(UTC) - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
            if not row or (row['at'] or '') < hour_ago:
                top = c.execute('SELECT coalesce(max(id), 0) FROM cases').fetchone()[0]
                c.execute("INSERT INTO cursors (name, value, note, at) VALUES ('ext.hour', ?, 'outside events quota', ?) "
                          "ON CONFLICT(name) DO UPDATE SET value = excluded.value, at = excluded.at", (str(top), _now()))
                return MAX_EXTERNAL_PER_HOUR
            n = c.execute("SELECT count(*) FROM cases WHERE id > ? AND uid LIKE 'ext:%'", (int(row['value']),)).fetchone()[0]
        return max(0, MAX_EXTERNAL_PER_HOUR - n)

    def prune(self, keep_days=KEEP_DAYS, max_cases=MAX_CASES):
        cut = (datetime.now(UTC) - timedelta(days=keep_days)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with self.lock, self.db() as c:
            gone = c.execute('DELETE FROM cases WHERE at < ?', (cut,)).rowcount
            for r in c.execute("SELECT source, count(*) AS n FROM cases WHERE uid LIKE 'ext:%' GROUP BY source "
                               "HAVING n > ?", (MAX_CASES_PER_EXTERNAL_SOURCE,)).fetchall():
                gone += c.execute("DELETE FROM cases WHERE id IN (SELECT id FROM cases WHERE source = ? AND uid LIKE 'ext:%' "
                                  "ORDER BY id LIMIT ?)", (r['source'], r['n'] - MAX_CASES_PER_EXTERNAL_SOURCE)).rowcount
            n = c.execute('SELECT count(*) FROM cases').fetchone()[0]
            if n > max_cases:                      # outside events go first, then the oldest
                gone += c.execute("DELETE FROM cases WHERE id IN (SELECT id FROM cases ORDER BY (uid LIKE 'ext:%') DESC, "
                                  "at LIMIT ?)", (n - max_cases,)).rowcount
            if gone:
                c.execute('UPDATE templates SET cases = (SELECT count(*) FROM cases WHERE template = templates.id)')
                c.execute('DELETE FROM templates WHERE cases <= 0')
                self._index = None
        return gone

    def cursor(self, name, value=None, note=None):
        with self.lock, self.db() as c:
            if value is None and note is None:
                r = c.execute('SELECT value FROM cursors WHERE name = ?', (name,)).fetchone()
                return r['value'] if r else None
            c.execute('INSERT INTO cursors (name, value, note, at) VALUES (?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET '
                      'value = coalesce(excluded.value, cursors.value), note = excluded.note, at = excluded.at',
                      (name, value, note, _now()))
            return value

    # -------------------------------------------------------------- reading
    def _load_index(self):
        if self._index is not None and self._index[0] == self.model:
            return self._index
        with self.db() as c:
            if self.embedder:
                rows = c.execute('SELECT id, text, vec FROM templates WHERE vec IS NOT NULL AND model = ?',
                                 (self.model,)).fetchall()
                np = self.embedder.np
                ids = [r['id'] for r in rows]
                mat = (np.frombuffer(b''.join(r['vec'] for r in rows), dtype=np.float32).reshape(len(rows), -1)
                       if rows else np.zeros((0, self.embedder.dim), dtype=np.float32))
                self._index = (self.model, ids, mat, {r['id']: r['text'] for r in rows})
            else:
                rows = c.execute('SELECT id, text FROM templates').fetchall()
                texts = {r['id']: r['text'] for r in rows}
                self._index = (self.model, list(texts), Keywords(texts), texts)
        return self._index

    def _template_scores(self, text, subject=''):
        model, ids, index, _texts = self._load_index()
        if not ids:
            return {}
        q = template(text, subject)
        if self.embedder:
            v = self.embedder.embed([q])[0]
            sims = index @ v
            return {ids[i]: float(sims[i]) for i in range(len(ids))}
        return index.scores(q)

    def similar(self, text, subject='', k=5, source=None, exclude_uid=None, min_score=MIN_SCORE, before=None,
                exclude_like=(), informative=False):
        """The k closest past cases, best first; each template gives its latest case with an outcome
        (else its latest case), and how many cases it has. exclude_like: uid patterns (SQL LIKE) to
        leave out, such as the item being decided; informative: only cases whose outcome says how it
        ended (not empty, not "not run", not "recorded only")."""
        t0 = time.perf_counter()
        with self.lock:
            scores = self._template_scores(text, subject)
        best = sorted(((s, tid) for tid, s in scores.items() if s >= min_score), reverse=True)[:max(k * 3, 10)]
        out = []
        with self.db() as c:
            for s, tid in best:
                q = 'SELECT * FROM cases WHERE template = ?'
                args = [tid]
                if source:
                    q += ' AND source = ?'
                    args.append(source)
                if exclude_uid:
                    q += ' AND uid != ?'
                    args.append(exclude_uid)
                if before:
                    q += ' AND at < ?'
                    args.append(before)
                for pattern in exclude_like:
                    q += ' AND uid NOT LIKE ?'
                    args.append(pattern)
                if informative:
                    q += (" AND outcome IS NOT NULL AND outcome != '' AND outcome NOT LIKE '%(not run)%'"
                          " AND outcome NOT LIKE '%recorded only%'")
                rows = c.execute(q + ' ORDER BY (outcome IS NOT NULL AND outcome != \'\') DESC, at DESC LIMIT 1', args).fetchall()
                if not rows:
                    continue
                r = rows[0]
                n = c.execute('SELECT count(*), count(DISTINCT subject) FROM cases WHERE template = ?', (tid,)).fetchone()
                tt = c.execute('SELECT text FROM templates WHERE id = ?', (tid,)).fetchone()
                out.append({'score': round(s, 3), 'template': tt['text'] if tt else '', 'source': r['source'],
                            'kind': r['kind'], 'subject': r['subject'], 'text': r['text'], 'severity': r['severity'],
                            'outcome': r['outcome'], 'at': r['at'], 'ref': r['ref'], 'uid': r['uid'],
                            'cases_like_this': n[0], 'subjects_like_this': n[1]})
                if len(out) >= k:
                    break
        return {'query': clean(text, MAX_TEXT), 'model': self.model, 'results': out,
                'ms': round((time.perf_counter() - t0) * 1000, 1)}

    def themes(self, since, until=None, limit=12):
        """The cases in [since, until) grouped by meaning: templates closer than THEME_SIMILARITY are
        one theme. Each theme: its most common wording, cases, nodes, sources, severities, whether it
        is new (no case before `since` in the last year) and, from the past, how its cases ended."""
        until = until or '9999-12-31T23:59:59Z'
        with self.db() as c:
            rows = c.execute('SELECT template, count(*) AS n, count(DISTINCT subject) AS subjects, '
                             'group_concat(DISTINCT source) AS sources, group_concat(DISTINCT severity) AS sev, '
                             'min(at) AS first, max(at) AS last FROM cases WHERE at >= ? AND at < ? GROUP BY template',
                             (since, until)).fetchall()
            per = {r['template']: dict(r) for r in rows}
            raw = sum(r['n'] for r in rows)
            if not per:
                return {'since': since, 'until': until, 'cases': 0, 'themes': [], 'model': self.model}
            texts = {r['id']: r['text'] for r in c.execute(
                'SELECT id, text FROM templates WHERE id IN (%s)' % ','.join('?' * len(per)), list(per))}  # noqa: S608  # nosec B608
            seen_before = {r['template'] for r in c.execute(
                'SELECT DISTINCT template FROM cases WHERE at < ? AND template IN (%s)' % ','.join('?' * len(per)),  # noqa: S608  # nosec B608
                [since] + list(per))}
        ordered = sorted(per, key=lambda t: -per[t]['n'])
        rest = ordered[MAX_THEME_TEMPLATES:]
        groups = self._group(ordered[:MAX_THEME_TEMPLATES], texts)
        out = []
        for members in groups:
            head = max(members, key=lambda t: per[t]['n'])
            n = sum(per[t]['n'] for t in members)
            subjects = set()
            with self.db() as c:
                for r in c.execute('SELECT DISTINCT subject FROM cases WHERE at >= ? AND at < ? AND template IN (%s)'  # noqa: S608  # nosec B608
                                   % ','.join('?' * len(members)), [since, until] + members):
                    if r['subject']:
                        subjects.add(r['subject'])
                ends = Counter(r['outcome'] for r in c.execute(
                    'SELECT outcome FROM cases WHERE template IN (%s) AND outcome IS NOT NULL AND outcome != \'\' '  # noqa: S608  # nosec B608
                    'ORDER BY at DESC LIMIT 200' % ','.join('?' * len(members)), members))
            sources = sorted({s for t in members for s in (per[t]['sources'] or '').split(',') if s})
            sev = sorted({s for t in members for s in (per[t]['sev'] or '').split(',') if s},
                         key=lambda s: SEVERITIES.index(s) if s in SEVERITIES else 9)
            out.append({'label': texts.get(head, ''), 'cases': n, 'wordings': len(members), 'nodes': len(subjects),
                        'sources': sources, 'worst': sev[0] if sev else '',
                        'new': not any(t in seen_before for t in members),
                        'first': min(per[t]['first'] for t in members), 'last': max(per[t]['last'] for t in members),
                        'past_outcomes': [{'outcome': o, 'times': k} for o, k in ends.most_common(3)]})
        out.sort(key=lambda th: (-th['cases'], th['label']))
        return {'since': since, 'until': until, 'cases': raw, 'wordings': len(per), 'theme_count': len(out),
                'themes': out[:limit], 'model': self.model,
                'other': {'wordings': len(rest), 'cases': sum(per[t]['n'] for t in rest)}}

    def _group(self, tids, texts):
        """Greedy grouping, most frequent first: a template joins the first group whose head is close."""
        if self.embedder:
            np = self.embedder.np
            _m, ids, mat, _t = self._load_index()
            pos = {t: i for i, t in enumerate(ids)}
            groups, head_rows, head_group = [], [], []
            for t in tids:
                if t not in pos:
                    groups.append([t])
                    continue
                v = mat[pos[t]]
                if head_rows:
                    sims = mat[head_rows] @ v                 # every head at once
                    best = int(np.argmax(sims))
                    if float(sims[best]) >= THEME_SIMILARITY:
                        groups[head_group[best]].append(t)
                        continue
                head_rows.append(pos[t])
                head_group.append(len(groups))
                groups.append([t])
            return groups
        kw = Keywords(texts)
        heads, groups = [], []
        for t in tids:
            for gi, h in enumerate(heads):
                if kw.pair(h, t) >= THEME_SIMILARITY_KEYWORD:
                    groups[gi].append(t)
                    break
            else:
                heads.append(t)
                groups.append([t])
        return groups

    def status(self):
        with self.db() as c:
            n = c.execute('SELECT count(*), min(at), max(at) FROM cases').fetchone()
            t = c.execute('SELECT count(*), sum(vec IS NOT NULL AND model = ?) FROM templates', (self.model,)).fetchone()
            by = {r['source']: r['n'] for r in c.execute('SELECT source, count(*) AS n FROM cases GROUP BY source')}
            cur = [dict(r) for r in c.execute('SELECT name, value, note, at FROM cursors ORDER BY name')]
        size = os.path.getsize(self.path) if os.path.exists(self.path) else 0
        return {'model': self.model, 'model_note': self.note, 'cases': n[0], 'oldest': n[1], 'newest': n[2],
                'templates': t[0], 'embedded': int(t[1] or 0), 'by_source': by, 'adapters': cur,
                'db_bytes': size}


# ------------------------------------------------------------------ one per process
_LOCK = threading.Lock()
_MEM = {}


def get(out_dir, threads=None):
    """The process's Memory for out_dir (the model is loaded once)."""
    with _LOCK:
        if out_dir not in _MEM:
            emb, note = load_model(threads=threads or int(os.environ.get('EI_MEMORY_THREADS', '1')))
            _MEM[out_dir] = Memory(out_dir, emb, note)
        return _MEM[out_dir]


def enabled():
    return os.environ.get('EI_MEMORY', '1').lower() not in ('0', 'off', 'false', 'no')


def summarise_outcomes(similar_rows):
    """For a prompt or a decision: how the closest past cases ended, numbers masked."""
    out = []
    for r in similar_rows:
        out.append({'like': r['template'], 'source': r['source'], 'when': (r['at'] or '')[:10],
                    'outcome': template(r['outcome']) if r.get('outcome') else 'not recorded',
                    'times': r['cases_like_this']})
    return out

