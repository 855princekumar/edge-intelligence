# Streaming anomaly detection with River: evaluated, not added (31 December 2026)

[River](https://riverml.xyz) (BSD-3-Clause) learns online, one reading at a time. Its streaming
anomaly detector, Half-Space Trees, could flag "unusual for this device" combinations of readings
that single-metric rules miss. Before adding a dependency and a new kind of finding, it was tested
on real fleet data against a plain baseline. It did not earn its place, so it is not in
edge-intelligence.

## The test

`bench/anomaly/backtest.py`, on 75 days of real hourly readings from a fleet of 208 devices
(364,798 device-hours; the data stays private, the aggregate results are in
`bench/anomaly/results-2026-12-31.json`):

- every device is replayed hour by hour, with no future data, after a 72-hour warm-up;
- **incidents**: the start of an outage (offline after at least 6 good hours), a reboot, or the start
  of an under-voltage episode: 3,241 in all;
- every detector scores every device-hour, and each gets the **same number of alarms** (a fair
  comparison), at four rates;
- **precision**: the share of alarms followed by an incident on that device within 24 hours;
  **lift**: precision divided by that of random alarms at the same rate;
- the features leave out the incident signals themselves (online, reboots, under-voltage counts).

Detectors:

| Detector | What |
|---|---|
| River Half-Space Trees | each device's scaled readings (CPU, temperature, disk, voltages, throttling), learning online |
| Robust z-score | per device and metric, the largest distance from the median of the last 168 hours, in MADs |
| Random | alarms at random device-hours (the floor) |

## Results

| Alarms per device-week | River: precision (lift) | Robust z-score: precision (lift) | Random: precision |
|---|---|---|---|
| 0.14 | 0.382 (1.50) | **0.913 (3.58)** | 0.255 |
| 0.36 | 0.324 (1.33) | **0.677 (2.77)** | 0.244 |
| 0.72 | 0.305 (1.23) | **0.452 (1.82)** | 0.249 |
| 1.45 | 0.289 (1.19) | **0.360 (1.48)** | 0.243 |

Two other River settings (a week-long window with 25 trees; standard instead of min-max scaling)
gave lifts of 1.05 to 1.68: the same picture. River caught more incidents at the highest alarm rate
(recall 0.24 against 0.10), but with alarms barely better than random, so mostly noise.

## Decision

- **River is not added.** On this data a simple robust statistic, the kind edge-intelligence already
  uses, beats it at every alarm rate, without a dependency.
- The robust z-score's early warnings (0.913 precision at 0.14 alarms a device-week) are worth a
  closer look as an hourly early-warning detector built on what is already here. Before that, its
  lead time has to be measured: an alarm minutes before an incident is less useful than one hours
  before.
- User-defined monitors for other kinds of data do not need River either: they can be built on the
  same robust statistics.

What this does not show: one fleet, one season, incidents taken from the systems' own events rather
than human-labelled faults. Another fleet could differ; the harness is here to rerun.
