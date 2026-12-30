# Stereo pipeline optimization at 60 Hz

The selected implementation uses two isolated numerical processes, fixed shared
memory for RAW frame transfer, a deadline queue and immediate result delivery.
Optional mock stereo ResNet18 inference runs in a third resident process while
the numerical workers calculate geometry, colour and volume. It is available as
the explicit `stereo_pipeline_v2` All Pass-through diagnostic profile. Mock
categories are discarded and cannot initiate valve plans.

The work substantially improves readiness but does **not** establish the 99%
combined target or successful physical sorting. The best no-classifier trial
reached 98.52% combined readiness. The longer trial including mock inference
reached 97.01%.

## Deadline and conditions

These new trials use the operator's **5 ms valve lead**, plus a separate **4 ms
command-notice allowance**: results must be ready nine milliseconds before the
predicted crossing. This is a software readiness test; no valve plan or ESP32
receipt was generated. Crossing predictions and the communication allowance are
not a measurement of actual air/bean interaction.

All runs used the immutable Candidate 11 camera/feed settings, current 2026-12-27
calibration and 2026-12-28 seven-valve map, 60 Hz triggers, headless MAXN_SUPER and
locked clocks. No RAWs or crops were saved. Trial artifacts used the internal
NVMe; external-SSD write-sector counts were zero and its normal routing was
restored after each trial. The existing speaker feedback and 4 g guard remained
enabled. All outputs stopped and controller ownership was released afterward.

Bean flow varies with the LiDAR feeder and available material. These are
sequential live trials with the same settings, not identical replay workloads.
Percentages below use confirmed tracks, without an independent count of every
physical bean.

## Live results

| Trial | Confirmed tracks | Two full pairs obtained | Two full pairs before deadline | Two pairs + three observed positions before deadline |
| --- | ---: | ---: | ---: | ---: |
| Earlier ROI baseline, re-scored for 5 ms lead | 874 | 99.31% | 73.00% | Not instrumented |
| Shared-memory workers, no classifier, 60 s | 813 | 99.38% | 98.89% | 98.52% |
| Same workers, inference in reader process, 60 s | 887 | 99.55% | 97.41% | 96.05% |
| Numerical and inference processes isolated | 1,172 | 99.40% | 98.12% | 97.01% |

The last run was requested for 180 s. Flow dwindled after approximately 100 s
and Stop all was requested at 142.12 s. Its journal therefore ends with
`RuntimeError: Immediate Stop all requested`; this records the deliberate stop.
It is not a completed three-minute sustained-flow test. All 1,172 tracks were
finalized and no measurements were pending before the stop.

In that last run:

- 1,168 tracks had at least one complete measurement (99.66%); 1,165 had two.
- 1,159 had at least three distinct observed positions (98.89%).
- 1,150 had both measured/classified pairs ready before the nominal deadline.
- 1,137 also had the third observed position ready in time.
- 2,333 full measurements were retained. Inference ran on 2,334 pairs; the extra
  timing-only inference was not retained as a confirmed numerical measurement.
- Seven tracks lacked two complete measurements, 13 lacked three positions,
  and two lacked both. Another 17 achieved all requirements after the deadline.
  Their lateness ranged from 0.23 to 23.86 ms; 13 were under 5 ms late.
- Six of the 13 two-position tracks had an observation gap exceeding 25 ms.
  Some short tracks ended well inside the image. Missing detections, overlap,
  association and skipped exposures need examination; lowering the valve line
  alone cannot supply an unobserved third position in the unchanged field of view.

## Timing

| Stage | Earlier ROI baseline mean | Shared memory, no classifier mean | Isolated mock inference run mean |
| --- | ---: | ---: | ---: |
| Full stereo measurement | 14.25 ms | 9.55 ms | 11.19 ms, including inference completion |
| Result collection/delivery | 5.76 ms | 0.78 ms | 0.66 ms |
| Capture timestamp to accepted worker result, including failed attempts | See baseline report | 42.95 ms | 44.76 ms |

The isolated inference process averaged 0.86 ms preprocessing and 2.03 ms
execution including transfers/synchronization, totaling 2.90 ms; p99 total was
4.73 ms. These are live timings under load, not just isolated GPU kernel time.
Numerical work and classification overlap, so their durations must not be added
as though they execute serially. The earlier standalone ResNet/YOLO comparison
remains in [the inference benchmark](2026-12-29-mock-inference-comparison.md).

