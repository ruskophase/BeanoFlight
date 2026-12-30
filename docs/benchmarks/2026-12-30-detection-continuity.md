# Detection retuning and continuity under the new lighting

The saved RAW clips were sufficient to implement and check improvements without
running the machine. The evidence supports retuning after the lighting changes:
the old foreground threshold removes visible parts of some bean silhouettes.
Size filtering and broad tentative-track associations contribute additional
losses, so a threshold change alone does not fix all reviewed cases.

These changes are enabled in the explicit `stereo_pipeline_v2` All Pass-through
diagnostic profile. Ordinary sorting recipes retain their existing behavior.
This is preparation for another bounded live validation, not evidence that the
99% physical-bean or deadline target has been reached.

## Implemented behavior

- For live pipeline diagnostics, the green-plane foreground difference threshold
  defaults to **18**, down from 22. A sweep of 22, 20, 18, 16, 14 and 12 found
  that 18 recovered the reviewed fragmented silhouette; lower values added no
  further target observations. Archived recordings default to their original
  threshold of 22 because their lighting differs.
- The CamR localizer uses a **3×3 closing filter** instead of 5×5, matching the
  numerical mask filter. With threshold 18, the larger filter bridged a visible
  gap between two beans. The smaller filter kept their components separate.
- Normal birth limits remain 2,000 native pixels of area and 50 pixels of
  width/height. An existing track can consider a solid, unclipped component down
  to half those limits. Such a component cannot create a new bean ID or promote
  a pending top-edge birth. The existing solidity limit is retained.
- Matching checks downward motion and physically plausible lateral displacement,
  and scores distance from the predicted position as well as Kalman distance
  and apparent area. A small continuation candidate must lie within 2 mm of the
  predicted horizontal position; this prevents an off-centre fragment from
  pulling an otherwise stable track sideways. Recovered components use a
  0.75 mm observation standard deviation instead of the normal 0.22 mm, so
  their less stable centroids do not receive unjustifiably high weight.
- Associations require a unique mutual best match. Disputed observations are
  withheld. A clear match to one bean does not suppress the birth of a separate
  nearby bean. Predicted positions are never counted as observed positions.
- Detector and tracker settings, including the CamR closing filter, are written
  to each job journal. Isolated numerical workers receive the same threshold
  and morphology configuration. Numerical completeness, clipping and shared
  component checks remain active.

The lateral allowance is 200 mm/s times elapsed time plus 1 mm. Recorded
99.5th-percentile apparent lateral speeds in the three recent runs were about
57–59 mm/s; the identified ID switches included much larger jumps. Vertical
prediction residuals have a 500 mm/s uncertainty allowance times elapsed time
plus 1 mm. This is an allowance for prediction error, not a cap on downward bean
speed. These gates and the 0.05 association-score margin are logged settings.

## Current-lighting evidence

All 23 clips / 135 saved stereo pairs were replayed. Seven physical bean paths
were manually identified for targeted continuity checks; the remaining clips,
including six random passages, were also processed. This is a diagnostic review
set, not exhaustive independent ground truth for all beans.

| Reviewed case | Same-bean observed positions, before → after | Valid stereo measurements available, before → after |
| --- | ---: | ---: |
| 8% run, original track 35 | 2 → 4 | 2 → 4 |
| 8% run, original track 116 | 1 → 4 | 1 → 4 |
| 8% run, original track 208 | 3 → 3 | 1 → 2 |
| 8% run, original track 315 | 2 → 3 | 2 → 3 |
| 7% run, original track 126 | 1 → 4 | 1 → 4 |
| 7% run, original track 155 | 1 → 4 | 1 → 4 |
| 7% run, original track 214 | 3 → 3 | 0 → 0 |

The counts refer to the reviewed physical bean, excluding observations assigned
to an unrelated neighbour under an old ID. All seven now have at least three
observations on one ID; six have at least two valid stereo measurements. Track
214 still fails stereo localization, so tracking recovery alone is insufficient
there. The offline check attempts every observed pair to examine availability;
the live diagnostic still retains at most two full measurements per track.

The six random passages retained their existing 11 tracks and observation
counts. Across all saved clips, valid numerical observations increased from 125
to 146. Of the original 125, 124 remain valid. The remaining early observation
is rejected when the lower threshold reveals a right-camera silhouette reaching
the image boundary. This rejection is retained rather than treating the clipped
silhouette as complete.

