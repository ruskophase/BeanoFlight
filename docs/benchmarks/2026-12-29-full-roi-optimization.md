# Full stereo ROI optimization — 29 December 2026

An opt-in numerical measurement profile, `stereo_full_roi_v1`, increased two-pair coverage from 5/901 to 868/874 confirmed tracks in the first 60-second live comparison. It retains the complete calibrated colour and geometry feature kernel. It does not enable classification or valve actuation.

This is a substantial improvement in measurement coverage, but the full 99% timing target is not met: 825/874 tracks (94.39%) had at least one usable pair ready before the nominal deadline, and 649/874 (74.26%) had both. There were at least three trajectory observations for 858/874 tracks (98.17%). Counts refer to confirmed tracks, not an independent count of physical beans.

## Implementation

- Optional stage timing covers camera availability, tracking, stereo preparation, calibrated crops, feature extraction, worker queue and collection. The numerical journal records detailed timing only when requested.
- An exact mask optimization crops connected-component labels before nearest-neighbour expansion, avoiding expansion of the whole sensor mask. This preserves label choice and odd crop origins and is used by the normal measurement path too.
- The new profile reuses the left tracking silhouette and localizes the right reference silhouette. It preserves the existing calibrated feature functions, including Lab, HSV, luminance, chromaticity, focus, full silhouette geometry and the apparent ellipsoid volume proxy.
- Small RAW regions and calibration halos are copied before releasing each camera frame. At most eight observations are pending across tracks. A track can retain at most two successful or pending observations from distinct frame indices. Failed measurements can retry on later observations.
- Work begins on tentative tracks, but numerical evidence is only attached to the inventory after confirmation. Unconfirmed results are journalled separately. Right-camera components claimed by multiple detections are rejected.
- The diagnostic profile is accepted only for All Pass-through with image mode `none`, no cutoff recipe and no FastCam request. Normal sorting recipes and their default measurement mode remain unchanged. The new profile requires an explicit request; it is advertised in the machine catalog.

## Live comparison

Both trials used immutable Candidate 11, 60 Hz cameras, 20 µs illumination lead / 16 µs GUI lag, speaker feedback starting at 37 Hz / 8%, LiDAR conveyor control starting at 60 steps/s forward, headless locked clocks and FDC-free S3 firmware 0.12.6. The nominal valve deadline deducts 4 ms lead and 4 ms actuator notice. Neither run issued valve commands or ran a classifier. Image saving was disabled and artifacts were routed to internal NVMe for the trials.

| Metric | Instrumented full-kernel baseline | Full ROI profile |
| --- | ---: | ---: |
| Confirmed tracks | 901 | 874 |
| Full measured stereo pairs | 676 | 1739 |
| Tracks with colour and volume | 671 (74.47%) | 871 (99.66%) |
| Tracks with two distinct measured pairs | 5 (0.55%) | 868 (99.31%) |
| Tracks with at least one pair ready before deadline | 367 (40.73%) | 825 (94.39%) |
| Pairs ready before deadline | 367 (54.29%) | 1474 (84.76%) |
| Tracks with at least three tracking observations | 897 (99.56%) | 858 (98.17%) |
| Mean full pair measurement time, ms | 31.67 | 14.25 |
| p95 full pair measurement time, ms | 36.88 | 21.52 |
| Median capture-to-result time, ms | See baseline stage evidence | 48.89 |
| Median deadline margin, ms | 1.22 | 23.20 |
| External SSD sectors written | 0 | 0 |

Mean per-pair processing decreased by 55.0% while substantially more pairs were measured. These live populations differ and the change combines smaller regions with earlier, bounded scheduling; it is not a controlled estimate for any one change alone. Per-pair processing excludes waiting in the queue and collection delay. Camera views run partly in parallel, so their stage durations must not be summed.

The ROI trial lasted 60.004 active seconds and completed normally. Speaker RMS ranged from 2.637 to 3.433 g without a fault. No image files were saved and external SSD writes were zero. Outputs were confirmed off, control released and original external-SSD routing restored afterward.

## Fidelity and lifecycle checks

The old measurement implementation and feature kernel were archived before editing. Across 1,000 detected observations in each of the two existing recordings:

| Recording | Both implementations valid | Extra ROI recoveries | Feature mismatches |
| --- | ---: | ---: | ---: |
| Statistics reference | 927 | 7 | 0 |
| White-painted-bean recording | 938 | 5 | 0 |

