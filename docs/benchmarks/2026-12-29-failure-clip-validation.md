# Three 60-second stereo pipeline trials with diagnostic evidence

All three requested live trials completed their automatic 60-second stops. The
machine was stopped and control released after each trial. No valve plans were
issued. The most useful finding is that some remaining misses are caused by
detector filtering and track association, not simply processing time. The best
combined on-time readiness was 97.17%; the 99% goal is still unmet.

## Conditions and results

All trials used 60 Hz paired cameras, the current calibration and seven-valve
map, headless MAXN_SUPER with locked clocks, two isolated numerical workers,
shared RAW buffers and resident mock stereo ResNet18 timing. They used the
`stereo_pipeline_v2` All Pass-through diagnostic profile. A full pair includes
geometry, colour and volume from a distinct stereo frame; mock classification
must also finish for readiness. Mock categories are discarded.

The nominal deadline is **5 ms valve lead plus a separate 4 ms command-notice
allowance**, i.e. nine milliseconds before the predicted nozzle crossing.
These are software readiness measurements, not measurements of S2 receipt,
physical valve actuation or sorting accuracy.

Candidate 11 remained pinned to
`d4c59b2ea5f6ca36b04154f747bf1d0c6c0e2e45a9e4816601b1bcc245be9f3f`.
Camera trigger LOW time was 50 µs; illumination lead/lag was 20/16 µs. Speaker
feedback started at 37 Hz with a 5 s interval and the existing 4 g guard. The
first two trials used its 8% duty; the third requested 7% through a per-job
override. The saved Candidate 11 default remains 8%. Conveyor LiDAR control
remained enabled, with its 85 mm target and PI gains 5/1.

| Trial | Speaker duty | Confirmed tracks | Two full pairs obtained | Three observed positions obtained | Two full pairs before deadline | Both requirements before deadline |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline, diagnostic images off | 8% | 883 | 881 (99.77%) | 868 (98.30%) | 858 (97.17%) | 842 (95.36%) |
| Same settings, diagnostic clips on | 8% | 790 | 785 (99.37%) | 778 (98.48%) | 772 (97.72%) | 759 (96.08%) |
| Lighter feed, diagnostic clips on | 7% | 671 | 669 (99.70%) | 661 (98.51%) | 659 (98.21%) | 652 (97.17%) |

The denominator is **confirmed software tracks**, not an independent count of
physical beans. In particular, the identity-switch examples below mean these
coverage percentages do not establish correct tracking or correct measurement
grouping for every bean. The diagnostic profile measures at most two complete
pairs per track, while collecting further positions for trajectory estimation.

Actual active durations were 60.002, 60.001 and 60.014 s. These are sequential
live workloads, not randomized or identical replay trials. The 7% trial had
about 15% fewer confirmed tracks than the preceding 8% trial, but natural feed
variation prevents attributing that entire difference to duty. Three-position
coverage barely changed. Feed remained present through the final interval.

| Remaining failures or timing | Baseline | Clips, 8% | Clips, 7% |
| --- | ---: | ---: | ---: |
| Fewer than two full pairs | 2 | 5 | 2 |
| Fewer than three observed positions | 15 | 12 | 10 |
| Both requirements missing | 1 | 1 | 1 |
| Complete, but ready too late | 25 | 15 | 8 |
| Mean accepted measurement duration | 11.34 ms | 11.12 ms | 10.91 ms |
| Capture-to-result p99, including failed attempts | 74.95 ms | 72.94 ms | 65.96 ms |
| Queue/transfer p99 | 22.75 ms | 21.08 ms | 17.95 ms |
| Mean mock inference including preprocessing/transfers | 2.93 ms | 2.88 ms | 2.88 ms |
| Sequence drops reported by live reader, per camera | 29 | 14 | 11 |

The two missing-requirement rows overlap; subtract the third row when counting
incomplete tracks. Sequence drops do not by themselves identify whether the
loss originated at capture, publication or reader scheduling. The maximum
reported stereo timestamp skew was 1 µs in each run. Recorded tray RMS ranges
were 2.515–3.323 g, 2.685–3.295 g and 2.402–3.189 g respectively.

## Evidence from the saved clips

1. **A rotating bean is discarded while still clearly visible.** In the 8%
   diagnostic run, clip 2 / track 35 has accepted silhouettes at reader frames
   274 and 275. The next two masks still contain the same isolated bean, but
   its native widths shrink to 44 and 42 pixels and areas to 1,640 and 1,552
   pixels. Both fail the current 50-pixel minimum width and 2,000-pixel minimum
   area. The tracker therefore misses the third and fourth observations.
2. **Filtering can lead to an apparent identity switch.** In clip 4, track 116
   starts near x=527 pixels. At the next frame its own visible silhouette is
   rejected for area/height, and the ID appears on the neighbouring bean near
   x=659 pixels. The original silhouette remains near x=524. The following
   frame rejects it for width alone. This is supported by both the images and
   recorded coordinates, although the full dataset has not been hand-labelled.
3. **The same issue survives lighter feeding.** In the 7% run, clip 2 / track
   126 has one accepted observation at (86, 331), misses the next two visible
   positions, then attaches to an incoming bean at (436, 167). The software
   confirms this as the same track despite the upward and lateral jump. The
   wide uncertainty of a tentative track after missed observations warrants a
   tighter association check.
