# CamR dark-bean detection and processing stalls — 30 December 2026

Follow-up: [live validation and retained changes](2026-12-30-live-stalls-and-camr-validation.md) records the subsequent 11 trials, confirmed GC stall, recovered CamR observations and remaining deadline limitations. The account below describes the preceding offline investigation.

The CamR recovery change and two geometry optimisations are installed for the next live validation. The investigation used saved RAWs and numerical events only. No camera capture, feeding, illumination or valve actuation was started. The machine-job service was restarted only while idle, and a final archived-source API replay confirmed that all physical outputs stayed off.

## CamR investigation and retained change

The evaluation covered 384 saved stereo RAW pairs from six live jobs, containing 556 matched left-view observations. These are selected diagnostic clips, not an unbiased sample of all beans. The normal right-view threshold of 18 yielded 513 valid full numerical stereo measurements.

Applying a threshold of 10 globally recovered 17 measurements but lost six previously valid ones, including a close pair whose right-view components merged. A threshold of 14 also introduced regressions. The deployed strategy therefore keeps the primary threshold unchanged and retries **only when the primary right-view localization finds no component**.

The retry uses threshold 10 for both localization and the complete right-view silhouette. It repeats ownership screening for every nearby left detection at that same threshold. The 64-pixel matching radius, component limits, clipped-silhouette rejection and shared-component rejection remain in force. It does not retry an existing accepted pair, a clipped-mask failure or an ambiguous shared-component result. The worker restores the primary threshold and clears threshold-specific geometry caches after each retry, including exception paths.

| Offline check | Result |
|---|---:|
| Previously valid pairs retained | 513 / 513 |
| Additional complete stereo measurements | 17 |
| Total valid measurements in this diagnostic set | 530 / 556 |
| Baseline numerical feature mismatches at 1e-10 tolerance | 0 |
| Local vs isolated-process comparisons | 53, no mismatches |
| Recovered pairs verified in the isolated process | 17 / 17 |
| Left bean paired with a saved empty CamR frame | 72 checks, 0 accepted |

The recoveries span six tracks, including the four later-run dark-bean examples and the two earlier unresolved passages. They are not 17 newly discovered physical beans. Blank-frame checks and ownership regression tests support this conditional strategy, but they are not a formal accuracy/precision guarantee. Existing accepted masks are preserved; this change does not establish ground-truth silhouette or volume accuracy for every bean.

The live All Pass-through `stereo_pipeline_v2` diagnostic profile defaults to `camr_fallback_threshold: 10` when the primary threshold is above 10. Set it to `null` to disable recovery. Archived replays keep recovery disabled unless explicitly requested. Other recipes are unchanged. Each pair records `stereo_foreground_threshold` and `stereo_low_contrast_recovery`; job metrics count attempts and successful recoveries. The setting crosses the isolated-process boundary and is included in detection provenance and saved-clip context.

## Processing-stall investigation

Three standalone 60-second archived replays and a final 60-second replay through the actual job service exercised the numerical workers and timing-only mock ResNet18. Standalone tests prohibited constructing a controller or live camera producer. The final service request explicitly selected the nonphysical `reference` source and checked all hardware outputs repeatedly.

The roughly 30 ms live camera-loop stalls were **not reproduced**. Replay recorded generation-two GC pauses around 19–20 ms outside the slow engine calls; no overlap establishes them as the cause of the live stalls. The short GC collections that overlapped some slow replay frames were approximately a fraction of a millisecond. No garbage-collection policy, thread priority or clock setting was changed.

New opt-in runtime instrumentation records engine stalls of at least 12 ms with detection, coordinate-mapping, tracking and prediction wall times, plus the reader thread's CPU time. GC pauses of at least 2 ms have monotonic timestamps, generation, thread identity and CPU time. GC callbacks only append to a bounded queue; they never write to the journal. The normal reader drains the queue, details are capped, and the callback is removed when the job closes. This will let the next live run distinguish computational work from CPU/GIL waiting and correlate actual GC pauses with skipped exposures.