All original valid measurements were preserved. Colour values matched exactly in the common valid measurements. Maximum absolute volume-proxy difference was 0.000036 mm³; small geometry differences arise from floating-point ellipse fitting at different crop origins. Comparison tolerances were absolute 1e-4 and relative 1e-5. Each of the twelve extra ROI recoveries matched an independent full-sensor feature calculation. Failed/clipped silhouettes were retained as explicit failures.

In isolated recorded-frame comparisons, mean ROI pair time was 7.31/7.08 ms versus 22.15/22.76 ms for the archived reference. Live contention produces higher times, as shown above; offline timings are not used as a live capacity claim.

Replay through the actual Runner checked paused startup, resume, distinct frame identities, two-pair limits, journal serialization and complete drain. Hardware construction was explicitly forbidden. It processed 600 reference frames (87 confirmed tracks, all with two pairs) and 596 white-recording frames (one early track, two pairs); the latter is a lifecycle check, not representative population coverage. A NumPy-integer coordinate serialization issue found during replay was fixed before the live trial.

**109 tests passed**, covering masks, detached buffer lifetime, journal-compatible coordinates, two-observation scheduling, queue bounds, existing measurement invariance, RAW replay, job lifecycle, valve cutoff boundaries and storage. `git diff --check` passed. Test command:

```sh
PYTHONPATH=/home/doceave/Beano/ESP_Web_controller/.venv/lib/python3.10/site-packages \
.venv/bin/python -m pytest -q \
  tests/test_roi_measurements.py tests/test_measurement_profiling.py \
  tests/test_statistics_bundle.py tests/test_decision_features.py tests/test_raw_replay.py \
  tests/test_machine_jobs.py tests/test_machine_cutoff.py tests/test_machine_storage.py
```

## Remaining delays and next validation

The live worker queue had a 20.25 ms p95 and 36.28 ms p99 wait. Capture-to-frame availability averaged 23.60 ms; result collection added 5.76 ms on average. The reader skipped 58 exposures on each camera (source cadence observed by the reader approximately 59.04 Hz despite 60 Hz triggers), and 16 confirmed tracks had only two tracking observations. The twenty failed attempts comprised twelve unavailable stereo matches, four clipped right silhouettes, three shared-right components and one clipped left silhouette. Three confirmed tracks had no valid measurement and another three had only one.

The next engineering targets are to reduce reader-thread preparation/collection work and burst queue delays, preserve three tracking observations, then measure mock ResNet inference concurrently with capture. Classification, dispatch acknowledgement and physical valve timing still require end-to-end validation. A single isolated math-thread-limit experiment did not show a material gain, so no service thread settings were changed.

The separate [inference comparison](2026-12-29-mock-inference-comparison.md) measured approximately 1.34 ms GPU time per stereo bean for ResNet18, 7.06 ms per two camera images for YOLO26n detection and 8.85 ms for YOLO26n segmentation. These are different work units and isolated inference costs. No trained-model accuracy claim is made, and adding inference will consume some of the remaining deadline margin.

## Activation and evidence

The machine service has loaded the new code. To use the diagnostic mode, include these fields in an otherwise normally pinned, authenticated job request:

```json
{
  "recipe": "all_pass_through",
  "image_mode": "none",
  "measurement_profile": "stereo_full_roi_v1",
  "profile_measurements": true
}
```

The user interface does not yet select this experimental profile automatically. Recorded images and ordinary sorting jobs retain their existing measurement behaviour.

Baseline job: `6d8dce5a-706a-42bc-b866-ef73bbf8e8c4`.
ROI job: `2be34516-213a-4b0b-871d-adcccda40c11`.

Detailed live evidence: `/home/doceave/Beano/BeanoFlight/var/diagnostics/roi-validation-20261229T153133Z/` (`analysis.json`, `stage-analysis.json`, outputs, status and clock/storage snapshots).
Journal and software hashes: `/home/doceave/Beano/BeanoFlight/var/machine-jobs/runs/2be34516-213a-4b0b-871d-adcccda40c11/events.jsonl`.
Archived reference, parity results, replay checks, source hashes and exact validation helpers: `/home/doceave/Beano/BeanoFlight/var/diagnostics/measurement-optimization-20261229/`.

Changes remain local and uncommitted.
