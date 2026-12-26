# Live sorting job stereo coverage on 20 November 2026

The dominant loss in the latest All Pass-through jobs occurred after tracking. The cameras supplied several synchronized views of most beans, but the machine-job runner admitted one stereo measurement at a time. While it calculated the full feature set for one view, the next eligible view of the same bean often passed.

## Comparison across the move to the Pi

The BeanoSort cutover was at 12:07 SAST on 19 November. The Jetson had been in Headless Performance since 16 November. On inspection, the performance clock service had succeeded, the power mode was `MAXN_SUPER`, both CPU policies were locked at 1.728 GHz, and the graphical target and display manager were inactive. The Jetson was serving machine jobs on port 8091. Its BeanoSort service was inactive and port 8090 had no listener.

| Job start (SAST) | Machine job prefix | Duration | Tracked | At least one pair | At least two pairs | Successful measurement time, median | Delivered stereo frames | Sequence gaps per camera |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 19 Nov 06:35, before move | `e3f70593` | 5 min | 1,361 | 1,302 | 3 (0.2%) | 30.8 ms | 17,929 | 43 |
| 20 Nov 13:47, after move | `da1e20d1` | 5 min | 1,471 | 1,385 | 15 (1.0%) | 29.6 ms | 17,938 | 35 |
| 20 Nov 13:55, after move | `1691990d` | 1 min | 255 | 245 | 5 (2.0%) | 28.9 ms | 3,660 | 45 |

All three used the same machine settings hash, a 59.5 Hz frame rate, All Pass-through, and disabled sorter image saving. Only the one-minute job used the optional FastCam. The before/after machine-runner revisions differed and beans and background workload were uncontrolled. These runs establish that low coverage persisted after the move. They do not isolate the performance effect of moving the web application.

## Where the second observations went

- **Frame delivery.** The latest run logged 45 missing sequence numbers on each camera's latest-frame reader, zero unmatched frames, and at most 1 µs of skew in the delivered pairs. Between the first and last successful bean measurements the processing index advanced from 51 to 3,547 and the right camera sequence from 104 to 3,601. That accounts for one skipped sequence in that interval. The other 44 fell outside it. The journal cannot attribute all 44 individually to startup or drain.
- **Eligibility.** Of the 255 confirmed tracks, 11 were observed on one eligible frame, 26 on two, 202 on three and 16 on four. The median span from the first to the last eligible frame was 33.6 ms. The runner counted 733 eligible bean-frame opportunities across 686 frames, attempted 260 measurements, and recorded 473 skips while busy or handling a competing track. A total of 426 frames contained an eligible bean but admitted no measurement. Of the 260 attempts, 250 succeeded. Seven failed to prepare a stereo crop, two had invalid or clipped silhouettes, and one lacked a component mask.
- **Deadlines.** For the latest job the median capture-to-result-collection time was 61.5 ms and the median capture-to-nominal-deadline interval was 45.3 ms. The median of individual result-minus-deadline differences was 16.7 ms. One of 250 samples was collected by its deadline. All Pass-through reports this as a timing diagnostic and issued zero valve plans. The completion timestamp is taken when the run loop collects the worker result. It includes waiting for collection. A separate worker-finished timestamp would distinguish that delay from feature computation. The two capture-relative intervals use interpolation between adjacent recorded counter/monotonic clock samples. The individual deadline differences use the logged monotonic timestamps directly.

The cutoff recipes have a separate constraint. Once a valid measurement yields a cutoff decision, the runner removes the track from subsequent measurement candidates. Earlier sampling is enabled for these recipes. Collecting a second observation for evidence would need to continue independently of that first decision. These All Pass-through runs did not exercise cutoff timing.

The journal is `var/machine-jobs/runs/journal.sqlite`. For a job ID, the `completed` event supplies the counters and `measurement_failed` supplies reasons. For eligibility, group `observations.tracks` by bean sequence where the track is confirmed and observed on that frame. For gaps between successful samples, subtract the change in `measurement.frame_index` from the change in `measurement.right_frame_index`. [Machine-job runner](../../src/beanoflight/machine_jobs/runner.py) · [Live frame source](../../src/beanoflight/live_source.py)

## Archived RAW timing on the idle Jetson

Replayed every 66th observation from the 26 October 90 steps/s reference recording, using the 320 px calibrated crop, original centroids, backgrounds from frames 2, 8 and 14, one OpenCV thread, and the production stereo measurement function. All 51 samples succeeded. Timings exclude loading the frame from disk and exclude live tracking, journalling and result collection.

| Timed work | Median | 95th percentile |
|---|---:|---:|
| Whole stereo measurement | 25.5 ms | 26.5 ms |
| Stereo crop preparation | 1.4 ms | 1.5 ms |
| Foreground masks for the pair | 2.4 ms | 2.5 ms |
| Selecting and aligning component masks for the pair | 7.8 ms | 8.0 ms |
| Materializing calibrated images, left / right | 5.5 / 5.3 ms | 6.0 / 6.3 ms |
| Extracting view features, left / right | 5.4 / 5.3 ms | 6.3 / 6.3 ms |

Left and right colour processing overlap. Adding their wall times would overstate total latency. Component selection currently labels the entire foreground image for each view. The full feature calculation includes colour, focus and silhouette statistics. [Measurement implementation](../../src/beanoflight/machine_jobs/measurements.py) · [Component masks and features](../../src/beanoflight/statistics_features.py)

## Next performance test

Use a paced replay of identical RAW input to compare the current machine-job runner with a bounded path that retains two distinct stereo observations promptly and defers population statistics. The August inference-attached five-minute live run achieved two observations on 6,913 of 6,916 confirmed beans using compact features and reused crops. That provides a scheduling reference. Live cutoff recipes still require their exact calibrated L* or projected area. Check value and decision parity, two-pair coverage, capture-to-decision latency, sequence gaps and queue overflow before an attended hardware trial. [August live matrix](2026-08-31-inference-attached-live-matrix.md) · [August feature and scheduling design](2026-08-31-inference-attached-statistics.md)
