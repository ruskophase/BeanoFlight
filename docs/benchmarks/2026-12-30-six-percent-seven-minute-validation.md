# Seven-minute continuous validation at 6% — 30 December 2026

The full 420-second run completed and met the **99% aggregate readiness target**: 4,731 of 4,771 confirmed tracks were ready before deadline, **99.16%**. Every confirmed track received two complete stereo measurements. Performance was not uniformly above 99% in every minute: the second minute reached 98.05%, while the other six exceeded 99%.

| Measurement | Result |
| --- | ---: |
| Active feeding | 420.010 s |
| Confirmed tracks | 4,771 |
| Average tracked beans/s | 11.36 |
| Two complete stereo measurements | 4,771 / 4,771 — 100% |
| Three actual observed positions | 4,767 / 4,771 — 99.92% |
| Complete readiness before deadline | 4,731 / 4,771 — 99.16% |
| Requirements complete, but late | 36 tracks |
| Missing a third observed position | 4 tracks |
| Skipped exposures during feeding | 9 |

All outputs stopped automatically, control was released and the normal recording configuration was restored. Valve firing remained disabled throughout.

## Flow and readiness by minute

| Feed minute | Confirmed arrivals | Beans/s | Ready on time | Misses |
| --- | ---: | ---: | ---: | ---: |
| 1 | 675 | 11.25 | 99.26% | 5 |
| 2 | 719 | 11.98 | 98.05% | 14 |
| 3 | 642 | 10.70 | 99.53% | 3 |
| 4 | 679 | 11.32 | 99.41% | 4 |
| 5 | 743 | 12.38 | 99.46% | 4 |
| 6 | 683 | 11.38 | 99.41% | 4 |
| 7 | 627 | 10.45 | 99.04% | 6 |

Three additional confirmed arrivals fell outside the fixed 0–420-second feed window; all were ready on time and are included in the overall result. Minute assignment uses each track's first observed frame and its recorded monotonic capture time, relative to feed acknowledgement. Capture times were available directly for every track, so no interpolation was needed.

The later six minutes averaged 11.37 beans/s. This is higher than the 10.35 beans/s observed during the final forty seconds of the earlier one-minute 6% test. Duty alone does not pin the arrival rate: tray loading, clustering and the existing speaker/conveyor feedback can change it. The highest fixed one-second count was 19, and the 95th percentile was 15.

![Loading and readiness over seven minutes](../../var/diagnostics/vibration-six-percent-7min-20261230/loading-readiness.png)

## Long-run timing finding

Two generation-two garbage collections occurred on the machine-job thread during feeding:

| Time after feed acknowledgement | GC duration | Overlapping camera processing call | Skipped exposures in following reader event |
| --- | ---: | ---: | ---: |
| 198.984 s — about 3:19 | 44.85 ms | 52.02 ms | 2 |
| 399.722 s — about 6:40 | 104.42 ms | 110.64 ms | 6 |

The GC intervals overlap the recorded tracking stages of those processing calls. Both collections reported zero objects collected. Eight of the nine skipped exposures immediately followed these two stalls; the remaining single-exposure gap occurred earlier. These are specific remaining timing interruptions exposed by the longer run. They do not explain every missed deadline: the worst minute was minute 2, before either large in-feed collection.

Startup-heap freezing was active and restored correctly. It moves collection of the initial heap outside feeding, but does not prevent later automatic collections of objects created during a long run. The preparation collection took 16.43 ms before feed acknowledgement; the final cleanup collection took 148.43 ms after feeding. No GC policy or processing code was changed during this validation.

Crowding remains relevant. Of the 40 misses, 26 involved a track whose first three actual observations included a frame containing at least four observed tracks. In minute 2, 11 of its 14 misses met that definition. This is an association, not proof that crowding caused every such miss.

The aggregate 99% target was met, with a modest margin. A useful next investigation is the two long in-feed collections using the saved profiles; simply treating 6% as a guaranteed 10–11 beans/s setting would miss the observed variation. This test does not demonstrate 99% readiness in every minute or under every loading condition.

## Conditions

The request was identical to the previous 6% trial except for its duration and purpose. Candidate 11, the same calibration/nozzle map, 60 Hz cameras, 50 µs trigger LOW, 20 µs illumination lead and 16 µs GUI lag were retained. The conveyor used the same LiDAR feedback policy. Speaker peak tracking began at 37 Hz with a five-second update interval. All sampled running reports confirmed 6% duty; sampled frequency ranged from 37 to 38 Hz.

The All Pass-through diagnostic used two numerical processes, conditional CamR recovery, full stereo measurements and timing-only mock ResNet18 inference. Readiness reserves 5 ms valve lead plus 4 ms command notice. No firing plans were issued. These results concern confirmed tracks and processing readiness, not independently counted physical beans, classification accuracy or physical sorting success.

Headless performance clocks were checked before starting. Continuous image recording was off. The numerical journal and artifacts used internal NVMe; the external SSD recorded zero sectors written during the run. Sixty-five bounded diagnostic RAW pairs were saved after outputs stopped. The hottest reported sensor rose from about 51.3 °C before the run to 54.1 °C afterwards.

## Evidence and reproduction

- [Analysis summary, per-minute timings and GC evidence](../../var/diagnostics/vibration-six-percent-7min-20261230/summary.json)
- [Minute summary CSV](../../var/diagnostics/vibration-six-percent-7min-20261230/minute-summary.csv)
- [Chart PNG](../../var/diagnostics/vibration-six-percent-7min-20261230/loading-readiness.png) and [SVG](../../var/diagnostics/vibration-six-percent-7min-20261230/loading-readiness.svg)
- [Final outputs and configuration checks](../../var/diagnostics/vibration-six-percent-7min-20261230/final-state.json)
- [Run and artifact locations](../../var/diagnostics/vibration-six-percent-7min-20261230/run1.json)
- [Earlier four-duty sweep](2026-12-30-vibration-loading-sweep.md)

From `BeanoFlight`, run `.venv/bin/python var/diagnostics/vibration-six-percent-7min-20261230/analyze.py`, then `/usr/bin/python3 -s var/diagnostics/vibration-six-percent-7min-20261230/plot.py`. Plotting uses the system Python to match its installed Matplotlib/NumPy versions; no environment packages were changed. These tools read the completed numerical journal and saved status; they issue no machine commands.
