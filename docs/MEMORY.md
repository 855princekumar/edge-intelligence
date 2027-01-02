# The memory layer (0.4.0)

What happened before, and what was done about it. Every stack that reports something becomes a
**case**: a short text, where it came from, when, and later its **outcome**. The memory answers two
questions:

- **similar(text)**: the closest past cases, each with how it ended. The security loop cites them in
  every decision; EdgeShell can show them next to an alert or a ticket.
- **themes(period)**: the period's cases grouped by meaning, with how many devices, which sources,
  whether the theme is new, and how its cases ended before. The report's "Themes this period".

It works on its own, with or without EdgeShell. Everything stays on the server, in one SQLite file
next to the reports (`memory.db`).

```mermaid
flowchart LR
  subgraph sources["Sources (read only)"]
    es["EdgeShell database<br/>inbox, alerts, tickets, faults"]
    hg["host-guard export<br/>problems, advisories"]
    sh["SenseHive API<br/>heartbeat changes"]
    any["Any stack<br/>POST /v1/memory/events<br/>or a .jsonl drop folder"]
    sec["The security loop's<br/>own decisions"]
  end
  sources --> mask["Mask into templates<br/>numbers, addresses, ids,<br/>times, the device's name"]
  mask --> db[("memory.db<br/>cases + templates")]
  db --> emb["Embed each template once<br/>all-MiniLM-L6-v2 on the CPU<br/>(keyword match without it)"]
  emb --> db
  db --> sim["similar(text)"]
  db --> th["themes(period)"]
  sim --> loop["Security decisions cite<br/>their closest past cases"]
  sim --> ui["EdgeShell and the web view:<br/>like before, and how it ended"]
  th --> rep["The report's Themes section"]
```

## Cases and templates

A case is `{source, kind, text, subject, severity, at, outcome, ref}`. Before anything else its text
is masked into a **template**:

| Text | Template |
|---|---|
| `node-17: under-voltage 4.71 V at 2026-12-30T10:00:00Z` | `<node>: under-voltage <n> V at <time>` |
| `Disk 85% full, 1.5% a day` and `Disk 91% full, 2.0% a day` | `Disk <n>% full, <n>% a day` (one template) |
| `ban 203.0.113.7 in sshd` | `ban <ip> in sshd` |

So thousands of alternative wordings of the same thing are one template, embedded once: on our
fleet, 4,043 real cases from EdgeShell's inbox and host-guard's mail were **43 templates**. Matching
and grouping work on templates; each template keeps its cases, their devices and their outcomes.

## Matching

A small sentence-embedding model turns each template into a vector on the server's CPU:
**all-MiniLM-L6-v2** (Apache-2.0, 22.7M parameters, 384 dimensions), pinned to revision
`1110a243`, run with onnxruntime. Without it (no model folder, `EI_MEMORY_MODEL=off`, or the
`[memory]` extra not installed) the memory uses a keyword match (TF-IDF, no dependencies), so the
layer always works.

The model's files are checked before use, every time the engine starts:

- the SHA-256 of `model.onnx` and `tokenizer.json` of the default model are pinned in the code
  (`memory.PINNED`), not read from the folder: rewriting `model.json` beside them changes nothing.
  A model in any other folder needs its two SHA-256 values in the environment
  (`EI_MEMORY_MODEL_SHA256="model.onnx=HEX,tokenizer.json=HEX"`); a file that does not match is
  refused (keyword match instead);
- a model folder this process can write to is refused (in the image it is root's, on a read-only
  file system);
- the license must be Apache-2.0, MIT or BSD. A model under any other license, such as the CC BY-NC
  4.0 of Jina's newer models, is refused unless `EI_MEMORY_ALLOW_LICENSE` names that license (for a
  model you hold a license for);
- the image fetches the files at build time (`docker/fetch_model.py`) and stops the build on any
  SHA-256 mismatch: the image never holds a model that was not checked;
- onnxruntime's telemetry is switched off; the container has no route to the internet anyway.

## Measured on real data

Benchmark of 30 December 2026 (`bench/memory/`): about 10,000 real texts from a 207-device fleet
(EdgeShell's inbox and activity, host-guard's mail and ledger), 29 hand-written queries in other
words than the texts ("the pi keeps losing voltage"), 2 CPUs and 2 GB. The data stays private; the
harness, the queries and the results are in `bench/memory/`.

**1. Raw texts, as in the first benchmark** (cross-wording: is a text of the expected kind among
the 5 nearest?):

