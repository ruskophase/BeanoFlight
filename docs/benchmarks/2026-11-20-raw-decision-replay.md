# Calibrated L* and projected area before a sorting decision

## Trial design

The replay uses both available lossless stereo RAW recordings from 26 and 31 October. It runs the existing detector, tracker, stereo geometry, per-camera calibration and the measured 6 November wired nozzle map. It opens recording files read-only. Each decision sample contains the two calibrated mean L* values and two projected silhouette areas in mm². The recipe inputs are the arithmetic mean of the two L* values and the geometric mean of the areas. Both views must come from the same recorded exposure pair.

Applying the current nozzle map to October images gives a retrospective sorting deadline. The recordings do not contain physical firing outcomes for this trial.

The decision-only kernel reuses the left detector component and refines the right camera position. It reproduces the 3×3 closing used for the reference measurement mask on a local green-plane region, with a full-plane retry at artificial region edges. The 5×5 closing used to locate an object in the right image produced different areas and lightness and failed the initial parity trial. Calibration, demosaicing, colour-mask erosion and Lab averaging use the original sensor coordinates and signal processing. A silhouette that touches a sensor edge, an unavailable counterpart, or two left detections competing for the same right component cannot supply a valid measured pair. A later distinct frame can still succeed. Ordinary processing retains only numbers after releasing a frame.

The replay can start measuring on the first tentative hit. It waits for the existing tracker to confirm identity and yield a trajectory before counting a decision as ready. Each track is scored against the first nominal crossing forecast available together with both measurements, with 4 ms of valve lead and 4 ms of controller notice. The additional freshness check requires an observed track whose frame is at most 30 ms old when the numerical result is available. No command is sent.

Wall-paced tests present frames at the intervals in the RAW metadata. They assume 20 ms from the sensor timestamp to a decoded stereo pair and its detection plane becoming available. That delay is an input to the experiment. The clock includes tracking, matching, both calibrated measurements and accumulated processing backlog. The harness preloads at most 48 archived pairs into RAM per block and suspends the replay clock only for archive I/O. It processes every source frame in order and reports if work falls a frame period behind. Live shared-memory delivery, station journalling, controller transport, valve operation and physical capture are outside this measurement. The parity audit separately attempts every observable track/frame, including after the first successful pair.

## Complete wall-paced results

| Recording | Confirmed | Both values obtained | Both numbers ready by the deadline | Confirmed identity, prediction and values ready by the deadline | Also met 30 ms observation freshness |
|---|---:|---:|---:|---:|---:|
| 26 October | 1,129 | 1,129 | 1,129 | 1,127 | 1,124 |
| 31 October | 3,331 | 3,328 | 3,326 | 3,308 | 3,305 |
| Total | 4,460 | 4,457 | 4,455 | 4,435 | 4,429 |

These trials used parallel camera views, two OpenCV threads, screening of distant neighbours, and deferred full-field recovery. Median measurement work after localization was 2.72 ms and 2.68 ms respectively. Total frame processing at the 95th percentile was 9.15 ms and 7.42 ms. Neither recording accumulated a full frame period of backlog. Both wall-paced runs failed the zero-miss acceptance check. In 14 cases the first usable confirmed forecast and measurement coincided on a frame whose nominal deadline fell within its assumed 20 ms delivery interval.

## Numerical and identity audit

Both recording manifests have continuous camera sequences, zero unpaired frames and a maximum left/right skew of 1 µs. Across 21,452 frames the tracker confirmed 1,129 and 3,331 tracks respectively. The archive bundles contained reference numerical samples for 1,129 and 3,329 track identities. Every archived identity mapped to a confirmed replay track with no splits or merges in the sampled identities. Two additional confirmed tracks in the white-bean recording have no reference rows. Detections that the tracker suppressed or never confirmed are outside this denominator. An independent physical count was unavailable.

| Recording | Tracked bean-frame attempts in exhaustive mode | Valid distinct stereo measurements | Archived rows checked / available | Largest absolute difference, either L* or either area |
|---|---:|---:|---:|---:|
| 26 Oct, 90 steps/s | 4,476 | 4,283 | 3,300 / 3,304 | 0 |
| 31 Oct, white beans | 12,585 | 12,223 | 9,321 / 9,333 | 0 |

The geometric-mean area also agreed exactly on every compared row. Reinspection of the individual frames found a competing left detection for all 16 withheld rows. Six frames in the reference bundles assign the same right centroid to two different left tracks, accounting for 12 of the 16 withheld rows. For example, at white recording frame 14,251, tracks 2,767 and 2,769 were both assigned a 7,744 px right silhouette. The other four withheld rows each compete with a detection that had no exported measurement on that frame. Reporting a separate measured area for each bean would obscure the overlap.

## Controlled comparison

On the 660-frame excerpt beginning at reference frame 820, the same 242 tracks were confirmed in each variant. The full-feature control uses the existing calibrated feature function inside the replay harness. The production machine runner has its own admission and collection schedule.

