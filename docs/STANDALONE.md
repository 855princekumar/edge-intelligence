# Standalone use, minimum specs, and running on a Raspberry Pi

edge-intelligence needs no EdgeShell. Any system that can write a CSV file or
send a JSON POST can use it as its intelligence layer.

## Four ways to connect it

| Way | How | Good for |
| --- | --- | --- |
| **EdgeShell** | `EI_DATABASE_URL` to a read-only account on the data lake (docs/DEPLOY.md) | The edge fleet ecosystem |
| **CSV files** | `EI_DATA_DIR=/data/input` with `readings.csv` (and optionally `events.csv`, `peripherals.csv`, `faults.csv`) | Any system that can export: a historian, a SCADA export, a cron job |
| **Push over HTTP** | `POST /v1/ingest` with `Authorization: Bearer $EI_INGEST_TOKEN`, a JSON list of readings | Loggers, Node-RED, scripts on the devices themselves |
| **Read the results** | `GET /v1/report/latest` (JSON), `.md`, `.html` with `EI_API_TOKEN`, or the web view at `/` | Dashboards, tickets, mail, another system |
| **Any period** | `POST /v1/runs {"from", "to"}`, then `GET /v1/runs/<id>` and `/v1/runs/<id>/report.pdf` (0.2.0) | A report for last month, a site visit, an audit |

The ingest token can only add readings; the API token can only read and change
settings. Neither can do the other's job.

### The CSV files

`readings.csv` (required): `timestamp, node` and any of `online, temperature_c,
throttled, under_voltage, input_volts, core_volts, disk_percent, cpu_percent,
reboot`. One row per reading, at any rate: they are rolled up by the hour.
`timestamp` is ISO 8601 (UTC when no zone) or Unix seconds.

```csv
timestamp,node,online,temperature_c,under_voltage,input_volts,disk_percent
2026-12-01T10:00:00Z,pump-3,1,61.5,0,5.08,41
2026-12-01T10:01:00Z,pump-3,1,61.7,1,4.61,41
```

`events.csv`: `node, kind (under-voltage | brief dip | hot | throttled), start,
end, min_input_volts`. `peripherals.csv`: `timestamp, node, bus (usb | serial |
lan | gpio | i2c | spi), device, event (disconnect | error | timeout | crc),
count`. `faults.csv`: `node, component (power | storage | board | network |
peripheral | enclosure), started_at`: what really failed, so `evaluate` and the
random forest can learn from it.

### Pushing readings

```bash
curl -s https://intelligence.example/v1/ingest -H "Authorization: Bearer $EI_INGEST_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '[{"timestamp": 1764583200, "node": "pump-3", "temperature_c": 61.5, "under_voltage": 0, "input_volts": 5.08}]'
```

Up to 5000 readings and 2 MB per request; every field is checked, and a bad
batch is refused whole.

## Minimum specs (measured)

Layer 1 was measured on a real Raspberry Pi 4 (4 GB) with a fleet of 207 devices over 35 days: 24.8 s for the
whole run (three runs: 24.8, 24.9, 24.9 s), 374 MiB at peak, the board at 61 C at most and never throttled. The
other figures are from an x86 laptop, each part capped by Docker to the CPUs shown.

| Part | Memory | Disk | Time measured | Needs |
| --- | --- | --- | --- | --- |
| Layer 1, statistics | 375 MiB for 207 nodes (under 256 MB for a few dozen) | the package and its two database drivers | 24.8 s for 207 nodes over 35 days on a Raspberry Pi 4; 8.2 s on one laptop core | Python 3.11+ |
| Layer 1, ML: correlations, clusters | the same | the same | seconds | standard library |
| Layer 1, ML: random forest | more (scikit-learn and numpy) | scikit-learn and numpy | under a minute to train on 24 nodes and 8 faults | the `[ml]` extra |
| Layer 2, 0.5B model, 4-bit | 570 MB resident | 0.5 GB | the summary in 15 s, 2 CPUs | llama.cpp |
| Layer 2, 1.5B model, 4-bit | 1.7 GB resident | 1.1 GB | the summary in 26 to 34 s, 2 CPUs | llama.cpp |
| Layer 3, Kev-0.8B | 3.7 GB resident (fp32 on the CPU) | image 2.5 GB, model 1.8 GB | about 6 s per node, 2 CPUs | Python 3.12, PyTorch CPU |

What the small models taught us, measured: a 0.5B model writes a usable
summary only with a repetition penalty and the lists written by code; a 1.5B
model writes better but still made a number up once (thrown away by the
check, then fixed on the retry). Use 4B on a server.

## Tiers

| Where | Run | Leave out |
| --- | --- | --- |
| **Server or VPS** (4 vCPU, 8 GB or more) | Everything: layer 1 with the forest, a 4B model, Kev-0.8B | |
| **Raspberry Pi 5, 8 GB** | Layer 1 with ML, a 1.5B model for the summary | Kev (it fits, but slowly; try it) |
| **Raspberry Pi 4, 4 GB** | Layer 1 with ML, a 0.5B model if you want a summary | Kev |
| **Raspberry Pi 4, 2 GB / Pi 3** | Layer 1 (statistics, correlations, clusters) | the forest, models |

Every layer after the first is optional and the report is complete without it.

## On a Raspberry Pi, without Docker

```bash
sudo apt install -y python3-venv
python3 -m venv /opt/edge-intelligence
/opt/edge-intelligence/bin/pip install "edge-intelligence @ git+https://github.com/855princekumar/edge-intelligence"
# with the random forest: "edge-intelligence[ml] @ git+https://github.com/855princekumar/edge-intelligence"
sudo useradd --system --home-dir /var/lib/edge-intelligence --create-home ei
sudo install -m 644 docs/edge-intelligence.service /etc/systemd/system/
sudo systemctl edit edge-intelligence     # set EI_API_TOKEN, EI_INGEST_TOKEN, EI_DATA_DIR
sudo systemctl enable --now edge-intelligence
```

The unit runs it as its own user with a read-only system, no new privileges and
a memory cap (docs/edge-intelligence.service). With Docker, use
[docker/compose.pi.yaml](../docker/compose.pi.yaml): the same image runs on
arm64.

Serve it behind a TLS proxy (Caddy, nginx) or only on a VPN address
(`EI_BIND=100.x.y.z`): the tokens travel in a header.
