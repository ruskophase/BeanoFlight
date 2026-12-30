# Eight-minute validation after GC cleanup — 30 December 2026

Completed an uninterrupted **480.017-second** All Pass-through run at **6% speaker duty** following the [live-frame and finished-track cleanup](2026-12-30-gc-retention-cleanup.md). Job: `d24af595-a01b-4547-ab2e-0c73424886b7`.

The previous long generation-two pauses did not recur. There were **no full collections during feeding and no recorded GC pauses of 2 ms or longer during feeding**. Two complete calibrated stereo measurements were retained for every confirmed track; overall deadline readiness was **99.235%**. All outputs finished off, control was released, and the original recording-storage configuration was restored.

## Configuration and comparison

The machine was confirmed loaded and ready by the user. The request differs from the [previous seven-minute 6% run](2026-12-30-six-percent-seven-minute-validation.md) only in duration and descriptive purpose. The deployed source differs by the two previously validated cleanup changes; GC policy is unchanged.

- Candidate 11, 60 Hz paired capture; 50 µs trigger LOW, 20 µs illumination lead, 16 µs GUI lag.
- Speaker peak control, 6% duty, initial 37 Hz and five-second adjustment interval. Sampled frequencies were 37–38 Hz.
- Forward conveyor with the same LiDAR feedback: 85 mm target, Kp 5, Ki 1, base 60 steps/s, acceleration 10 steps/s². Conveyor speed varies under feedback.
- Full stereo numerical pipeline, two isolated measurement workers, mock ResNet18 timing, CamL threshold 18, CamR low-contrast fallback 10, guarded tracking continuity.
- Readiness requires two distinct fully measured stereo pairs, mock inference for both pairs and three actual observed positions before a nominal deadline reserving **5 ms valve lead plus 4 ms command notice**.
- All Pass-through: no selection decisions or valve plans. Mock model outputs were discarded.
- Same headless performance settings and startup GC freeze. Diagnostic journals and bounded clips used internal NVMe. No continuous image recording; external SSD sectors written during the trial: **zero**.

## Results

| Measure | Previous run, 7 minutes | Cleanup run, 8 minutes |
| --- | ---: | ---: |
| Confirmed tracks | 4,771 | 5,622 |
| Average confirmed beans/s, including drain arrivals | 11.36 | 11.71 |
| Two complete stereo measurements | 100% | 100% — 11,244 pairs |
| At least three observed positions | 99.916% | 99.964% — 5,620 tracks |
| Full readiness before deadline | 99.162% | 99.235% — 5,579 tracks |
| Complete but late | 36 | 41 |
| Missing third observed position | 4 | 2 |
| Skipped exposures during feeding | 9 | 1 |
| Full GC pauses during feeding | 44.85 ms and 104.42 ms | None |
| Longest camera-processing stall | 110.64 ms | 17.93 ms |

The source delivered 28,964 pairs across startup, feeding and drain. It reported two sequence drops per camera in total: one during startup and one during feeding, at approximately 11.90 seconds. There was no GC pause associated with the feeding gap. The largest reader stall used 5.94 ms of thread CPU within 17.93 ms of wall time; the existing scheduler accounting was disabled, so the remainder cannot be assigned precisely to scheduler wait versus interpreter/lock contention from this trace alone.

The GC counters recorded 73 generation-zero collections, six generation-one collections and exactly two generation-two collections over the entire job. The full collections were **16.56 ms before feeding** and **22.18 ms after feeding**. Both are accounted for outside the feed window. GC detail logging has a 2 ms threshold; smaller collections continued normally. No GC details or slow-frame details were reported dropped.

For a matched 420-second arrival window, the previous run had 4,768 tracks and 99.161% readiness; this run had 4,921 tracks and 99.167% readiness, with 3.2% more arrivals. This is essentially unchanged readiness at a slightly higher observed load, not evidence of a large accuracy gain. The clear result is removal of the long GC stalls and fewer skipped exposures.

## Variation within the run

| Feed minute | Tracks arriving | Beans/s | Ready on time | Misses |
| --- | ---: | ---: | ---: | ---: |
| 1 | 601 | 10.02 | 99.17% | 5 |
| 2 | 724 | 12.07 | 98.76% | 9 |
| 3 | 767 | 12.78 | 99.22% | 6 |
| 4 | 758 | 12.63 | 99.08% | 7 |
| 5 | 746 | 12.43 | 99.33% | 5 |
| 6 | 657 | 10.95 | 100.00% | 0 |
| 7 | 668 | 11.13 | 98.65% | 9 |
| 8 | 692 | 11.53 | 99.71% | 2 |

Nine additional tracks arrived outside the feed window during drain; all were ready on time. Minute tables therefore contain 5,613 tracks rather than the whole-job 5,622. The peak fixed one-second bin was 19 arrivals; the 95th percentile was 16. The busiest ten-second window averaged 14.3 beans/s.

**36 of the 43 misses** occurred in tracks with at least four beans visible together in one of their first three observed frames. This is an association, not proof of one exclusive cause. All 40 failed measurement attempts were recovered by later successful attempts, leaving every confirmed bean with two full pairs. CamR fallback recovered 24 pairs.

The run exceeds 99% overall, but two individual minutes remain below 99%. The denominator is confirmed tracks, not an independent count of all physical beans. This trial does not validate trained-model accuracy, actual valve delivery or physical sorting purity.

## Retention and memory

Pipeline working state peaked at **six tracks**, retired 5,623 tracks including one unconfirmed track, and returned to **zero retained tracks and zero pending measurements** at completion. Historical measurements and final bean records remain in the journal.

Job-service RSS stayed around 497–500 MiB from about minute one until minute six, then rose to about 829 MiB as additional diagnostic clips were retained. The bounded diagnostic buffer peaked at **655.82 MiB**, below its existing 768 MiB limit. Eleven selected clips containing 58 RAW stereo pairs were saved only after outputs stopped. The RSS rise is therefore not a flat-memory result for the whole application; RSS includes these intentionally retained image buffers as well as Python and native allocations. Diagnostic selection limits and skipped clip requests are preserved in the manifest.

The hottest recorded thermal-zone reading increased from about 51.7 °C before the run to 53.8 °C afterwards. These are endpoint readings, not a claim about the maximum temperature throughout feeding.

![Loading, readiness and memory](data/2026-12-30-gc-cleanup/loading-readiness.png)

## Outcome and retained evidence

Keep both cleanup changes enabled. This eight-minute validation supports their intended effect without changing GC thresholds or disabling collection. Remaining deadline misses should be treated as a burst-load/continuity issue to investigate separately; this run does not justify claiming that all timing stalls are eliminated.

The service is running with its normal configuration. Triggers, illumination, conveyor, vibration and valves are off; no active job or operator lease remains. No additional run was started after the eight-minute test.

- [Full analysis](data/2026-12-30-gc-cleanup/summary.json)
- [GC comparison and retention](data/2026-12-30-gc-cleanup/gc-comparison.json)
- [Per-minute CSV](data/2026-12-30-gc-cleanup/minute-summary.csv)
- [Standalone chart PNG](data/2026-12-30-gc-cleanup/loading-readiness.png) · [SVG](data/2026-12-30-gc-cleanup/loading-readiness.svg)
- [Verified final state](data/2026-12-30-gc-cleanup/final-state.json)

Machine-local evidence remains under `var/diagnostics/gc-cleanup-live-8min-20261230/`; its `run1.json` pointer identifies the durable job artifact directory containing `events.jsonl`, the pinned request/result/software records and `diagnostic-clips/manifest.json`. Calibration and nozzle-map fingerprints match the preceding baseline.
