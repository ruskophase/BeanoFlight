# Vibration duty and bean loading — 30 December 2026

All four requested one-minute trials completed. Every duty exceeded 99% on-time pipeline readiness in this sweep. **6% is a useful conservative candidate for longer validation:** it produced 10.35 confirmed beans/s during the final forty seconds, matching the proposed 10–11 beans/s target. This was 23.6% less flow than the 7% trial over the same interval.

The 7% trial also achieved 99.73% readiness. These results therefore do not establish that a feed reduction is necessary, or that any one duty will consistently maintain 99% over longer runs. Earlier 7% trials varied substantially.

| Vibration duty | Confirmed tracks | Full-minute beans/s | Final 40 s beans/s | Ready before deadline | Missed readiness |
| --- | ---: | ---: | ---: | ---: | ---: |
| 5.5% | 504 | 8.40 | 8.72 | 500 / 504 — 99.21% | 4 |
| 6.0% | 560 | 9.33 | 10.35 | 559 / 560 — 99.82% | 1 |
| 6.5% | 669 | 11.15 | 12.40 | 666 / 669 — 99.55% | 3 |
| 7.0% | 731 | 12.18 | 13.55 | 729 / 731 — 99.73% | 2 |

“Full-minute beans/s” divides every confirmed track, including drain arrivals, by recorded active feeding time. The final-forty-second column counts first observations from 20 to 60 seconds after feed acknowledgement, excluding drain arrivals. This later interval reduces the influence of startup but should not be read as proof that flow had reached a steady state.

Across the four runs, all 2,464 confirmed tracks received two full stereo measurements. All but one received three actual observed positions. Complete readiness was on time for 2,454 / 2,464 tracks, or 99.59%. The 6.5% run's three misses included one missing third observation; the other nine misses across the sweep completed the requirements late. No skipped exposures were reported during feeding in any run.

## Arrival-rate progression

Each cell is confirmed beans/s in the indicated ten-second interval after feed acknowledgement.

| Duty | 0–10 s | 10–20 s | 20–30 s | 30–40 s | 40–50 s | 50–60 s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 5.5% | 7.2 | 7.8 | 8.6 | 9.3 | 8.1 | 8.9 |
| 6.0% | 6.3 | 7.6 | 9.7 | 10.1 | 10.7 | 10.9 |
| 6.5% | 7.9 | 9.1 | 11.8 | 12.1 | 12.5 | 13.2 |
| 7.0% | 9.2 | 9.0 | 12.9 | 11.6 | 14.1 | 15.6 |

Flow was still increasing towards the end of several trials, particularly 7%. The final-thirty-second averages were 8.77, 10.57, 12.60 and 13.77 beans/s respectively. A longer run is needed to observe the eventual loaded operating rate.

## Crowding and short bursts

“Crowded” means at least four observed tracks were present in a frame during a bean's first three actual observations, using the same definition as the previous feed-rate analysis.

| Duty | Crowded confirmed tracks | Misses in that group | Maximum arrivals in a fixed one-second bin |
| --- | ---: | ---: | ---: |
| 5.5% | 19 / 504 — 3.77% | 1 | 13 |
| 6.0% | 8 / 560 — 1.43% | 0 | 16 |
| 6.5% | 24 / 669 — 3.59% | 2 | 16 |
| 7.0% | 55 / 731 — 7.52% | 2 | 20 |

The lowest crowding was observed at 6%, but one run at each setting cannot separate the duty effect from random clustering or changing tray load. Readiness did not decline monotonically with duty. The sweep supports an approximate duty-to-loading relationship; it is not a calibrated prediction for every bean mixture or hopper condition.

## Conditions and interpretation

Tests ran in the requested ascending order, each with its own 60-second automatic stop and full output cleanup. Actual total active time was 240.019 seconds. The user supplied an estimated seven minutes of beans; only the four planned minutes were used. Flow continued through the end of each trial.

All runs retained Candidate 11, 60 Hz cameras, 50 µs trigger LOW, 20 µs illumination lead / 16 µs GUI lag, the current calibration and seven-valve map. Speaker duty was the only difference between prepared requests. Peak tracking restarted at 37 Hz and updated every five seconds; sampled running frequency reached about 37.8 Hz. Actual reported duty matched each request. The conveyor retained its existing LiDAR feedback policy, so actual conveyor speed varied.

Two numerical processes, conditional CamR recovery, scoped GC freezing and mock ResNet18 timing remained enabled. Jetson performance clocks were verified before each run. Continuous image recording was disabled; bounded RAW diagnostic clips were retained in RAM and saved after stopping. Numerical journals and artifacts used internal NVMe. The external recording SSD's sector-write counter did not increase during any trial.

“Ready” requires two complete stereo measurements, timing-only mock inference and three observed positions before a deadline reserving 5 ms valve lead plus 4 ms command notice. Valves were disabled and no firing plans were issued. These percentages measure processing readiness among confirmed tracks, not physical sorting success or an independently counted population of every bean passing the cameras.

The next useful validation would be a longer continuous run at 6%, checking whether flow remains near 10–11 beans/s and readiness stays above 99%. Retain 6.5% and 7% as higher-throughput candidates rather than rejecting them on this small sample. No default setting was changed on the basis of this sweep.

## Operating state and evidence

All motors, illumination, triggers and valve outputs are off, control is released and there are no active jobs. Original recording routing was restored. An initial optional temperature-sensor read failed before the first job was created; no feeding occurred in that setup attempt. The helper was adjusted to tolerate unavailable optional sysfs readings, and the evidence was preserved.

- [Machine-readable comparison](../../var/diagnostics/vibration-load-sweep-20261230/comparison.json)
- [CSV summary](../../var/diagnostics/vibration-load-sweep-20261230/comparison.csv)
- [Final output and configuration checks](../../var/diagnostics/vibration-load-sweep-20261230/final-state.json)
- [Prepared requests and execution procedure](../../var/diagnostics/vibration-load-sweep-20261230/README.md)
- [Earlier feed-rate estimate](2026-12-30-feed-rate-target.md)

Each `runN.json` in the batch identifies its job, diagnostics and artifact directory. These contain the exact request, final status, sampled controls, numerical events, per-track arrivals, pipeline analysis and bounded diagnostic clips. Reproduce the comparison with `.venv/bin/python var/diagnostics/vibration-load-sweep-20261230/analyze_sweep.py` from `BeanoFlight`.
