# Configuration

One TOML file drives the pipeline: `EI_CONFIG=/path/config.toml` (start from
[config.example.toml](../config.example.toml)). Environment variables override
it. **Secrets are refused in the file**: the database URL, `EI_API_TOKEN`,
`EI_INGEST_TOKEN` and `EI_KEV_API_KEY` go in the environment only.

The web view's **Settings** panel edits `[windows]`, `[rules]`, `[detectors]`,
`[ml]` and `[report]`. A change is checked exactly as at start (unknown rules,
detectors or out-of-range values are refused and nothing is written), saved to
the file, and used from the next run. It never touches a source, a model URL
or a secret.

The brake on wrong tokens is set in the environment only: `EI_AUTH_MAX_FAILURES` (default 10,
1 to 1000) failed token checks from one address within `EI_AUTH_WINDOW_S` seconds (default 300,
10 to 86400), and that address gets HTTP 429 with `Retry-After` until the window passes
([SECURITY-TESTING.md](SECURITY-TESTING.md)).

## Sections

| Section | Keys |
| --- | --- |
| `[source]` | `data_dir` (standalone CSV folder), `out_dir` |
| `[windows]` | `recent_days` (1 to 30), `baseline_days` (7 to 180) |
| `[rules]` | any rule below |
| `[detectors]` | `enabled` (any of `power`, `thermal`, `availability`, `storage`, `peripherals`), `plugins` |
| `[ml]` | `enabled`, `forest`, `clusters` (0 = chosen), `min_faults_for_forest` |
| `[llm]` | `url`, `model` |
| `[kev]` | `url` |
| `[schedule]` | `interval_min`, `report_hour_utc` |
| `[report]` | `organisation`, `title`, `prepared_for` (the HTML report's branding) |

## Rules

| Rule | Default | Meaning |
| --- | --- | --- |
| `p_alert` | 0.01 | A rise this unlikely by chance is reported (exact Poisson tail against the node's own baseline) |
| `trend_days` | 14 | Days of the supply-voltage trend |
| `volts_weak` | 4.85 | Input volts under this: a weak supply |
| `volts_under` | 4.63 | The Raspberry Pi firmware's under-voltage level (the trend's target) |
| `volts_critical` | 4.60 | An under-voltage event this low is critical |
| `volts_slope_per_day` | -0.005 | A falling trend steeper than this is reported |
| `hot_minutes_warning` | 60 | Hot minutes (70 °C and over) in the recent window that make a warning |
| `hotter_by_c` | 5 | Daily peak this many degrees over its usual: "running hotter" |
| `throttled_minutes_warning` | 30 | Throttled minutes that make a warning |
| `uptime_min_drop` | 0.02 | Uptime must fall at least this much (and 3 MADs) below normal |
| `reboots_warning` | 3 | Reboots in the recent window that make a warning |
| `disk_critical`, `disk_warning` | 95, 90 | Disk percent |
| `disk_days_left` | 30 | Report a filling disk this many days ahead |
| `disk_growth_per_day` | 0.05 | Growth (percent a day) under which a disk is not "filling" |
| `peripheral_events_warning` | 3 | Disconnects or errors of one device in the recent window |

Every report lists the rules it used (Method, rules and references), so a
report can always be traced to its settings.
