# edge-intelligence

**The analytical engine of the edge fleet ecosystem.** It reads an
[EdgeShell](https://github.com/855princekumar/edgeshell) database (read only),
works out which field nodes are going wrong or about to, gets a second opinion
from a local decision model, and has a small local language model write the
report. Nothing leaves your server and nothing on the nodes is touched. Every
flag carries the numbers that raised it.

It was built and run locally as a private part of the ecosystem first, and is
now open source (MIT), so anyone running a fleet of field devices can use it,
and so it gets the same open security tooling (CodeQL, Dependabot, secret
scanning) as the rest of the ecosystem.

```
EdgeShell (fleet control)  ──writes──>  MariaDB  ──replicates──>  data lake (replica)
                                                                       │ SELECT only
                                                                       ▼
                                                      ┌──────── edge-intelligence ────────┐
                                                      │ 1 statistics   (always)            │
                                                      │ 3 Kev          (second opinion)    │──> report: JSON + Markdown
                                                      │ 2 local LLM    (the narrative)     │    GET /v1/report/latest
                                                      └────────────────────────────────────┘
```

## What it finds

Each node is compared with **its own recent past**: the last 7 days against
the 28 days before. A node that always runs warm is not flagged for being
warm, only for getting worse.

| Finding | How | Example |
| --- | --- | --- |
| `power` | Under-voltage events and brief dips; an exact Poisson test says whether they come more often than this node's own baseline rate | *Supply too weak: 5 under-voltage events in 7 days, more often than before* |
| `power-trend` | Theil-Sen slope of the lowest supply voltage over the last two weeks, and when it would reach the 4.63 V under-voltage level | *Supply voltage falling about 0.025 V a day; reaches 4.63 V in about 5 days* |
| `thermal` | Hot minutes (70 °C and over) coming more often; the daily peak 5 °C over its usual | *Hot for 280 min in 7 days, more than usual* |
| `throttling` | The firmware slowing the CPU (readings may be late or missing) | *The firmware slowed the CPU for 70 min in 7 days* |
| `availability` | Uptime under the node's own normal (median and MAD of its daily uptime) | *Up 75.0 % of the time, usually 100.0 %* |
| `reboots` | Reboots coming more often than its baseline | *4 reboots in 7 days, more than usual* |
| `storage` | Disk filling: the days left until 95 %, from the trend | *Disk 85 % full and filling 1.50 % a day: 95 % in about 7 days* |

Plus **data you can trust less**: the time spans in which a node's readings
(Modbus over USB serial, serial sensors, GPIO) may be wrong because it was
short of power, or late because it was hot or throttled. This matches
EdgeShell's Reports, *Data integrity risk* (EdgeShell's docs/DATA-INTEGRITY.md
explains why, with sources).

Every finding has a severity (critical, warning, info), a score from 0 to 1,
and `evidence`: the numbers behind it. With too little data a detector stays
silent; it never guesses.

## Three layers

**1. Statistics (always on).** Plain, tested code: rate tests, robust slopes,
robust spread. It makes a complete report by itself.