| Method | License | hit@5 | MRR | Memory | Speed | Size |
|---|---|---|---|---|---|---|
| BM25 | | 0.483 | 0.429 | 35 MB | | |
| TF-IDF | | 0.517 | 0.488 | | | |
| BGE-small-en-v1.5 | MIT | 0.690 | 0.667 | 384 MB | 27 texts/s | 67 MB |
| **all-MiniLM-L6-v2** | Apache-2.0 | **0.690** | 0.649 | 393 MB | **69 texts/s** | 91 MB |
| jina-embeddings-v2-small-en | Apache-2.0 | 0.690 | 0.667 | 502 MB | 52 texts/s | |
| jina-embeddings-v2-base-en | Apache-2.0 | 0.655 | 0.601 | 1,240 MB | 8.6 texts/s | 548 MB |

MiniLM ties for the best quality at the lowest cost and the fastest speed, with the most permissive
license; BGE-small is the alternative.

**2. Through the memory layer itself** (templates, then the model or the keyword match;
`bench/memory/templates_check.py`, same data and queries, 31 December 2026):

| Mode | Cases | Templates | hit@5 | MRR | Query time (median) |
|---|---|---|---|---|---|
| **Model** (MiniLM) | 4,043 | 43 | **0.897** | **0.766** | 5.9 ms |
| Keyword match (TF-IDF) | 4,043 | 43 | 0.759 | 0.598 | 1.3 ms |

Masking into templates raises both: the model from 0.690 to 0.897, the keyword match from 0.517 to
0.759. EdgeShell's inbox alone (19 queries): the model finds the right kind in its 5 nearest every
time (1.000, MRR 0.851), the keyword match 0.842.

**3. In the production image** (read-only container, 1 CPU, 1 GB, no network): the model loads in
1.0 s, a lookup takes 4 to 7 ms, and the memory part of the process peaks at about 200 MB.

What these numbers do not show: the queries were written by the maintainers (29 of them), and the
labels are the systems' own categories, not human judgements of relevance. Treat them as a
comparison between methods on this fleet, not as a general accuracy.

## Adapters

| Adapter | Reads | Needs | Outcome of a case |
|---|---|---|---|
| `edgeshell` | EdgeShell's database (the data lake replica the engine already reads): `inbox_items`, `node_alerts`, `issues` (tickets and visit reports), `hw_faults` | `EI_DATABASE_URL` and the column GRANTs in [DEPLOY.md](DEPLOY.md) | settled items ("silent to online after 12 min"), cleared alerts, closed tickets and visit causes, resolved faults |
| `hostguard` | host-guard's export (the file the security loop reads) | `EI_HOSTGUARD_STATUS` | a problem that is no longer open: "resolved after N min"; an advisory's status |
| `sensehive` | SenseHive's read-only `GET /api/heartbeat/events` | `EI_SENSEHIVE_URL`, `EI_SENSEHIVE_TOKEN` (SenseHive's `HEARTBEAT_API_TOKEN`) | the device's next change: "back to online after 4 min" |
| security decisions | the security loop's own audit rows | nothing | the action, the verdict and its result |
| `inbox` | a folder of `.jsonl` files | `EI_MEMORY_INBOX` | whatever the sender says |
| events API | `POST /v1/memory/events` | `EI_MEMORY_TOKEN` (or the API token) | whatever the sender says |

Each adapter keeps a cursor in `memory.db`, so a run reads only what changed; the first run reads
back 90 days. A table the database account may not read is skipped and named on the Memory page
("not granted to this account"): nothing else stops.

## Wiring any other stack

Send cases over HTTP with `EI_MEMORY_TOKEN` (give it to the senders; it can only add cases) or the
API token; both are accepted.

```bash
curl -s -X POST http://edge-intelligence:8077/v1/memory/events \
  -H "Authorization: Bearer $EI_MEMORY_TOKEN" -H 'Content-Type: application/json' \
  -d '{"events": [
        {"source": "pumps", "kind": "pump:stall", "text": "Pump 3 stalled, current 12.4 A",
         "subject": "pump-3", "severity": "high", "at": "2026-12-31T08:15:00Z", "ref": "stall-8812"},
        {"source": "pumps", "kind": "pump:stall", "text": "Pump 3 stalled, current 12.4 A",
         "subject": "pump-3", "ref": "stall-8812", "outcome": "impeller cleared, back after 40 min"}]}'
```

