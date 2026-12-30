# Live continuity validation — 30 December 2026

Four authorized 60-second feed runs completed. The revised detector/tracker maintained three observed positions for every confirmed track in the three runs after the status-write fix. The full deadline target remains unproven: three workers achieved 99.34% once but 96.38% on repetition.

The retained runtime fix moves periodic status commits away from the camera loop and into the existing bounded numerical journal. The normal diagnostic worker default remains **two**; three is available as an explicit experimental override. No production recipe or immutable machine settings bundle was changed.

## Conditions and definitions

All runs used All Pass-through, 60 Hz triggers, 50 µs trigger LOW time, 20 µs illumination lead / 16 µs GUI lag, Candidate 11 with a 7% speaker-duty override (37 Hz initial frequency, peak tracking every 5 s), and the existing forward LiDAR conveyor controller (85 mm threshold, Kp 5, Ki 1). Conveyor speed is controlled by LiDAR, not a constant 60 steps/s. Feed continued through each run; counts include the subsequent drain.

The pipeline used the December 27 calibration and December 28 seven-valve map, RAW-green threshold 18, guarded track association with continuation-only small components, and a 3×3 CamR localizer closing kernel. MAXN_SUPER and locked clocks were retained. Before/after temperatures were approximately 49–52.5°C; there is no temperature evidence here for throttling.

“Ready” requires two distinct, fully measured stereo pairs, completed timing-only mock stereo ResNet18 inference for both pairs, and at least three actual observed positions. Predictions do not substitute for observations. The nominal deadline reserves **5 ms valve lead plus 4 ms command notice**. Valve plans were disabled throughout; neither real classification accuracy nor ESP32 command admission was tested.

Percentages use confirmed tracks, not an independently labelled count of all physical beans. Each live run contains different passages, so throughput and tail latency changes are observations rather than a controlled same-input causal comparison.

## Results

| Run | Change | Confirmed tracks | Two full pairs | ≥3 observed positions | Entire workload ready before deadline | Skipped exposures per camera, active feed / whole capture |
|---|---|---:|---:|---:|---:|---:|
| 1 | Updated detector/tracker; 2 workers | 623 | 623 (100.00%) | 621 (99.68%) | 607 (97.43%) | 17 / 19 |
| 2 | Queued status writes; 2 workers | 657 | 656 (99.85%) | 657 (100.00%) | 647 (98.48%) | 1 / 1 |
| 3 | Queued status writes; 3 workers | 758 | 757 (99.87%) | 758 (100.00%) | 753 (99.34%) | 1 / 2 |
| 4 | Same 3-worker settings repeated | 718 | 716 (99.72%) | 718 (100.00%) | 692 (96.38%) | 5 / 5 |

| Run | Worker queue + transfer p99 | Capture → delivered result p99 | Numerical pair time mean / p99 |
|---|---:|---:|---:|
| 1 | 20.21 ms | 69.65 ms | 11.07 / 18.97 ms |
| 2 | 19.16 ms | 68.26 ms | 11.03 / 17.74 ms |
| 3 | 7.51 ms | 63.37 ms | 11.47 / 21.86 ms |
| 4 | 8.52 ms | 72.91 ms | 11.74 / 22.51 ms |

Queue and capture-to-result distributions include unsuccessful attempts; numerical pair time uses accepted pairs. The higher worker count reduced queue tails but increased some worker and camera-thread tails. Across both three-worker runs, readiness was 1,445/1,476 (97.90%); the single 99.34% result does not establish a reliable ≥99% system.

## Implemented fix and checks

In run one, 16 of the 17 recorded reader-gap events coincided with a periodic status commit taking 20–37 ms. The other gap followed a long tracking call. These synchronous SQLite writes competed with the background numerical journal writer; their wait sat directly on the camera-reader path.

`Journal.status()` now copies the status snapshot and queues it alongside numerical events. The same bounded writer preserves ordering and reports failures. The draining status uses that queue too, avoiding an older queued running status overwriting it. Final status is persisted after the journal has drained and closed. Per-event durability and fail-on-backlog behavior are retained.

The first post-fix run reduced total skipped exposures from 19 to one per camera and achieved 100% three-position coverage. The remaining gap followed a roughly 32 ms tracking call, not a status commit. The three-worker repeat also had additional stalls in the tracking/reader path. Their precise origin is not established; garbage collection, scheduling and CPU/GIL contention require direct instrumentation before attribution.

