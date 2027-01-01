<p align="center">
  <img src="docs/assets/banner.svg" alt="edge-intelligence: the analytical engine for fleets of field devices" width="100%">
</p>

<p align="center">
  <a href="https://github.com/855princekumar/edge-intelligence/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/855princekumar/edge-intelligence/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="docs/SECURITY-TESTING.md"><img alt="Red team" src="https://github.com/855princekumar/edge-intelligence/actions/workflows/redteam.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/licence-MIT-16a34a"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="Docker amd64 and arm64" src="https://img.shields.io/badge/docker-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white">
  <img alt="Raspberry Pi 4 and 5" src="https://img.shields.io/badge/runs%20on-Raspberry%20Pi%204%20%7C%205-A22846?logo=raspberrypi&logoColor=white">
  <img alt="scikit-learn" src="https://img.shields.io/badge/ML-scikit--learn-F7931E?logo=scikitlearn&logoColor=white">
  <img alt="llama.cpp" src="https://img.shields.io/badge/LLM-llama.cpp%2C%20local-0ea5e9">
  <img alt="Kev" src="https://img.shields.io/badge/second%20opinion-Kev-059669">
  <img alt="Read only" src="https://img.shields.io/badge/security-read%20only%2C%20no%20cloud-6d28d9">
</p>

<p align="center">
  <b>Finds what is failing, or about to, across a fleet of field devices, and explains it with evidence.</b><br>
  Standalone or with <a href="https://github.com/855princekumar/edgeshell">EdgeShell</a> · server, VPS or a Raspberry Pi in the field · nothing leaves your network
</p>

---

**edge-intelligence** reads the readings of your devices (supply voltage, temperature, throttling, uptime,
disk, peripherals), compares every device with its own recent past, connects the dots across the fleet
with machine learning, gets a second opinion from a local decision model, and writes a branded report. A
small local language model writes the summary, and every number in it is checked against the data.