| Field | Rule |
|---|---|
| `source` | required; lower-case letters, digits, `-` and `_`, up to 32; not one of the built-in adapters (`edgeshell`, `hostguard`, `sensehive`, `edge-intelligence`) |
| `kind` | lower-case letters, digits and `- _ : .`, up to 48 (default `event`) |
| `text` | required; up to 400 characters, control characters removed |
| `subject` | the device or thing it is about, up to 64; masked in the template |
| `severity` | `critical`, `high`, `warning`, `medium`, `low`, `info` or empty |
| `at` | ISO 8601 or epoch seconds; not more than a day ahead, not older than the memory keeps (default: now) |
| `ref` | your id for it, up to 64: sending the same `source` + `ref` again updates the case (add its `outcome` later this way). Outside events live in their own space (`ext:SOURCE:REF`): they can never change a built-in adapter's case |
| `outcome` | how it ended, up to 300 |

Up to 1,000 events and 512 KB a request, and 5,000 outside events an hour across all senders (then
HTTP 429); each bad event is listed with its index and why, the good ones are stored. Each outside
source keeps at most 50,000 cases, and when the memory is full, outside cases go before the
adapters' own. Or, on the same machine, drop `.jsonl` files (one event per line, same
fields) into `EI_MEMORY_INBOX`: each file is read once and removed; links, other file types and
files over 4 MB are refused.

Look up and list:

```bash
curl -s -H "Authorization: Bearer $EI_API_TOKEN" 'http://edge-intelligence:8077/v1/memory/similar?q=pump+not+turning&k=5'
curl -s -H "Authorization: Bearer $EI_API_TOKEN" 'http://edge-intelligence:8077/v1/memory/themes?days=7'
curl -s -H "Authorization: Bearer $EI_API_TOKEN" 'http://edge-intelligence:8077/v1/memory/status'
edge-intelligence memory similar "pump not turning"      # the same from the command line
edge-intelligence memory sync                             # run every adapter now
```

## In the security loop

Each finding is looked up before it is decided: its 3 closest past cases (from host-guard, from
EdgeShell and from the loop's own earlier decisions) go into the audit log with how they ended, and
are shown to the local language model as context. The model's answer is checked exactly as before
(an action from the finding's own list, no number that is not in the evidence); past cases are
masked, so they carry no numbers. Every decision is remembered as a case in turn, so the next
similar finding sees what was done this time.

A past case is cited only at a similarity of 0.45 or more (`CITE_SCORE`, 0.4.3), in a decision, on a
node card and in the report. Between 0.35 and 0.45 the wrong kind of case matched on real data: every
"a fix is ready" advisory cited the same openssh "no fix yet" case. The search itself (`similar`, the
API) still answers from 0.35.

If the model does not load for any reason (a changed library interface, a damaged file), the keyword
match takes over and the memory status says why. The image's CI check fails the build when that
happens, so a release never falls back silently.

## Settings

| Variable | Default | What |
|---|---|---|
| `EI_MEMORY` | `1` | `0` switches the layer off (the report has no Themes section, the loop cites nothing) |
| `EI_MEMORY_MODEL` | | `off`: keyword match even when the model is there |
| `EI_MEMORY_MODEL_DIR` | `/opt/models/all-MiniLM-L6-v2` | the model folder (`model.onnx`, `tokenizer.json`, `model.json`) |
| `EI_MEMORY_ALLOW_LICENSE` | | one more model license to accept, for a model you hold a license for |
| `EI_MEMORY_THREADS` | `1` | CPU threads for the model |
| `EI_MEMORY_KEEP_DAYS` | `365` | cases older than this are removed (and never more than 300,000) |
| `EI_MEMORY_TOKEN` | | a token for `POST /v1/memory/events` only (at least 32 characters); the API token works too |
| `EI_MEMORY_MODEL_SHA256` | | `model.onnx=HEX,tokenizer.json=HEX`, required for a model outside the default folder |
| `EI_MEMORY_INBOX` | | a folder of `.jsonl` event files |
| `EI_SENSEHIVE_URL`, `EI_SENSEHIVE_TOKEN` | | SenseHive's address and read-only token |

Without the model: `pip install edge-intelligence` gives the keyword match; `pip install
'edge-intelligence[memory]'` adds onnxruntime, tokenizers and numpy, then point
`EI_MEMORY_MODEL_DIR` at a folder made by `python docker/fetch_model.py DIR`.
