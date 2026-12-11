# Extending edge-intelligence

Everything is plain Python with small, separate modules, so it can be bent to
another use case without forking the core.

| To change | Where | How |
| --- | --- | --- |
| A threshold | `config.toml` `[rules]`, or the web view's Settings | docs/CONFIG.md lists every rule |
| Which checks run | `[detectors] enabled` | any of power, thermal, availability, storage, peripherals |
| The data source | `edge_intelligence/files.py` (CSV), `source.py` (EdgeShell's database) | both fill the same `Fleet` (hourly rows, events, faults, peripherals); a new source only has to do the same |
| A new check | a detector plugin (below) | no change to this code |
| The ML | `edge_intelligence/ml.py` | add a function to `analyse()`; its result lands in `report["ml"]` |
| The report | `edge_intelligence/report_html.py`, `engine.markdown()` | the JSON report has everything; render it any way you like |
| The models | `[llm] url`, `[kev] url` | any OpenAI-compatible server for layer 2; any `/v1/systemone` server for layer 3 |

## A detector plugin

A plugin is a function `detect(fleet, recent_days, baseline_days, rules)` that
returns findings, published as an entry point in the group
`edge_intelligence.detectors` of any installed package:

```python
# my_checks/modbus.py
from edge_intelligence.detectors import Finding, WARNING

def detect(fleet, recent_days, baseline_days, rules):
    out = []
    for nid, node in fleet.nodes.items():
        crc = sum(e['count'] for e in fleet.peripherals.get(nid, [])
                  if e['kind'] == 'crc' and e['at'] >= fleet.split)
        if crc > 50:
            out.append(Finding(nid, node['name'], 'modbus-crc', WARNING, 0.7,
                               'Modbus CRC errors: %d in %d days' % (crc, recent_days), {'crc_errors': crc}))
    return out
```

```toml
# my_checks/pyproject.toml
[project.entry-points."edge_intelligence.detectors"]
modbus_crc = "my_checks.modbus:detect"
```

```toml
# config.toml
[detectors]
plugins = ["modbus_crc"]
```

Only installed packages are loaded (by name, from the entry point group), never
a file from a folder, so a plugin is as trusted as any package you install.

## The Fleet object

`fleet.nodes` `{id: {id, name, node_type}}`; `fleet.hourly` `{id: [rows]}` with
`hour, samples, online, reboots, temp_max, throttled, under_voltage, temp_hot,
input_volts_min, disk_max, ...`; `fleet.power`, `fleet.thermal` (events);
`fleet.peripherals` (`bus, device, at, count, kind`); `fleet.faults` (ground
truth); `fleet.start`, `fleet.split`, `fleet.now` (baseline from `start` to
`split`, recent from `split` to `now`).