Validation: 68 tests and 8 subtests passed for the journal/lifecycle, pipeline, diagnostic clips and live-source paths. After allowing the explicit three-worker option, all 15 pipeline tests passed, including simultaneous execution, queue capacity, shutdown, and the All Pass-through-only restriction. Snapshot immutability, database blockage, write-failure reporting and final-state ordering have regression coverage. All four live runs completed automatically, retained their numerical events and ended with outputs off and control released. `git diff --check` passed.

## Remaining segmentation issue

Saved clips show two isolated dark beans close to CamL’s right edge / CamR’s left edge: run-two track 338 and run-four track 127. CamL tracked them, but CamR localization failed on some or all exposures. A read-only offline probe used their ten saved observations, held all other settings fixed, and forbade live camera acquisition:

| CamR threshold / matching radius | Track 338 localized | Track 127 localized |
|---|---:|---:|
| 18 / 64 px, current | 0/5 | 1/5 |
| 14 / 64 px | 3/5 | 5/5 |
| 10 / 64 px | 5/5 | 5/5 |
| 18 / 128 px, diagnostic only | 0/5 | 1/5 |

This supports a foreground-threshold issue in those examples, rather than insufficient matching radius. Localization recovery alone does **not** prove complete masks, accurate colour/volume, correct neighbour ownership, or timely readiness. No lower CamR threshold or enlarged matching radius was deployed.

Next work can use the saved clips: validate separate CamR segmentation thresholds across isolated and neighbouring beans, compare complete silhouettes and numerical features, and instrument the remaining long camera-thread pauses. Keep the current valve geometry while investigating these measurable software issues. A fresh live batch is required to validate subsequent changes; this batch used all four authorized feed runs.

## Evidence and final state

Each linked diagnostic directory contains the request, final status, stage analysis, pipeline analysis and output-state checks. Each artifact directory contains complete numerical events plus bounded failure/sample clips and an offline HTML viewer. The selected RAW pairs were buffered in RAM and written to internal NVMe only after outputs stopped; these were not continuous recordings. The four runs saved 249 unique stereo RAW pairs, and clip retention averaged approximately 0.13–0.14 ms per delivered frame. External SSD block counters showed zero sectors written during each trial. Normal external-SSD routing was restored after every run.

- Run 1: `72b7577d-cefa-4114-868f-4a45c8bdea7e` — [analysis](../../var/diagnostics/continuity-run1-20261230T060730Z/pipeline-analysis.json), [saved-pair review](../../var/machine-jobs/runs/72b7577d-cefa-4114-868f-4a45c8bdea7e/diagnostic-clips/review/index.html).
- Run 2: `99fd7c6a-f18e-44f2-8b2c-df4c697b72e7` — [analysis](../../var/diagnostics/continuity-run2-20261230T061134Z/pipeline-analysis.json), [saved-pair review](../../var/machine-jobs/runs/99fd7c6a-f18e-44f2-8b2c-df4c697b72e7/diagnostic-clips/review/index.html).
- Run 3: `57dba3c1-681c-41bd-8e29-d66f187d6b4d` — [analysis](../../var/diagnostics/continuity-run3-20261230T061353Z/pipeline-analysis.json), [saved-pair review](../../var/machine-jobs/runs/57dba3c1-681c-41bd-8e29-d66f187d6b4d/diagnostic-clips/review/index.html).
- Run 4: `9439355d-76c1-47be-ad1d-2cb227822812` — [analysis](../../var/diagnostics/continuity-run4-20261230T061547Z/pipeline-analysis.json), [saved-pair review](../../var/machine-jobs/runs/9439355d-76c1-47be-ad1d-2cb227822812/diagnostic-clips/review/index.html).

Batch scripts, source snapshots, machine-readable comparisons and the edge probe are in `var/diagnostics/continuity-live-batch-20261230T060701Z`. No commit or push was performed.

Provenance note: the first helper attempt failed before job submission and caused no actuation. Its cleanup used a stale pointer and overwrote the older 29 December lighter-feed run’s `comparison-context.json`. That invalid replacement was explicitly marked and the older file replaced with an explanatory metadata-unavailable note; the old request, status, numerical events, RAW clips and published analysis were unchanged. The helper now fails before following a pointer when submission fails. Details are in the batch’s `preflight-note.json`.