The CamR filter check matters: threshold 18 with the old 5×5 closing filter
yielded four shared-component rejections in the lighter-feed clips; using 3×3
recovered all four. A small captured CamR fixture now tests that specific pair
of adjacent beans. Local and isolated-process numerical workers produced the
same features and rejection reasons on the separation and image-edge examples.

## Archived-recording checks

The complete reference and white-painted-bean recordings are compared with the
original threshold of 22, isolating the tracking changes from lighting retuning.
Both variants see the same frames, and their execution order alternates to
reduce systematic cache bias. The detailed report includes counts, exceptions
and processing times; replay times are not live end-to-end deadline measurements.

| Recording | Frames checked | Confirmed tracks, before → after | Tracks with three observations, before → after |
| --- | ---: | ---: | ---: |
| Reference | 3,601 | 1,129 → 1,131 | 1,108 → 1,122 |
| White-painted beans | 17,851 | 3,331 → 3,349 | 3,166 → 3,279 |

After the complete RAW comparison, final association weighting was validated
against cached numerical detections from all 21,452 frames. The baseline counts
reproduced exactly. Six reference histories and four white-recording histories
are not preserved as the same three-point sequences: these include old ID
switches in close/contact passages and recovered observations replacing later
observations. Detailed exceptions are retained in the report. Raw contact
examples were reviewed. Occlusion and merged silhouettes remain a limitation;
a larger track count alone is not proof of correct physical identity.

## Validation and next run

The affected detector, tracker, analysis, capture, machine-job and full numerical
measurement tests passed: **127 tests and eight subtests**. Tests include seven
saved-data tracking cases, adjacent CamR beans, off-centre fragments, no births
from continuation candidates, ambiguity, motion gates, and preservation of real
observation counts. Four actual saved-pair attempts were also compared through
the isolated process boundary with zero feature/rejection mismatches.

Both recordings also passed a 20-second offline Runner integration check using
the actual isolated numerical workers and resident mock ResNet18. Controller
construction was forbidden. Pause-before-start/resume, two distinct retained
pairs per track, recorded detector settings and final draining were verified.
No valve plans were generated, and both runs ended with zero pending work.

The idle machine-job service was restarted after validation. Its catalog
responded, all mechanical/capture outputs remained off, valve sorting stayed
disabled, and controller ownership was free. The normal external-SSD artifact
routing was retained. No live run was performed during this work.

The next live run should remain 60 seconds, All Pass-through, with 60 Hz cameras,
mock inference and the existing 5 ms valve lead plus 4 ms command notice. Compare
two-pair coverage, three-position coverage, combined readiness, sequence drops
and sampled failure clips. No additional beans were needed for this offline work;
a refill is needed for that live check. Actual valve command delivery has not
been tested by these changes.

The diagnostic request can make the chosen behavior explicit:

```json
{
  "measurement_profile": "stereo_pipeline_v2",
  "detection_threshold": 18,
  "tracking_continuity": true,
  "measurement_valve_lead_ms": 5,
  "mock_inference": true,
  "diagnostic_clips": true
}
```

These options require All Pass-through and ordinary image saving disabled.
`tracking_continuity` defaults true within this diagnostic profile. Detector and
tracker classes retain their original defaults for other consumers.

## Reproduction and local artifacts

- [Final saved-clip replay](../../var/diagnostics/continuity-development-20261229T214051Z/final-clips.json)
- [Threshold sweep](../../var/diagnostics/continuity-development-20261229T214051Z/threshold-sweep.json)
- [Full stereo checks](../../var/diagnostics/continuity-development-20261229T214051Z/clip-measurements.json)
- [Isolated-worker parity](../../var/diagnostics/continuity-development-20261229T214051Z/process-setting-parity.json)
- [Final full-recording association comparison](../../var/diagnostics/continuity-development-20261229T214051Z/archival-tracking-traces-final.json)
- [Runner integration checks](../../var/diagnostics/continuity-development-20261229T214051Z/runner-validation/results.json)
- [Final service and output state](../../var/diagnostics/continuity-development-20261229T214051Z/final-state.json)
- [Reference contact passages](../../var/diagnostics/continuity-development-20261229T214051Z/archival-contact-review.png)

`tools/benchmark_tracking_continuity.py` repeats the saved-clip threshold and
association comparison. `tools/benchmark_tracking_recordings.py` compares full
recordings and can save numerical detection traces for subsequent tracker-only
checks. Raw data, pre-edit snapshots and additional validation helpers remain in
`var/diagnostics/continuity-development-20261229T214051Z/`. Earlier intermediate
reports are retained separately and are not the final validation results.
