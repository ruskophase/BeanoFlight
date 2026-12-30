# Jetson frame delivery and observation recovery, 21 November 2026

The OpenCV 16-bit lookup reduced median live frame availability by 1.40 ms and reproduced every compared detection-plane pixel. It is enabled in the working tree for the All Pass-through timing profile. Its startup check compares all 65,536 codes with the calibration table and uses the NumPy implementation on older OpenCV builds. The station journal records the backend. The live selective recipes were outside this change.

## Camera delivery

The Jetson used Candidate 3 at 59.5 Hz. Only the camera triggers and strobe ran. No material moved through a workflow, no bean images were written, and the controller returned to idle after each test. The existing FastCap calibration test override was used. These tests measured software timing and did not verify chute arrivals.

| Left detection-plane conversion | Median camera timestamp to frame ready | 99th percentile | Median saving |
|---|---:|---:|---:|
| Existing NumPy lookup | 23.299 ms | 23.809 ms | — |
| OpenCV lookup | 21.895 ms | 22.428 ms | 1.404 ms |
| Fused C average and lookup | 21.333 ms | 21.861 ms | 1.966 ms |

The cameras delivered 1,200 pairs. After 30 warmup pairs, each method processed 390 frames in randomized, balanced groups. There were zero reader sequence gaps, zero unmatched frames and a maximum delivered skew of 1 µs. Separately, the Jetson compared the OpenCV lookup, an OpenCV channel-extraction variant and the fused C loop against the original decoded output on 240 frames from each October recording. Each comparison covered 190,095,360 pixel values. The test also exercised pitched, arbitrary 16-bit input to check rounding. All matched. The fused C implementation remains a benchmark candidate. It saved a further 0.56 ms over OpenCV and would require distributing a native component.

A second, camera-only trial timestamped driver dequeue and shared-memory publication in a temporary FastCap build. Each camera supplied 75 instrumented buffers during the measured window. Median camera timestamp to dequeue was 16.51 ms on each. Dequeue to publication took 2.99 ms on the left and 3.02 ms on the right. The cameras publish concurrently. The two consumer-side snapshot reads together took about 0.67 ms in the first trial. These intervals use the producer's camera-to-host clock mapping.

A third camera-only trial compared the original publisher copy with ARM NEON copies, with and without prefetch. Across 48–49 timed buffers per method per camera, the medians were 3.01 ms for the current copy and 2.95 ms for the alternatives. A periodic full-buffer comparison checked copied bytes on separate frames. Each instrumented trial delivered 630 pairs with zero sequence gaps or unmatched frames. The result supports keeping the existing copy loop. Eliminating a copy through different buffer ownership would require a separate experiment that also verifies synchronized, immutable frames.

## Complete RAW replay and decision timing

The two complete paced replays used 23.38 ms delivery, the median from the previous bean run. Processing time and deadlines were measured on the Jetson. All 21,452 stereo frames were replayed.

| Recording | Confirmed tracks | Both features obtained | Both features in time | Confirmed prediction and features in time | Also met the 30 ms freshness check |
|---|---:|---:|---:|---:|---:|
| 26 October | 1,129 | 1,129 | 1,127 | 1,120 | 1,106 |
| 31 October | 3,331 | 3,328 | 3,324 | 3,298 | 3,284 |

At the timed baseline, 4,340 first-pair comparisons matched the archived lightness and area values exactly. All archived track IDs with reference rows mapped without a split or merge. Holding the recorded computation schedule and forecasts fixed, subtracting the measured OpenCV saving would move **9** more confirmed decisions inside their deadlines. The fused saving would move **14** inside. These are timing sensitivities. Neither replay nor the camera-only comparison measures a physical selection.

## Two recovery experiments

Both recordings were replayed again with a modeled clock charging actual processing time and carrying frame backlog. Ordinary tracking ran first. The probe could inspect the current frame and earlier measurements. Only the scoring used future observations. No experimental candidate updated the ordinary trajectory, changed a measured feature or supplied a valve plan.

**Recovering a second observation.** On the first missed frame after a tentative track's measured stereo pair, the probe searched near the existing predicted position. It used components rejected by the normal detector, required an isolated left candidate and right-camera support, and updated a copy of the existing trajectory filter. The calibrated lightness and area continued to come from the original complete pair.

Of 95 searches, 71 produced a candidate forecast. Of those candidates, 58 had a subsequent ordinary observation. Twenty candidates would have provided a fresh decision on an otherwise missed track and met all three retrospective checks. Those checks were a next observed position within 2 mm of the candidate trajectory, agreement with the final observed gate set, and a crossing forecast within 2 ms of the final observed forecast. These thresholds are experimental. Among the 58, twelve missed the later observed position by more than 5 mm and seven disagreed on the gate set. Thirteen candidates had no later ordinary observation for comparison. These discrepancies warrant retaining the probe for diagnostics. Later forecasts are comparisons, and independent physical association evidence remains unavailable.

**Recovering a right-camera measurement.** When both ordinary localization passes failed, the probe retried at a foreground threshold of 12, with the original measurement mask and shared-assignment checks. Across eight retries it returned three candidate measurements. On the persistently unmeasured track 329, the right area was just 7.6% and 9.6% of the left area on consecutive frames. The third candidate had a 6.7% ratio. For context, the central 99% of archived ratios in the separate 26 October reference recording lay between 34.5% and 165.8%. The comparison describes those reference beans and supplies context for the fragments. The trial provides no basis for counting those small fragments as a full stereo bean.

## Reproduction and scope

Run the numerical experiments on the idle Jetson from the BeanoFlight root. Supply an existing directory for the report files. The recovery probe uses private tracker and detector data for offline analysis. Its candidate decisions have no machine-control interface.

```bash
export PYTHONPATH=src OPENBLAS_NUM_THREADS=1
out=var/decision-coverage/optimization-20261121
mkdir -p "$out"
map=../pinkplane-align/nozzle-map_20261106T122534.718267Z_down-30mm_depth-15mm_wired.json
db=var/machine-jobs/runs/journal.sqlite
.venv/bin/python tools/benchmark_raw_delivery.py ../20261026T*/ ../20261031T*/ \
    --samples 240 --station-journal "$db" --output "$out/green-benchmark.json"
for raw in ../20261026T*/ ../20261031T*/; do
    name=$(basename "$raw")
    bench=(.venv/bin/python tools/replay_decision_coverage.py "$raw" --nozzle-map "$map"
           --station-journal "$db" --parallel-views --cv-threads 2
           --defer-full-search --screen-neighbours --release-ms 23.38)
    "${bench[@]}" --paced --output "$out/$name-baseline.json"
    "${bench[@]}" --model-clock --probe-recovery --output "$out/$name-probe.json"
done
```

The earlier standalone run saved no bean crops, so its two individual exceptions could not be reconstructed from RAW. The camera-only trials used temporary instrumentation. No station service was restarted and no inventory was posted. The 105 regression tests covering RAW, live frame delivery, tracking, prediction, stereo, statistics and machine jobs passed. [Numerical results](2026-11-21-optimization-results.json) · [Earlier live bean run](2026-11-21-live-pass-through-shadow.md) · [Archived reference and parity audit](2026-11-20-raw-decision-replay.md)