**2. A local language model writes the narrative (optional).** Through
[llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server` (its
OpenAI-compatible `/v1/chat/completions`), with one small model, for example a
4B model at 4-bit (about 3 GB). It gets only layer 1's computed facts, never
raw logs, and has no tools. **Its text is checked before it is used: every
number in it must be one of the facts' numbers** (rounding allowed). A
narrative that makes up a number is thrown away and the report says so.
Reasoning models are fine: their `<think>` part is dropped.

**3. A second opinion from Kev (optional, redundant on purpose).**
[Kev](https://github.com/jaredpalmer/kev) (Apache-2.0) is an open decision
model: it answers typed questions with calibrated probabilities through
`POST /v1/systemone`. It gets the same facts (numbers only, no names) for
every node that showed any activity, not only the flagged ones, and answers:
is the supply failing, does it need a visit, is it overheating, how healthy
is it, how far can its readings be trusted. The report shows where Kev and the
statistics **agree**, and marks where they don't as **DISPUTED** (statistics
only, or Kev only), for a person to look at. Kev never raises or clears a flag
by itself, and a run never waits on it: when Kev is down, the report says so
and carries on. On a server without a GPU, Kev-0.8B is the size that fits.

Is a layer worth it on your fleet? `edge-intelligence evaluate` answers that
(below).

## Quick start

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt && pip install --no-deps .
export EI_DATABASE_URL='mysql+mysqlconnector://ei_reader:PASSWORD@lake-host:3306/edgeshell'
edge-intelligence check           # settings (no secrets) and a test read
edge-intelligence run --stdout    # one report, as Markdown, to the terminal
```

With Docker, beside an EdgeShell stack: [docker/compose.example.yaml](docker/compose.example.yaml)
and [docs/DEPLOY.md](docs/DEPLOY.md) (the read-only database account, the
model, Kev, and how EdgeShell reads the report).

## Commands

| Command | What it does |
| --- | --- |
| `edge-intelligence run [--no-narrative] [--stdout]` | One run. Writes `report-<time>.json` and `.md`, and `latest.json` / `latest.md`, in `EI_OUT_DIR` |
| `edge-intelligence serve` | Runs every `EI_INTERVAL_MIN` (60) minutes, with the narrative once a day at `EI_REPORT_HOUR_UTC`, and answers `GET /v1/report/latest` (JSON) and `/v1/report/latest.md` with `Authorization: Bearer $EI_API_TOKEN`; `/health` is open |
| `edge-intelligence evaluate [--days 180]` | Backtest against the faults recorded on EdgeShell's Hardware page: for each fault, had the engine flagged that node, for a matching reason, before it happened? Also the flags on nodes that never failed (false alarms) |
| `edge-intelligence check` | The settings (secrets shown only as set or not) and a test read |

## Settings (environment)

| Variable | Default | Meaning |
| --- | --- | --- |
| `EI_DATABASE_URL` | (required) | SQLAlchemy URL of a **read-only** account on the data lake replica |
| `EI_RECENT_DAYS` / `EI_BASELINE_DAYS` | 7 / 28 | The window judged, and the node's normal just before it |
| `EI_OUT_DIR` | `/data/reports` | Where reports are written |
| `EI_LLM_URL` / `EI_LLM_MODEL` / `EI_LLM_TIMEOUT_S` | none / `local` / 900 | llama.cpp's server, for the narrative |
| `EI_KEV_URL` / `EI_KEV_API_KEY` / `EI_KEV_TIMEOUT_S` | none / none / 300 | A Kev server, for the second opinion |
| `EI_API_TOKEN` | (required for `serve`, 32+ characters) | What EdgeShell sends to read the report |
| `EI_REPORT_HOUR_UTC` / `EI_INTERVAL_MIN` | 1 / 60 | When the narrative is written; how often the statistics run |

## Security

- **Read only, three times over:** a database account with `SELECT` on the
  needed columns only (never a node's password or address: the GRANT is in
  docs/DEPLOY.md), every session set to read only, and only named columns
  selected. Tests check that a write fails and that no query mentions the
  password or address columns.
- **No SSH, no access to the nodes,** no write to EdgeShell. EdgeShell reads
  the report from it, with a token.
- **The models see numbers, not logs.** Node names are reduced to plain
  characters before any model sees them, Kev gets no names at all, no model
  has tools, and the narrative is checked number by number.
- **Local by default:** the models run on your server; no fleet data is sent
  anywhere.
- **The container** runs as a non-root user with a read-only filesystem, no
  capabilities and `no-new-privileges`, and publishes no port.
- See [SECURITY.md](SECURITY.md) to report a problem.

## Cost

Layer 1 is plain Python over the hourly rollups: light enough to run every hour beside EdgeShell.
Layer 2 runs once a day: a 4B model at 4-bit on 2 CPU cores needs about 4 to 6
GB of memory while it writes, and nothing the rest of the day. Kev-0.8B on the
CPU is similar. No paid API, no GPU.

## Part of the edge fleet ecosystem

| Part | What it does |
| --- | --- |
| [EdgeShell](https://github.com/855princekumar/edgeshell) | Fleet control: nodes, SSH, apps, monitoring, reports, the data lake |
| [StreamBridge](https://github.com/855princekumar/streambridge) | Cameras on the nodes, watched through EdgeShell |
| **edge-intelligence** | This: the analytical engine and its reports |

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q          # a small EdgeShell-shaped database with one node per failure pattern
ruff check .
```

The tests cover each detector, the read-only guarantees, Kev's request and
the agree / disputed logic (against a stand-in server), the narrative check
(a grounded one is used, one that invents a number is thrown away), the
report API and its token, and the backtest.

## Licence

MIT. Kev is Apache-2.0 and llama.cpp is MIT; both run as separate services,
and their models carry their own licences.
