# Live CamR recovery and processing-stall validation — 30 December 2026

The live tests confirmed a real garbage-collection stall and successful recovery of dark CamR observations. They did **not** establish consistent 99% on-time pipeline readiness. The retained configuration uses two numerical processes at normal priority, conditional CamR recovery and scoped startup-heap GC freezing. Unsuccessful scheduling and batching experiments were archived and removed from the active implementation.

Across 11 requested 60-second trials:

| Measurement | Result |
| --- | ---: |
| Confirmed tracks | 7,905 |
| Two complete stereo measurements | 7,901 / 7,905 — 99.95% |
| At least three observed positions | 7,895 / 7,905 — 99.87% |
| Both requirements and mock classification ready before deadline | 7,791 / 7,905 — 98.56% |
| Accepted measurements using CamR recovery | 34, across 22 tracks |
| Bounded diagnostic RAW pairs retained | 606 |

These aggregate results include deliberately experimental configurations. The denominator is confirmed tracks, not an independently labelled count of every physical bean. “Complete” means the measurement passed the current silhouette and ownership checks; it is not a ground-truth guarantee of mask or volume accuracy. Mock ResNet18 outputs were discarded, and no valve plans were issued.

The last trial, back on the retained two-worker configuration, measured 669 of 670 tracks twice and completed all readiness requirements on time for 660 / 670 tracks (98.51%).

## Conditions and feeding allowances

All live trials used Candidate 11 at 60 Hz, 50 µs trigger LOW, 20 µs illumination lead / 16 µs GUI lag, the existing calibration and seven-valve map, and the established 7% speaker override. Speaker peak tracking started at 37 Hz with a five-second interval. Conveyor speed remained under the existing LiDAR feedback controller; it was not a constant-speed test. The nominal deadline reserved 5 ms valve lead plus 4 ms command notice.

All Pass-through, `stereo_pipeline_v2`, full numerical stereo measurements, mock ResNet18 timing and profiling were enabled. Primary detection threshold was 18, with conditional CamR threshold 10 and guarded tracking continuity. Diagnostic clips were retained in bounded RAM and saved after stopping. Continuous RAW recording was off. The external SSD block counter recorded zero sectors written during every live trial; numerical journaling and the post-stop clips used internal NVMe.

The initial five-minute allowance supplied runs 1–4. The next reload replaced the unused minute and supplied run 5. The subsequent six-minute reload supplied runs 6–11. Requested feeding totalled 660 seconds; recorded active time was 660.075 seconds. Every trial completed and released control with all outputs off.

## Live results

“Normal” below includes startup-heap GC freezing; the first run is the pre-change GC baseline. Runs 5 onward also measured worker CPU and GC timing. Runs 7–11 temporarily enabled Linux scheduler accounting, which was restored after each trial.

| Run | Workers / trial | Tracks | Two full pairs | Ready on time | Skipped exposures during feed |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | 2 / GC baseline | 679 | 678 | 675 (99.41%) | 1 |
| 2 | 2 / normal | 803 | 803 | 791 (98.51%) | 1 |
| 3 | 3 / normal | 644 | 644 | 643 (99.84%) | 0 |
| 4 | 3 / normal | 729 | 727 | 715 (98.08%) | 2 |
| 5 | 3 / normal | 766 | 766 | 759 (99.09%) | 2 |
| 6 | 3 / batching | 741 | 741 | 731 (98.65%) | 2 |
| 7 | 3 / normal | 713 | 713 | 703 (98.60%) | 3 |
| 8 | 3 / CPU placement | 751 | 751 | 726 (96.67%) | 9 |
| 9 | 3 / worker nice +5 | 714 | 714 | 708 (99.16%) | 1 |
| 10 | 3 / worker nice +5 | 695 | 695 | 680 (97.84%) | 7 |
| 11 | 2 / normal | 670 | 669 | 660 (98.51%) | 1 |

The beans and arrival patterns differed between runs. These are operational comparisons, not paired trials of identical passages. Three workers reduced queue tails but did not consistently improve complete deadline readiness, so the default remains two.

## Confirmed stall causes and retained changes

In run 1, a generation-two collection lasted **26.48 ms** inside reader frame 1981. The engine call took 33.00 ms, and the next reader event reported one skipped exposure. This directly links that particular live stall to GC.

The retained policy collects before feeding, temporarily freezes the warmed startup heap, then unfreezes and collects after output and worker cleanup. Reference counting and automatic collection of new objects remain active. GC thresholds and the enabled/disabled setting are unchanged. An already-frozen heap owned by another component is left alone. Exception paths restore the heap, including journal-emission failures. In the subsequent 60-second trials, the long full-heap collections were outside feeding; this is not proof that every collection in a much longer continuous run will be short.

This policy is now the default for the live diagnostic pipeline. `runtime_gc_freeze: false` disables it for comparisons. Archived-source replays retain their previous default unless it is explicitly enabled. Other recipes are unchanged.