| Processing method | Both properties available | Confirmed decision by nominal deadline | Also met observed-frame freshness |
|---|---:|---:|---:|
| Full feature function, confirmed hits only | 240 | 15 | 0 |
| Local decision features, confirmed hits only | 240 | 233 | 200 |
| Local features from tentative hits, serial views | 242 | 240 | 230 |
| Parallel camera views, one OpenCV thread | 242 | 240 | 230 |
| Parallel camera views, two OpenCV threads | 242 | 240 | 235 |
| Same parallel settings with earlier rectangular entry | 242 | 240 | 235 |
| Two beans processed concurrently on the same frame | 242 | 240 | 234 |
| Defer full-field recovery until after two attempts | 242 | 240 | 238 |
| Concurrent beans and deferred recovery | 242 | 240 | 238 |
| Screen distant neighbours and defer recovery | 242 | 241 | 239 |

Before adding neighbour screening and deferred recovery, the full paced parallel trial had 1,128 and 3,326 timely numerical measurements and 1,126 and 3,308 timely confirmed decisions. The earlier rectangular-entry rule yielded no additional on-time decisions on this passage. The complete wall-paced validation retained the normal tracker entry rule. The original compact square-ROI prototype also ran on both full recordings. It delivered 1,122 and 3,303 confirmed decisions by their deadlines. The tighter rectangular RAW processing and parallel camera views were selected for full trials. The final variant first localizes the beans requiring evidence. It still checks other left detections whenever their projected position could claim the same right component under the existing component-size and refinement-distance bounds. It also allows a new exposure to be tried before running an expensive full-field recovery. A failed local match remains unresolved. This last combination delivered both numbers on time for all 242 tracks in the excerpt. The outstanding late confirmation was track 247 in the full recording.

## Three tracks without a distinct full stereo measurement

All three were in the white-bean recording.

- Track 329 had two left-camera observations. At the standard foreground threshold the nearby right components contained only 300 and 360 native pixels, below the 600 px right localization minimum. Lowering the threshold from 22 to 8 changed those component areas to approximately 2,588 and 3,272 px in the diagnostic without morphological closing. That threshold change materially changes the area being compared to the recipe.
- Tracks 2,769 and 3,243 each had two opportunities sharing the right silhouette with another left track. Removing morphological closing still gave one principal right component in each case. Raising the threshold produced small, threshold-dependent fragments. Assigning either the combined area or those fragments to an individual bean would require a different measurement model and independent validation.

The two other white-bean tracks involved in those overlaps, 2,767 and 3,242, eventually yielded distinct complete views. Their values arrived 10.0 ms and 5.9 ms late respectively. Together, these two overlapping passages and the low-contrast passage account for all five outstanding misses against the numerical deadline.

Time can also run out after both numbers are already available. On reference track 247, stereo values were ready from frame 1,043. The second tracking hit came on frame 1,046, when only 3.2 ms remained on the first confirmed nominal forecast. The replay models 20 ms before software can see that frame. On the recent five-minute *live* All Pass-through journal, two of 1,471 first confirmed observed forecasts likewise had under 20 ms remaining. These figures describe the forecasts available at the time.

## Validation and next decision

The 101 targeted tests for decision features, RAW sources, stereo crops, tracking, prediction and machine-job behaviour passed. The zero-miss acceptance check failed on both complete recordings. All 4,460 confirmed tracks remain in the denominators. Four full passes over the two recordings and the excerpt comparisons ran offline. The live controller has no call site for this prototype.

The next machine test is an All Pass-through shadow run with crop saving disabled. Record capture, confirmation and decision-ready timestamps and the reason for every unknown or late result. The missed passages specifically warrant testing better physical separation at the feed and more consistent contrast in the right view. Any claim about every physical bean additionally needs an independent count. [Run results and individual misses](2026-11-20-raw-decision-results.json)

## Reproduction

Run from the BeanoFlight root with the recording and wired nozzle-map paths set in the shell.

```bash
export PYTHONPATH=src OPENBLAS_NUM_THREADS=1
recording=../20261026T050213.812362Z-beans-90sps-vib28-gain60-3nozzles-test
nozzle_map=../pinkplane-align/nozzle-map_20261106T122534.718267Z_down-30mm_depth-15mm_wired.json
.venv/bin/python tools/replay_decision_coverage.py "$recording" \
    --nozzle-map "$nozzle_map" --station-journal var/machine-jobs/runs/journal.sqlite \
    --audit --output /tmp/decision-parity.json

.venv/bin/python tools/replay_decision_coverage.py "$recording" \
    --nozzle-map "$nozzle_map" --station-journal var/machine-jobs/runs/journal.sqlite \
    --paced --parallel-views --cv-threads 2 --screen-neighbours --defer-full-search \
    --release-ms 20 --expected-confirmed 1129 \
    --require-zero-misses --output /tmp/decision-timing.json
```

For wall-clock scoring use `--paced`. Add `--require-zero-misses` to enforce coverage, numerical parity on compared rows, archive identity preservation, deadline and freshness. Supply the independent track count with `--expected-confirmed` when checking a whole recording. The report is written before this check. It includes a record for each missed confirmed track. Input recordings and population evidence remain in place. The experiment writes a numerical JSON report and never exports new crops or RAW recordings.

[Decision measurements](../../src/beanoflight/machine_jobs/decision_features.py) · [Replay and scoring](../../tools/replay_decision_coverage.py) · [Live baseline](2026-11-20-live-job-stereo-coverage.md)
