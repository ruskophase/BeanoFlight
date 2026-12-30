# Timing work before moving the valve line

The operator reports that a 5 ms valve lead is sufficient. Use 5 ms from pulse
start to predicted crossing for the next timing evaluation. The current command
notice allowance is a separate 4 ms, giving a nominal planning deadline 9 ms
before crossing. The completed ROI trial used 4 + 4 ms; its immutable request and
Candidate 11 have not been edited by this analysis.

## Re-score of the existing run

Source job: `2be34516-213a-4b0b-871d-adcccda40c11`, 874 confirmed tracks.
Moving each recorded nominal deadline 1 ms earlier gives:

| Scenario | At least one measured pair on time | Two measured pairs on time |
| --- | ---: | ---: |
| Recorded timing, re-scored for 5 ms lead | 819 / 874 (93.71%) | 638 / 874 (73.00%) |
| Hypothetical immediate result delivery | 841 / 874 (96.22%) | 723 / 874 (82.72%) |
| Hypothetical zero worker-queue and delivery waits | 870 / 874 (99.54%) | 815 / 874 (93.25%) |

The last two rows are counterfactual timing calculations, not measured new runs
or guaranteed improvements. They keep the recorded feature-computation duration,
observations, forecasts and failure cases fixed. Result readiness is capped by
track confirmation: use the tracked timestamp of the first confirmed frame, or
the first accepted measurement timestamp if that frame has no timing record.
Confirmation timing was present for 873 of 874 tracks. Immediate delivery uses
the feature worker's completion timestamp; the zero-queue case additionally
subtracts its recorded submission-to-start interval. These scenarios contain no
classifier execution or actual valve-command delivery and do not require three
tracking observations as part of their on-time test.

## Prioritized work

1. Give completed results a prompt, bounded route to the decision coordinator.
   Collection currently adds 5.76 ms on average, 12.06 ms at p95 and 15.41 ms at
   p99. Avoid waiting for the next reader-loop visit, while keeping track-state
   updates and confirmation synchronized.
2. Keep capture and tracking responsive. Move avoidable stereo preparation and
   feature work off the reader. The last run skipped 58 exposures per camera;
   16 confirmed tracks had only two observed positions. At 60 Hz, three
   consecutive exposures already span 33.33 ms. Lowering the nozzle line does
   not create a missing image in the unchanged camera field of view.
3. Reduce processing bursts and queue delays. Bean pairs currently share one
   worker (with a separate right-view worker); candidate sorting within one frame
   does not reprioritize already submitted work. Test a bounded deadline-aware
   queue and independent workers, then optimize the measured numerical hotspots.
   Benchmark contention before increasing concurrency. Queue wait was 20.25 ms
   at p95 and 36.28 ms at p99. Preserve both full observations and mask-quality
   checks; do not count deferred statistics as measurements ready for a decision.
4. Instrument capture availability more precisely. Camera timestamp to reader
   frame availability averaged 23.60 ms. Add timestamps at native dequeue,
   shared-memory publication, stereo matching and RAW/green-plane preparation
   to separate sensor/driver latency from software delay. Do not assume that
   the entire 23.60 ms is recoverable. Avoid buffering that hides frame loss by
   passing increasingly old frames downstream.
5. Run mock stereo ResNet18 concurrently with live measurement for timing only.
   Start classification on calibrated crops as soon as they are available,
   while subsequent frames refine the trajectory. Include preprocessing,
   transfers and contention, not just its isolated 1.34 ms GPU computation.
   Keep model instances resident and avoid waiting to fill a batch. Mock model
   categories must not determine physical sorting actions.
6. Evaluate the entire deadline under sustained and bursty feed. Report two
   measured/classified pairs, three observed positions and the command delivery
   budget together. Measure the actuator communication path separately as needed.
   A lower-rate comparison can distinguish load-dependent delays from the
   minimum latency. Smoother feeding and better separation may also reduce
   stereo ambiguity without changing the valve height.

For the 858 tracks with three observed positions, the third exposure timestamp
preceded the predicted deadline by a median 51.64 ms at 5 ms lead (minimum
26.46 ms, first percentile 29.48 ms). This is before readout and processing,
uses the prediction at that observation, and excludes the 16 tracks without a
third position. It is evidence of some geometric headroom, not an end-to-end
success rate or validation of the predicted crossing time.

If the full deadline remains short after these changes, assess observing beans
earlier in the camera field of view, or calculate the extra nozzle drop from
the measured residual time deficit and crossing velocity. Revalidate geometry
if the optical arrangement changes. Choose the mechanical change using repeated
runs at the intended feed rate and the tail of the latency distribution.

This step only reviewed code and existing evidence. No machine run or production
settings change was performed.