4. **Some silhouettes are only partially segmented.** In the 8% run, clip 9 /
   track 315 remains visible, but its foreground mask fragments and its main
   component's solidity falls to 0.45 against a 0.55 minimum. This needs local
   segmentation recovery, not simply accepting a partial mask as a complete
   geometry/volume measurement.
5. **Stereo localization needs separate investigation.** Clip 7 / track 208
   has three accepted CamL positions but only one full measurement; two
   attempts report `stereo_crop_unavailable`. The bean is visible in both
   cameras. Its first visible CamL silhouette also fails the width filter,
   delaying track birth by a frame. The saved RAWs allow the right-camera
   projection/search failure to be reproduced without another live run.

The clips are selected evidence, so these examples do not establish the
frequency of each cause across all physical beans. They do establish specific
cases to fix and validate. A lower valve line would provide more processing
time, but would not repair these missing observations or identity switches in
the existing field of view.

## Diagnostic implementation and validation

`diagnostic_clips: true` is an explicit opt-in to the All Pass-through
`stereo_pipeline_v2` profile with ordinary image saving disabled. It retains a
short RAW ring, complete pre-filter CamL labels, accepted detections and track
assignments. Incomplete/late tracks and sequence gaps request bounded clips;
three seeded reference passages per minute are also sampled. The journal
continues to retain numerical failures even when image limits reject a clip.

The image-buffer limit is 768 MiB. The two recorded trials peaked at 727.8 and
735.8 MiB of retained frame arrays. Their recorder costs averaged 0.138 and
0.136 ms per frame (p99 0.185 and 0.180 ms). They saved 12 and 11 clips,
containing 67 and 68 unique RAW stereo pairs. These are **sampled diagnostic
clips**, not continuous recordings or full statistics bundles.

Image files were written to internal storage only after capture and mechanical
outputs had stopped. External-SSD write-sector deltas were zero in all three
trials. Its normal artifact routing was restored afterward. The existing
settings bundles and production detector/tracker rules were not changed.

Validation completed:

- 65 focused tests and eight subtests passed, covering diagnostic ownership,
  memory limits, event overload, request restrictions and existing pipeline,
  live-source and machine-job lifecycle behavior.
- Both archival recordings completed offline Runner checks with hardware
  access forbidden, mock inference, distinct-pair checks, pause/resume and
  final draining. Saved NPZ files were reopened and checked. Replay timing is
  not evidence of live deadline performance.
- The offline renderer successfully generated both actual-run HTML viewers
  and every saved frame image. The analyzer rechecked journal counts and
  distinct measurement frames against the final job metrics.

## Recommended next change

Recover small foreground components as **continuation candidates near an
existing track**, including tentative tracks, while retaining conservative
new-track birth rules. Tighten association against implausible jumps and
ambiguous neighbours. Keep observed positions separate from predicted ones,
and keep full-silhouette measurement checks intact. Add the saved examples as
offline behavioral regressions and check the random reference passages for
false tracks or mergers. Investigate track 208's stereo localization alongside
that work. Only then repeat another bounded live batch and address residual
capture/queue bursts and actual S2 command-admission timing.

## Local evidence

| Trial | Job ID | Analysis |
| --- | --- | --- |
| Baseline | `b861dc84-4d1a-49e9-ad9d-c0900a8ecb71` | [JSON](../../var/diagnostics/failure-baseline-validation-20261229T192504Z/pipeline-analysis.json) |
| Clips, 8% | `21df93e7-f644-4d4b-acf9-cfb824d64abd` | [JSON](../../var/diagnostics/failure-evidence-validation-20261229T192706Z/pipeline-analysis.json) |
| Clips, 7% | `3492a78a-a065-47a7-8289-d7f1c9e0ac0e` | [JSON](../../var/diagnostics/failure-lighter-validation-20261229T193024Z/pipeline-analysis.json) |

- [8% interactive clip viewer](../../var/machine-jobs/runs/21df93e7-f644-4d4b-acf9-cfb824d64abd/diagnostic-clips/review/index.html)
- [7% interactive clip viewer](../../var/machine-jobs/runs/3492a78a-a065-47a7-8289-d7f1c9e0ac0e/diagnostic-clips/review/index.html)
- [Track 35: rejected narrow silhouettes](../../var/machine-jobs/runs/21df93e7-f644-4d4b-acf9-cfb824d64abd/diagnostic-clips/review/clip-02.png)
- [Track 116: apparent neighbour reassignment](../../var/machine-jobs/runs/21df93e7-f644-4d4b-acf9-cfb824d64abd/diagnostic-clips/review/clip-04.png)
- [Track 126: apparent reassignment after two misses](../../var/machine-jobs/runs/3492a78a-a065-47a7-8289-d7f1c9e0ac0e/diagnostic-clips/review/clip-02.png)
- [Component audit](../../var/diagnostics/failure-clips-development-20261229T192044Z/expanded-component-audit.json)

Per-trial directories also contain final status, analysis and comparison
context. Raw event exports are in each job directory. Reproduction helpers and
pre-edit runtime snapshots are under
`var/diagnostics/failure-clips-development-20261229T192044Z/`; replay results are
under `var/diagnostics/failure-clips-replay-validation-20261229/`. The HTML viewers
are local artifacts; this work did not publish an additional web service.