Native capture instrumentation in the 60 s shared-memory run measured CamL:

- Timestamp to `VIDIOC_DQBUF`: mean 16.57 ms, p99 18.03 ms.
- Dequeue to shared-memory publication: mean 3.13 ms.
- Publication to reader copy starting: mean 0.43 ms.
- Reader copy: mean 0.52 ms.
- Pair assembly to green-plane readiness: mean 1.71 ms.
- Timestamp to green-plane readiness: mean 22.98 ms.

CamR was similar. The observed 16.6 ms sensor/driver interval needs separate
investigation before treating it as either removable or an unavoidable floor.
The opt-in native timing header is version 2 (128 bytes); normal FastCap consumers
still receive the original version 1 header unless timing is requested.

Thread-only experiments regressed under live contention: one worker reached
56.04% two-pair deadline coverage, two workers 59.72%. Sending full RAW arrays
through a serialized process pipe was worse (5.98%) despite fast arithmetic.
The selected process backend transfers full frames through reusable shared
memory, with only small metadata messages crossing the pipe. Its queue is
bounded to eight jobs and reprioritized as trajectory deadlines improve.

## Verification and use

The final shared-memory path was compared against the archived full-feature
kernel on 1,000 observations from each of the two existing recordings:

- 1,865 observations valid in both paths, with **zero feature mismatches** at
  `rtol=1e-5, atol=1e-4`.
- No previously valid observation was lost.
- Twelve additional edge recoveries were independently checked against a
  full-sensor calculation. Clipped/shared/ambiguous silhouettes remain rejected.
- Offline Runner checks exercised both recordings, pause-before-start/resume,
  two distinct measurement frames, isolated mock inference, complete draining
  and a prohibition on opening the hardware controller.
- Focused lifecycle, feature, capture and machine-job tests passed: 89 tests and
  eight subtests. After the final default/cleanup change, the affected subset
  passed again (72 tests and eight subtests). Native FastCap validation passed
  its self-test and 57 Python tests (three skipped).

To request this diagnostic, add these fields to a normal catalog-pinned
`all_pass_through`, `source: live`, `image_mode: none` job request:

```json
{
  "measurement_profile": "stereo_pipeline_v2",
  "measurement_workers": 2,
  "measurement_worker_backend": "process",
  "measurement_valve_lead_ms": 5,
  "mock_inference": true,
  "profile_measurements": true
}
```

`process`, two workers and a 5 ms lead are the defaults for this profile;
mock inference defaults off. The timing model is the local pinned engine
`artifacts/inference-comparison-20261229/mock-stereo-resnet18-fp16.engine`.
Its hash is recorded in every inference event. Valve recipes, image saving,
FastCam and cutoff rules cannot be combined with this diagnostic profile.
Ordinary production recipe behavior and immutable settings bundles are unchanged.

`tools/analyze_stereo_pipeline.py` reads exported events and final status,
checks measurement counts and distinct frames, and reports numerical coverage,
combined readiness, inference timings, capture stages and the short tracks.
`tools/benchmark_roi_measurements.py --pipeline --worker-backend process` repeats
the archived-kernel numerical comparison.

Evidence is retained under `var/diagnostics/pipeline-optimization-20261229/`
(reference snapshots, parity JSON and validation helpers) and the per-run
diagnostic directories. Job IDs:

| Configuration | Job ID |
| --- | --- |
| Earlier ROI baseline | `2be34516-213a-4b0b-871d-adcccda40c11` |
| Two threads | `720e733d-bcf2-45f9-82f7-f6901f31cd86` |
| Serialized full-frame processes | `87f487cb-e177-4f47-adf7-790bc77e6273` |
| One thread | `512e8ebb-56ad-4a75-a373-bb3dc97152d0` |
| Shared-memory processes, no classifier | `40599a16-5b03-420b-87db-77ad0c3445b1` |
| Shared-memory processes, reader-process inference | `db886cd9-33ae-47f5-90e7-b6b984864574` |
| Isolated numerical and inference processes | `7a7223d7-b150-49e4-be7a-1b96205d3711` |

Before changing nozzle height, examine missing third observations and the
remaining burst latency, then repeat with sustained material flow. Actual
trained-model decisions and ESP32 admission timing require a separate validated
sorting test; this work issued no valve commands.