It was built and run locally as a private part of the [Edge Fleet Ecosystem](#part-of-the-edge-fleet-ecosystem)
first, and is now open source so anyone running field devices can use it, change it, and plug it into any
system.

<p align="center"><img src="docs/assets/pipeline.svg" alt="How edge-intelligence works" width="100%"></p>

## Three layers

| Layer | What | Runs | Always on? |
| --- | --- | --- | --- |
| **1. Statistics and machine learning** (plain Python) | Each device against its own last 28 days: exact Poisson rate tests, Theil-Sen trends, median and MAD. Then across the fleet: Spearman correlations ("what travels together"), k-means clusters ("which devices behave alike"), and a random forest trained on the faults you recorded, with cross-validated accuracy. **Every number in the report comes from here.** | the engine itself | yes |
| **2. A local language model** | Writes the summary paragraph only, from layer 1's facts. Every number is checked; a text that invents one is retried once, then dropped. The action lists are written by code. | llama.cpp, any small GGUF model | optional |
| **Memory** (0.4.0) | Past cases from every stack (EdgeShell's alerts, tickets and faults, host-guard's problems, SenseHive's heartbeats, the security loop's decisions, or anything sent to its API), masked into templates and matched by meaning: "like before, and how it ended". Groups the period into themes for the report and gives every security decision its precedents. [docs/MEMORY.md](docs/MEMORY.md) | a small embedding model (all-MiniLM-L6-v2, Apache-2.0) on the CPU, or a keyword match without it | yes (`EI_MEMORY=0` turns it off) |
| **3. Kev, a second opinion** | An open decision model answers fixed questions (is the supply failing, overheating, needs a visit) with calibrated probabilities. Where it and layer 1 disagree, the report says **disputed**. It never decides alone. | [Kev](https://github.com/jaredpalmer/kev) on the CPU | optional |

```mermaid
flowchart LR
  subgraph IN[Data in, read only]
    ES[(EdgeShell data lake)]
    CSV[/CSV files/]
    API[POST /v1/ingest]
  end
  subgraph L1[Layer 1: statistics and ML]
    D[Detectors per device<br/>Poisson, Theil-Sen, MAD]
    M[Fleet ML<br/>correlations, clusters,<br/>random forest]
  end
  K[Layer 3: Kev<br/>second opinion]
  L[Layer 2: local LLM<br/>summary, numbers checked]
  subgraph MEM[Memory, 0.4.0]
    PC[/Past cases: EdgeShell alerts and tickets,<br/>host-guard, SenseHive, POST /v1/memory/events/]
    MM[Templates matched by meaning<br/>all-MiniLM-L6-v2 on the CPU]
  end
  R{{Report}}
  ES --> D
  CSV --> D
  API --> D
  PC --> MM
  D --> M --> R
  D --> K --> R
  D --> L --> R
  MM -->|themes, like before| R
  MM -->|precedents| SEC[Security decisions]
  R --> W[Web view]
  R --> H[Branded HTML / PDF]
  R --> J[JSON API]
  R --> E[EdgeShell Insights]
  MM --> LB[EdgeShell inbox: Like before]
```

## What it finds

| Finding | Example |
| --- | --- |
| Power supply weak or failing | *Supply too weak: 5 under-voltage events in 7 days, more often than before* |
| Supply voltage sinking | *Falling 0.025 V a day; reaches the 4.63 V under-voltage level in about 5 days* |
| Heat and throttling | *Hot for 280 min in 7 days, more than usual*; *the firmware slowed the CPU for 70 min* |
| Unstable device | *Up 75 % of the time, usually 100 %*; *4 reboots in 7 days* |
| Storage filling | *Disk 85 % full and filling 1.5 % a day: 95 % in about 7 days* |
| Peripheral dropping out | *USB device meter-1: 6 disconnects in 7 days, more than usual* |
| Device gone quiet | *No readings at all in the last 7 days* |
| Data you can trust less | the time spans when readings may be wrong (power) or late (heat) |

## The report

Six A4 pages, one glance each, as a **PDF** (and the same pages as HTML), branded
*edge-intelligence, powered by EdgeShell*. Charts are vector SVG in the style of Apache ECharts; the report runs
no script and loads nothing from outside, so it prints and mails exactly as shown.

| Page | At a glance |
| --- | --- |
| 1 | Healthy, watch, act now and **offline all week**; response rate by signal, data completeness, ratios; the nodes to act on with the evidence and a plain action for each; the watch list |
| 2 | Fleet trends day by day (under-voltage, heat, reboots, response rate), findings by kind and severity, the worst nodes |
| 3 | A day-by-day state map of the flagged nodes, a card with a sparkline for each of the worst and, from the memory, **like before** (the closest past case and how it ended), the nodes that never answered |
| 4 | Failure modes, hours of data to trust less, the product life cycle per node, what travels together, nodes that behave alike |
| 5 | **Memory and security** (0.4.2): the period's themes from every stack with how each ended before, and the security loop's decisions (action, verdict, the past case each one cited) |
| 6 | The pipeline (ELT), the role of every part of the ecosystem, method, rules, acronyms, references |

<p align="center">
  <img src="docs/assets/report-cover.png" alt="Page 1: fleet health, ratios and response, the nodes to act on and the action" width="49%">
  <img src="docs/assets/report-nodes.png" alt="Page 3: the day-by-day state map and a card for each of the worst nodes, with like before" width="49%">
</p>
<p align="center">
  <img src="docs/assets/report-memory.png" alt="Page 5: memory themes and the security loop's decisions" width="49%">
</p>

A sample made from a demo fleet (no real data): [docs/assets/sample-report.pdf](docs/assets/sample-report.pdf).
The PDF is the `[pdf]` extra (WeasyPrint; the container image has it): `GET /v1/report/latest.pdf`.

**Any period, on demand (0.2.0).** The scheduled report covers the last `recent_days`. For any other period, pick
the dates and start a run; it runs in the background with every layer (statistics, ML, Kev, the summary), compares
the period with the `baseline_days` before it, and is kept (the last 20) so it can be opened again later:

```bash
curl -s -X POST $EI/v1/runs -H "Authorization: Bearer $EI_API_TOKEN" -H 'Content-Type: application/json'      -d '{"from": "2026-11-01", "to": "2026-11-30"}'          # 202 {"id": "...", "state": "queued", ...}
curl -s $EI/v1/runs/<id> -H "Authorization: Bearer $EI_API_TOKEN"            # state, step 0 to 6, message
curl -s $EI/v1/runs/<id>/report.pdf -H "Authorization: Bearer $EI_API_TOKEN" -o report.pdf   # also .json, .html, .md
curl -s $EI/v1/runs -H "Authorization: Bearer $EI_API_TOKEN"                 # the kept runs, newest first
```

Dates are whole UTC days, `to` included, at most 366 days. One run at a time (409 while one is going; scheduled
runs wait for it). On the command line: `edge-intelligence run --from 2026-11-01 --to 2026-11-30`. EdgeShell's
**Insights** page uses this: From, To, **Generate**.

The web view (sign in with a token) shows the same, lets you change the rules, detectors, ML and branding in
**Settings**, start a run, and download the report.

<p align="center">
  <img src="docs/assets/web-view.png" alt="The web view: tiles, the summary, findings with evidence, the second opinion" width="49%">
  <img src="docs/assets/settings.png" alt="Settings: windows, detectors, machine learning, rules, branding" width="49%">
</p>

## Quick start

**Standalone, any system, one minute:**

```bash
git clone https://github.com/855princekumar/edge-intelligence && cd edge-intelligence
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-ml.txt && pip install --no-deps .
mkdir -p input && cp your-readings.csv input/readings.csv          # timestamp, node, temperature_c, input_volts, ...
export EI_DATA_DIR=$PWD/input EI_OUT_DIR=$PWD/reports EI_API_TOKEN=$(openssl rand -hex 32)
edge-intelligence run       # then open reports/latest.html in a browser; or: edge-intelligence serve, http://localhost:8077
```

**With EdgeShell:** a read-only account on the data lake and the container beside the stack:
[docs/DEPLOY.md](docs/DEPLOY.md).

**On a Raspberry Pi in the field:** [docs/STANDALONE.md](docs/STANDALONE.md) (systemd or
[docker/compose.pi.yaml](docker/compose.pi.yaml)).

## Connect it to anything

| In | Out |
| --- | --- |
| EdgeShell's data lake (`EI_DATABASE_URL`, read only) | The web view at `/` |
| CSV files in a folder (`EI_DATA_DIR`) | `GET /v1/report/latest` (JSON), `.md`, `.html` |
| `POST /v1/ingest` with its own token | Report files on disk, for mail, tickets, archives |
| `peripherals.csv`: USB, serial, LAN, GPIO devices | EdgeShell Insights (next EdgeShell release) |
| `POST /v1/memory/events` or a `.jsonl` drop folder: cases from any stack (0.4.0) | `GET /v1/memory/similar`, `/themes`, `/status`; the web view's Memory page |
| SenseHive's heartbeat events, host-guard's export (0.4.0 memory adapters) | The report's "Themes this period"; past cases in every security decision |

## Where it runs (measured)

| Part | Memory | Measured |
| --- | --- | --- |
| Layer 1, statistics and ML | 375 MiB at 207 devices | **24.8 s on a Raspberry Pi 4** (4 GB, real device, 61 C peak, no throttling); 8.2 s on one laptop core; 207 devices over 35 days |
| Layer 2, 0.5B / 1.5B model (4-bit) | 570 MB / 1.7 GB | the summary in 15 s / 26 to 34 s on 2 CPUs |
| Layer 3, Kev-0.8B | 3.7 GB | about 6 s per device on 2 CPUs |
| Memory, all-MiniLM-L6-v2 (ONNX) | about 200 MB | loads in 1.0 s, a lookup in 4 to 7 ms on 1 CPU; 4,043 real cases are 43 templates; cross-wording hit@5 0.897 (keyword match 0.759), [docs/MEMORY.md](docs/MEMORY.md#measured-on-real-data) |

Server or VPS: everything. Raspberry Pi 5 (8 GB): layer 1 with ML and a 1.5B model. Raspberry Pi 4 (4 GB):
layer 1 with ML (measured above, about 9 % of its memory). Details and tiers: [docs/STANDALONE.md](docs/STANDALONE.md). No GPU and no paid API anywhere.

## Make it yours

- **Configure** every rule, detector, ML part, window and the branding in one file or in the web view:
  [docs/CONFIG.md](docs/CONFIG.md), [config.example.toml](config.example.toml).
- **Extend** with your own detectors (installed as plugins), data sources, ML or report:
  [docs/EXTENDING.md](docs/EXTENDING.md).
- **Prove it** on your own history: `edge-intelligence evaluate` replays every recorded fault and says how many
  were flagged beforehand, and how many flags landed on devices that never failed. It needs faults on record
  (EdgeShell's Hardware page) and a few weeks of history: on a new fleet it says so instead of inventing a score.
- **Pick a quiet time** for maintenance: `edge-intelligence quiet --types a,b --at 2 --tz +05:30` ranks the
  devices of those types that are idle, cool, steadily online and power-clean at that hour, and says why every
  other one was left out. Nothing runs on a device.

## Security

- **Read only:** a SELECT-only database account on named columns (never passwords, addresses or user data),
  read-only sessions, named columns selected. Tests check a write fails.
- **Two tokens, two jobs:** the API token reads and changes settings; the ingest token only adds readings.
- **A brake on guessing:** 10 wrong tokens from one address within 5 minutes and that address gets HTTP 429
  until the window passes.
- **The models see numbers, not logs**, have no tools, and the narrative is checked number by number. Device
  names are cleaned before any model sees them, and Kev gets none.
- **Local:** no cloud, no paid API; the report has no script and is served under a policy that allows none.
- **The container** runs as a non-root user, read only, with no capabilities. See [SECURITY.md](SECURITY.md).
- **Security testing:** every pull request runs edge-redteam's web pack (with its injection payloads) and the
  shared OWASP ZAP baseline against a disposable copy, the built image is scanned layer by layer for secrets, and
  every version tag needs a clean audit report. Real results and the findings:
  [docs/SECURITY-TESTING.md](docs/SECURITY-TESTING.md).

## The memory layer (0.4.0)

Every alert, ticket, fault, problem and decision becomes a case; similar ones are found by meaning,
with how they ended. The report groups the period into themes ("heartbeat silent on the public broker:
212 cases, 41 devices, usually back within 5 minutes"), each security decision cites its closest past
cases, and any other stack can add cases or look them up over the API. It runs standalone too.
[docs/MEMORY.md](docs/MEMORY.md) has the wiring guide and the benchmark on real fleet data.

**Why no online anomaly model.** River (online isolation forest, half-space trees and drift detectors) was
replayed on 75 days of real hourly data from 208 devices and 3,241 incidents before it could be added. At the
same alarm budget it was less precise than a plain per-device robust z-score, so it was left out:
a model is added only when a real-data backtest beats the plain baseline.
[docs/ANOMALY-EVALUATION.md](docs/ANOMALY-EVALUATION.md) has the method, the numbers and the script.

## The security loop (0.3.0)

On a server with [host-guard](https://github.com/855princekumar/host-guard), every run reads host-guard's
export: rules find what needs doing (with the evidence), the local language model recommends one action
from a short list, and Kev decides. Only an alert, a ban of a public address and a hold on an update are
ever taken without a person, and the last two only when Kev agrees; updates, backups and settings always
wait for an administrator. Every decision, with its evidence and sources, is in an audit log and on the
web view's Security page. [docs/SECURITY-LOOP.md](docs/SECURITY-LOOP.md).

0.4.0 reads host-guard's export as host-guard actually writes it (0.3.0 refused it and decided nothing),
cites the closest past cases in every decision, and no longer sends an alert for what host-guard has
already mailed itself. 0.4.1 cites only real precedents: never the finding itself, the same advisory, a
decision from the last hour, or one that was only recorded or is still waiting for a person.

## Part of the Edge Fleet Ecosystem

| Part | Role |
| --- | --- |
| [EdgeShell](https://github.com/855princekumar/edgeshell) | Fleet control plane: collects every node's readings, events and faults into MariaDB and a data lake |
| [SenseHive](https://github.com/855princekumar/sense-hive) | Heartbeat hub: verifies each node's signed MQTT heartbeat and last will |
| [MQTT heartbeat agent](https://github.com/855princekumar/mqtt-heartbeat-service) | On every node: the encrypted heartbeat |
| [StreamBridge](https://github.com/855princekumar/streambridge) | Cameras at the sites, watched through EdgeShell |
| **edge-intelligence** | The analytical engine and its reports |

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q     # each detector, the ML, Kev and the narrative (stand-in servers), the report, the API, settings
ruff check .
```

## Licence

MIT. Kev is Apache-2.0, llama.cpp is MIT and scikit-learn is BSD-3-Clause; each runs as its own library or
service, and models carry their own licences.
