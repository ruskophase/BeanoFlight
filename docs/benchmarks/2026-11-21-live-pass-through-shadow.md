# Live All Pass-through timing on 21 November 2026

The Jetson ran standalone job `ecda6911-4f28-5d09-89d9-8d064f9e58bf` from 14:42:03 to 14:43:09 SAST, including setup and drain. Active feed lasted 60.019 seconds with Candidate 3 and the two cameras at 59.5 Hz. The operator supplied a standalone batch. The run made no inventory posting.

## Coverage

| Result | Count |
|---|---:|
| Confirmed tracks | 233 |
| At least one stereo pair with calibrated lightness and projected area before the nominal deadline | 232 (99.6%) |
| Features, confirmed track and crossing prediction available together before the deadline | 231 (99.1%) |
| Also had a visible observation at most 30 ms old when ready | 231 (99.1%) |
| Additional tentative tracks that never confirmed | 3 |

Track 73 yielded both values on frame 1521. The tracker lacked a new observation on frame 1522 and confirmed on frame 1523. The values were available 27.7 ms before the nominal deadline. The first confirmed prediction with those values was ready 2.1 ms late. Track 88 had three left-camera observations. All three stereo matching attempts returned `no_stereo_match`. With image saving off, the journal cannot distinguish a physical occlusion from a localization error for that bean.

## Timing and camera delivery

| Quantity | Median |
|---|---:|
| Camera timestamp to frame available in the runner | 23.38 ms |
| Camera timestamp to tracker complete | 25.88 ms |
| Stereo feature computation for a successful pair | 3.17 ms |
| Camera timestamp to both feature values | 31.13 ms |
| Time remaining when the first confirmed prediction and both values were ready | 19.30 ms |

The cameras delivered 3,675 paired frames with zero unmatched frames and at most 1 µs of pair skew. Each camera reader counted 24 skipped sequence numbers over the whole job. The right camera sequence advanced exactly once per processed frame between the first and last successful bean measurements. Both exceptions fell inside that interval. Frame availability latency at the 99th percentile was 23.80 ms across the job, with a maximum of 151.66 ms.

The earlier one-minute All Pass-through run measured at least one pair for 245 of 255 confirmed tracks and took a median 28.9 ms per successful full-feature measurement. This run used the first usable stereo pair and computed lightness and area only. The batches differed, and FastCam was off for this run. [Earlier live run](2026-11-20-live-job-stereo-coverage.md) · [Archived RAW replay](2026-11-20-raw-decision-replay.md)

## Evidence and machine state

The opt-in profile `stereo_decision_shadow_v1` ran on live camera data. It compared host-monotonic result times against the predicted crossing time less the configured valve lead and a 4 ms notice allowance. All 233 bean records have a Pass-through decision and no issued selection action. The run saved numerical evidence without bean crops, RAW recordings or FastCam video. The camera producer marked the stream as a test because a witness result was unavailable. The journal recorded normal drain, capture termination by SIGINT and completed status. The controller subsequently reported the conveyor, vibrator and triggers off, all three valves closed and its lease released.

The denominators count tracks. Physical throughput and destination arrivals were not independently measured. The machine journal at `var/machine-jobs/runs/journal.sqlite` retains individual `observations`, `measurement`, `shadow_bean` and `bean` events, the `shadow_summary` event and final source statistics under the job ID above.