Serialising the two camera views inside a worker was tested and rejected: on the same 1,559 accepted measurements it increased median kernel time from 8.23 to 8.97 ms and p99 from 10.93 to 12.90 ms. Parallel view processing remains enabled. The normal diagnostic default remains two isolated numerical workers; the previously tested three-worker override remains experimental.

## Geometry optimisations retained

1. Area conversion now undistorts and projects the three finite-difference points together, rather than making separate per-point calls. The right-view homographies are composed once per worker. The one-pixel finite-difference definition and calibration are unchanged.
2. Trajectory uncertainty now evaluates the small covariance quadratic forms directly, avoiding repeated tiny NumPy arrays and matrix multiplications for each gate. Both covariance cross terms are retained.

Across 14,975 saved track states from all four recent live trials, crossing timestamps and selected gate indices were identical. The largest floating-point uncertainty/probability difference was 1.78e-15. Standalone prediction time fell from a mean 0.114 to 0.045 ms per state; p99 fell from 0.189 to 0.082 ms. This is a component benchmark, not the entire pipeline.

On the 513 preserved diagnostic pairs, median full numerical kernel time fell from 8.34 to 7.80 ms; p99 fell from 11.51 to 9.83 ms. In the more representative archived replay with isolated workers, mock inference and clips enabled, mean pair time changed from 11.17 to 10.68 ms, with p99 changing from 16.97 to 16.63 ms. Mean engine time changed only slightly, 4.75 to 4.69 ms. These results show reduced overhead, not proof that the intermittent live stalls or the 99% deadline target are solved. Archived file I/O and pacing differ from live capture.

## Validation and next live comparison

111 tests passed, 18 subtests passed, and one Tk display test was skipped because the Jetson is headless. Tests include fallback restrictions, neighbouring-bean ownership, threshold/cache restoration after failure, unchanged GC policy and callback cleanup, bounded diagnostics, covariance equivalence, batched metric-scale equivalence, the process pipeline and job lifecycle. `git diff --check` passed.

Separate integration replays verified pause/resume and completion on both the reference and white-bean recordings with real numerical processes and mock inference. They checked distinct pair frames, numerical journaling, zero pending measurements at completion, and forbidden controller access. The final service replay completed with configuration unchanged and all outputs off throughout.

Next: reload for up to four 60-second live trials. Begin with two numerical workers, 60 Hz cameras, the existing 7% speaker override and LiDAR conveyor settings, threshold 18 plus conditional CamR threshold 10, 5 ms lead + 4 ms notice, mock inference, and valves disabled. Check the new recovery and stall events before changing worker counts or feed settings. No geometry, nozzle alignment, illumination timing or immutable Candidate 11 bundle was changed.

## Reproducible local evidence

All source snapshots, scripts and JSON results are in `var/diagnostics/stalls-camr-development-20261230T082504Z`. Key files:

- [Global threshold comparisons](../../var/diagnostics/stalls-camr-development-20261230T082504Z/camr-threshold-sweep.json).
- [Conditional recovery results per saved observation](../../var/diagnostics/stalls-camr-development-20261230T082504Z/camr-fallback.json).
- [Preserved-feature and timing comparison](../../var/diagnostics/stalls-camr-development-20261230T082504Z/fallback-comparison.json).
- [Actual process-boundary and empty-CamR checks](../../var/diagnostics/stalls-camr-development-20261230T082504Z/process-and-negative-controls.json).
- [Crossing and uncertainty comparison](../../var/diagnostics/stalls-camr-development-20261230T082504Z/prediction-comparison.json).
- [Numerical-stage replay timings](../../var/diagnostics/stalls-camr-development-20261230T082504Z/offline-runtime-comparison.json).
- [Both-recording lifecycle integration](../../var/diagnostics/stalls-camr-development-20261230T082504Z/runner-validation/results.json).
- [Final service replay and physical output checks](../../var/diagnostics/stalls-camr-development-20261230T082504Z/service-replay/summary.json).

No new live feed run was consumed, and no commit or push was performed.
