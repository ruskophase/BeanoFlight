# What costs the sorter frames and bean measurements

On 21 November 2026 the Jetson ran standalone All Pass-through job `205c98d7-abfe-5096-9e4e-9ac33cfd9732` for 60.002 seconds of feed at 59.5 Hz with Candidate 3. The run issued zero selection commands and made no inventory posting. The controller returned to idle. The investigation used the running service and left production software and settings in place. [Machine results and individual trials](2026-11-21-follow-up-results.json)

## Keep reading the cameras during feed stop

The machine reader advanced from frame 3569 to 3570 across a 285.702 ms gap at the start of drain. Sixteen exposures were skipped while beans could still be falling. The runner calls the two synchronous feed-stop requests before reading the next frame from the latest-frame transport. Across ten completed live jobs, nine had observations on both sides of this transition. Every one of those nine had 8–20 skipped exposures in the interval. The eight with right-camera sequence numbers on both sides independently corroborated the estimates. One job had insufficient observations to estimate the gap. These counts describe delivery to the machine reader. [Runner](../../src/beanoflight/machine_jobs/runner.py) · [Read-only journal audit](../../tools/audit_drain_frames.py)

To isolate the wait, the cameras then ran with both motors already stopped. Six randomized pairs of trials sent the same two stop requests. Each trial inspected forty camera intervals around the request. In one condition the reader waited for acknowledgement. In the other a worker waited while the reader continued.

| Camera reader | Skipped frames in each trial | Total skipped | Longest interval |
|---|---|---:|---:|
| Waited for feed-stop acknowledgement | 22, 10, 17, 18, 14, 16 | 97 | 386.538 ms |
| Continued reading during acknowledgement | 0, 0, 0, 0, 0, 0 | 0 | 16.807 ms |

**First implementation priority.** Issue feed stop immediately and keep processing camera frames while acknowledgement is pending. Record the stop request, acknowledgement, and drain completion separately. Keep the existing valve inhibits and emergency stop effective, handle controller failure explicitly, and allow a full drain interval after acknowledged feed stop. Validate with a fake delayed or failed controller, then with loaded All Pass-through. This experiment measured an orderly stop with stationary motors. Feed-stop latency, emergency-stop behavior, and last-bean coverage under a loaded implementation still need validation.

The live run recorded 37 skipped sequence numbers per camera over its full acquisition period and one unmatched left frame. It had at least one further skip bracketed by right-camera measurements during active feed. The drain fix addresses one repeatable loss mechanism. Its benefit to bean coverage depends on which beans are in flight at that instant.

## Which beans had usable measurements

| Live result | Count |
|---|---:|
| Synchronized pairs processed | 3,674 |
| Confirmed tracks | 252 |
| Tracks with stereo L* and area plus a confirmed forecast by the nominal deadline | 248 |
| Tracks also meeting the 30 ms forecast freshness check | 246 |
| Separate tentative track that never reached confirmation | 1 |

All 42 unsuccessful stereo matches came from four tracks along the same outer image edge, with 20, 12, 6 and 4 attempts each. Review of the saved images showed a large object entering the edge while ordinary beans fell separately. The sensor evidence supports flagging these tracks for review and retaining the original counters. Excluding the edge globally would require checking legitimate trajectories there.

Track 104 demonstrates a different failure. Both cameras show the same falling bean in four consecutive exposures, 1850–1853. The live tracker never confirmed it. In offline replay the first exposure yielded lightness and area and the second supplied another position. The experimental predictor had about 21.7 ms to spare under the modeled timing. An independent foreground measurement in the next exposure fell within 0.05–1.47 mm of the forecast across three thresholds. The first-pair areas differed substantially between views, 11.91 and 3.17 mm². The images establish the missed bean. Feature quality and eventual nozzle position still have separate uncertainty. There was no complete independent count of beans passing the cameras. [Stereo images of the edge object and track 104](2026-11-21-standalone-stereo-evidence.jpg)

**Second priority.** Retain the OpenCV lookup validated in the earlier timing experiment and verify it on a loaded run with the backend recorded. In the fresh selected windows, the NumPy, OpenCV and fused implementations produced identical results for 52 associated centroid observations and 12 complete feature sets. Fourteen of the sixteen windows reproduced the original starting centroid within six pixels using three retained background pairs. The live station used fifteen. The two confirmed tracks that missed the freshness limit exceeded it by 0.15 and 1.15 ms. Both overshoots are smaller than the earlier 1.40 ms median OpenCV saving. Improvement for those individual tracks remains a prediction. The additional native implementation can wait. [Lookup timing and parity trials](2026-11-21-optimization-trials.md)

**Third priority.** Add the second-position recovery to profiling with an explicit provisional identity and measurement quality, and test a motion-consistency check before reattaching tentative tracks. Reviewing five successive exposures from both cameras changes the interpretation of seven previously reported gate disagreements. In four cases (721, 1973, 2189 and 2595), the ordinary tracker subsequently attached to another visible bean. In the other three (1990, 2212 and 2846), forecasts disagreed for the same visible bean. The nozzle crossing was outside the images. Actual gate and capture remain unverified. Keep recovery out of automatic valve decisions pending independent validation. [Archived stereo sequences, with later tracker positions marked by magenta crosses](2026-11-21-archive-gates.jpg)

**Retain the existing right-camera measurement threshold.** All three measurements recovered by the looser threshold outlined a bright fragment of a bean. Their right-to-left area ratios were 6.7–9.6%. Across 45,397 separate archived observations, only nine ratios were below 10%. That ratio is useful for review and has no established universal cutoff. [Right-camera mask overlays](2026-11-21-right-fragments.jpg)

## Inspect or reproduce the evidence

The station saved no continuous RAW recording. An independent observer kept a rolling RAM buffer and retained short windows around missed second hits, missing or late measurements, and ordinary comparison tracks. Sixteen case windows and three background pairs occupy 120 unique synchronized exposures out of 3,770 seen by the observer including startup. The lossless archive is 109 MiB. Each file was compared against the RAM original before releasing that memory. The index records the camera timestamps and sequences in both views. Sensor windows are local to the Jetson. The archive path and checksum are in the [machine-readable results](2026-11-21-follow-up-results.json). The neighboring `methods/` directory contains the experimental scripts, including the hardware trial, for inspection.

From the BeanoFlight repository root the historical comparison can be repeated without starting the machine.

```sh
python3 tools/audit_drain_frames.py var/machine-jobs/runs/journal.sqlite
```

The 105 relevant regression tests passed. A separate SQLite fixture checked measurement events posted out of order, one-sided coverage, and filtering of replay and unfinished jobs. The live feed test and camera-only comparison ended with the controller connected, the lease released, and motors, triggers, strobe, and all gates off.
