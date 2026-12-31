# Deploying edge-intelligence beside EdgeShell

The engine runs on the same server as EdgeShell (or any machine that can reach
the data lake replica). It needs four things: a read-only database account,
the container, optionally a model for the narrative, and optionally Kev.

## 1. A read-only account on the data lake

Create it on the **replica** (the data lake), not on the live database. It
gets `SELECT` on the columns the engine reads and nothing else. In particular
it cannot read a node's password, address or login, or anything about users.

```sql
CREATE USER 'ei_reader'@'%' IDENTIFIED BY 'a-long-random-password';
GRANT SELECT (id, name, node_type, is_active, is_deleted, retired_at) ON edgeshell.nodes TO 'ei_reader'@'%';
GRANT SELECT ON edgeshell.metrics_hourly TO 'ei_reader'@'%';
GRANT SELECT (node_id, kind, started_at, ended_at, last_at, min_input_volts, min_core_volts, throttled)
  ON edgeshell.power_events TO 'ei_reader'@'%';
GRANT SELECT (node_id, started_at, hot_at, ended_at, peak, throttled, under_voltage)
  ON edgeshell.thermal_cycles TO 'ei_reader'@'%';
GRANT SELECT (node_id, component, severity, started_at, created_at, undervoltage_hint)
  ON edgeshell.hw_faults TO 'ei_reader'@'%';
-- EdgeShell 1.23.0 and later: USB, serial and LAN device changes on the nodes
GRANT SELECT (node_id, bus, device, kind, count, at) ON edgeshell.peripheral_events TO 'ei_reader'@'%';
-- 0.4.0, the memory layer (docs/MEMORY.md): alerts, tickets and visit reports, and hardware
-- faults with their outcomes. Without these the memory still works from the other sources.
GRANT SELECT (id, node_name, family, level, state, first_at, last_at, first_text, last_text, count)
  ON edgeshell.inbox_items TO 'ei_reader'@'%';
GRANT SELECT (id, node_name, metric, level, value, threshold, peak, opened_at, cleared_at, last_at)
  ON edgeshell.node_alerts TO 'ei_reader'@'%';
GRANT SELECT (id, subject, category, priority, status, kind, cause, node_name, created_at, updated_at)
  ON edgeshell.issues TO 'ei_reader'@'%';
GRANT SELECT (id, node_name, symptom, status, resolution, updated_at, resolved_at)
  ON edgeshell.hw_faults TO 'ei_reader'@'%';
```

Restrict `'%'` to the engine's container network if you can. The engine also
sets every session read only, so even a wider grant could not write.

The password goes only in the server's `.env` (`EI_DB_PASSWORD`), never in a
file in a repository.

## 2. The container

Copy the services from [docker/compose.example.yaml](../docker/compose.example.yaml)
into the EdgeShell stack's Compose project, so they share its network, and set
in `.env`:

```bash
EI_DB_PASSWORD=...            # the account above
EI_API_TOKEN=$(openssl rand -hex 32)
```

```bash
docker compose up -d edge-intelligence
docker compose exec edge-intelligence edge-intelligence check
docker compose exec edge-intelligence edge-intelligence run --no-narrative --stdout
```

It publishes no port. Reports are in `./data/intelligence/` and at
`http://edge-intelligence:8077/v1/report/latest` on the stack's network
(bearer `EI_API_TOKEN`).

## 3. The narrative model (llama.cpp)

Pick one small instruction model in GGUF format, at 4-bit (`Q4_K_M`), about
2.5 to 3 GB: for example a 4B model from the Qwen or Phi families, whichever
does best on `edge-intelligence evaluate` and on your own reading of a week of
reports. Put it in `./data/models/model.gguf`, then:

```bash
docker pull ghcr.io/ggml-org/llama.cpp:server
docker image inspect ghcr.io/ggml-org/llama.cpp:server --format '{{index .RepoDigests 0}}'
# put that digest in compose (image: ghcr.io/ggml-org/llama.cpp@sha256:...) so updates are deliberate
docker compose up -d llm
```

The compose file caps it at 2 CPUs and 6 GB. On a burstable instance (AWS t3)
the narrative runs once a day, at `EI_REPORT_HOUR_UTC`, when the fleet is
quiet. Watch the CPU credit balance for the first week.

## 4. Kev, the second opinion (optional)

```bash
docker compose --profile kev build kev       # PyTorch CPU build + Kev from its kev-1.0 tag
EI_KEV_API_KEY=$(openssl rand -hex 32)       # in .env; Kev requires it, the engine sends it
EI_KEV_URL=http://kev:8009                   # in .env
docker compose --profile kev up -d kev
```

The first start downloads Kev-0.8B from Hugging Face into `./data/kev-cache`.
Only Kev-0.8B is meant for a CPU-only server; the larger ones need a GPU.

## 5. Is it worth it on your fleet?

```bash
docker compose exec edge-intelligence edge-intelligence evaluate --days 180
```

This answers, from the faults recorded on EdgeShell's Hardware page, how many
of them the engine had flagged beforehand (per component), and how many flags
it put on nodes that never failed. Change thresholds, models or layers only
when this table gets better.

## 6. In EdgeShell

The report is ready for EdgeShell to show as **Insights** (Reports, the node
cards and a dashboard notification). EdgeShell reads it from
`/v1/report/latest` with the token. That screen comes in an EdgeShell release
after this one. Until then the Markdown report is in `./data/intelligence/latest.md`.