Worker diagnostics showed only short GC pauses in the inspected numerical processes, around 2 ms. Scheduler accounting confirmed a separate source of jitter: examples in run 7 spent 5.64 and 6.10 ms waiting for a CPU during camera-engine calls. Some numerical tasks waited about 10 ms. In the lower-priority repeat, one task waited 26.79 ms for CPU time. These observations explain part of the remaining delay; they do not attribute every pause to a single cause.

The retained opt-in diagnostics report worker CPU time, GC events, affinity and priority, alongside camera-thread stage timings. Scheduler waiting time is reported only when Linux scheduler accounting is enabled; it is otherwise `null`. The profiler does not enable scheduler accounting itself.

CamR recovery successfully supplied 34 accepted measurements across 22 tracks. The primary mask is still used whenever it succeeds. Recovery still requires a missing primary component and repeats neighbour-ownership checks; ambiguous and clipped primary results are not relaxed. Up to three recovery clips per trial can now be retained for inspection within the existing memory budget. A reviewed recovery clip showed a dark bean at the expected stereo location. This supports the mechanism, but does not establish formal detection precision.

## Experiments not retained

- Changing the Python thread-switch interval from 5 to 1 ms in archived replay did not improve mean or p99 engine time materially. No live runtime switch policy was installed.
- Batching already-queued mock inference requests reduced the inference queue p99 from 7.16 ms in run 5 to 5.89 ms in run 6, but did not establish an end-to-end improvement. It added no deliberate gathering delay. The experimental implementation was removed.
- Disjoint CPU placement increased capture/reader contention and reduced readiness to 96.67%. It was removed.
- Lowering numerical-worker priority initially reached 99.16%, but the repeat fell to 97.84% and exposed long worker scheduling waits. It was removed.

The complete tested variants are archived under the batch directory's `experimental-source/`, including their tests and driver scripts. The active API explicitly rejects those retired overrides rather than silently ignoring them. Historical analysis still understands the old event fields.

## Remaining timing margin

For the six GC-enabled, normal-scheduling trials (2, 3, 4, 5, 7 and 11), 4,319 of 4,325 tracks eventually completed both measurement/observation requirements; 4,271 were on time. Holding those recorded outcomes fixed:

| Target over confirmed tracks | Additional deadline budget needed |
| --- | ---: |
| 99% | 2.432 ms |
| 99.5% | 7.940 ms |
| 99.9% | Not achievable by extra time alone: six tracks lacked a required measurement or observation |

This is retrospective budget arithmetic, not a prediction of a manifold modification. It does not model changed geometry or recover undetected physical beans. The useful next targets are camera-loop delays during bursts and the saved incomplete/overlapping passages. The recorded clips are sufficient to investigate these offline before consuming more beans. A longer uninterrupted live validation remains necessary after a candidate reliably clears the one-minute tests.

## Verification and retained operating state

124 targeted tests passed after removing the unsuccessful experiments. They cover job lifecycle and stopping, numerical processes, recovery/ownership checks, geometry equivalence, bounded diagnostic capture and GC cleanup. `git diff --check` passed. Actual-process comparisons retained numerical equivalence on 53 selected observations, including 17 recoveries; 72 saved empty-CamR negative controls were rejected.

Archived reference and white-bean integration replays checked pause/resume, complete numerical journaling and GC restoration. A final 60-second reference replay through the restarted machine-job service completed with physical outputs off throughout, normal worker priority, unrestricted worker CPU affinity and configuration unchanged.

The machine-job service is running the retained code. All motors, illumination, triggers and valve outputs are off; control is released; there are no active jobs. Normal external-SSD routing is restored and scheduler accounting is back to its original disabled setting. No firmware was flashed and no commit or push was performed.

## Evidence

Batch directory: `var/diagnostics/camr-live-batch-20261230T123119Z`.

- [All trial counts, settings, output checks and budget calculations](../../var/diagnostics/camr-live-batch-20261230T123119Z/comparison.json).
- [Feed allowances and consumed runs](../../var/diagnostics/camr-live-batch-20261230T123119Z/feed-authorizations.json).
- [Retained next diagnostic request](../../var/diagnostics/camr-live-batch-20261230T123119Z/next-diagnostic-request.json). This is a template; it does not start a run.
- [Final service verification](../../var/diagnostics/camr-live-batch-20261230T123119Z/final-service-replay/summary.json).
- [Final machine state](../../var/diagnostics/camr-live-batch-20261230T123119Z/final-state.json).
- [Interactive recovery/failure review from run 3](../../var/machine-jobs/runs/9c080efc-2546-466f-acce-e2fd5cf3625b/diagnostic-clips/review/index.html).

Each `runN.json` identifies its job, artifact directory and detailed `pipeline-analysis.json`, `stall-analysis.json` and, where available, `worker-analysis.json`. `before/` preserves the initial source tree; `experimental-source/` preserves the tested variants before cleanup.
