# Estimated feed-rate target from saved live trials

Start validation at **10–11 confirmed beans/s**, approximately **600–660 beans/minute**. Relative to the 14.27 beans/s mean during the final 30 seconds of the two most comparable runs, this is a **23–30% reduction**. A practical initial target is 10.5 beans/s, about 26% lower. This is an empirical test target, not an established maximum sustainable throughput.

The comparison uses saved data only. No controls or operating settings were changed and no beans were run for this analysis.

## Evidence most relevant to the retained configuration

Runs 2 and 11 used two numerical workers, normal scheduling and startup-heap GC freezing. Diagnostic instrumentation differed, but neither run used the discarded batching, CPU-placement or priority experiments. Together they completed the full pipeline before deadline for 1,451 / 1,473 confirmed tracks (98.51%).

Dividing each run into ten-second windows and grouping each bean by the arrival rate in its window gives:

| Observed arrival rate | On time / confirmed tracks | On-time readiness |
| --- | ---: | ---: |
| Below 12 beans/s | 584 / 585 | 99.83% |
| 12 to below 14 beans/s | 386 / 396 | 97.47% |
| 14 beans/s or more | 464 / 475 | 97.68% |

Seventeen tracks first appeared after the 60-second feed window; they are included in the whole-run result but excluded from the rate table. Every miss in these two runs is represented in the table.

The full-run averages, which include the initial slow flow, were 13.38 and 11.17 beans/s. During the final 30 seconds they were 15.83 and 12.70 beans/s respectively, averaging 14.27. Consequently a single reduction percentage depends on the reference period. Relative to the latest run's final 30 seconds alone, the 10–11 target is a 13–21% reduction. The absolute arrival-rate target is more useful than a percentage of a motor setting.

## Cross-check using normal-scheduling trials

Including the three-worker trials gives six normal-scheduling, GC-enabled runs: 2, 3, 4, 5, 7 and 11. These should not be treated as six identical tests of the retained two-worker configuration.

| Observed arrival rate, ten-second windows | On time / confirmed tracks | On-time readiness |
| --- | ---: | ---: |
| Below 12 beans/s | 1,914 / 1,918 | 99.79% |
| 12 to below 14 beans/s | 1,421 / 1,446 | 98.27% |
| 14 beans/s or more | 891 / 916 | 97.27% |

The below-12 result remains above 99% when using five-, fifteen- or twenty-second windows: 99.73%, 99.63% and 99.42% respectively. Low-rate periods were disproportionately early in each run, but excluding the first twenty seconds still leaves 768 / 770 on time (99.74%) in the below-12 ten-second windows. This reduces, but does not eliminate, the startup/time confound.

## Bursts are the stronger warning

In the two-worker runs, **19 of 22 misses** involved beans whose first three actual observations included a frame containing **at least four observed tracks**. This group contained only 144 of the 1,473 confirmed beans. The other 1,329 beans had three misses, giving 99.77% on-time readiness.

Across all six normal trials, 42 of 54 misses were in the four-or-more group. A separate check based on neighbouring arrival times also concentrates misses in short bursts. This is evidence of a crowding association; it does not attribute every miss to CPU contention, since overlap and track quality can also vary with crowding.

Reducing the average while continuing to deliver the same dense clumps may therefore be less effective than improving spacing. Aim for the target with an even flow, and monitor both the rolling arrival rate and the frequency of crowded frames.

## Meaning and limits of the target

“On time” here requires two fully measured stereo pairs, mock ResNet18 inference completion and three actual observed positions before the nominal valve deadline. That deadline reserves the existing 5 ms valve lead and 4 ms command notice. These trials issued no valve plans; this is processing readiness, not physical sorting or capture efficiency. The denominator is confirmed tracks, not an independently counted population of every bean passing the cameras.

These are post-hoc comparisons within short runs, not randomized tests of different feeder rates. Correlated misses within bursts limit what can be inferred from independent-binomial confidence intervals. A longer continuous run at a steady 10–11 beans/s is needed to verify the proposed target before claiming sustained 99% performance.

Do not translate a 25% reduction in measured throughput into a 25% change in speaker duty or conveyor speed: the conveyor uses LiDAR feedback and the relationship between the controls and bean flow has not been calibrated. Keep the 60 Hz camera rate and 5 ms valve lead unchanged for a feed-rate comparison.

## Reproduction

Run `.venv/bin/python var/diagnostics/feed-rate-analysis-20261230/analyze.py` from `BeanoFlight`. It reads the journal using SQLite read-only mode, verifies whole-run counts against saved status, and writes derived analysis files only.

- [Analysis summary and sensitivity checks](../../var/diagnostics/feed-rate-analysis-20261230/summary.json)
- [Per-track analysis](../../var/diagnostics/feed-rate-analysis-20261230/tracks.json)
- [Per-window analysis](../../var/diagnostics/feed-rate-analysis-20261230/bins.json)
- [Underlying live-test report](2026-12-30-live-stalls-and-camr-validation.md)
