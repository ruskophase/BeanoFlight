# GC retention cleanup — 30 December 2026

Implemented and activated recommendations 1 and 2 from the [GC investigation](2026-12-30-gc-retention-review.md). These changes retire unnecessary working state; the garbage-collection policy is unchanged. No live bean run was performed during this implementation.

## Changes

- `SharedMemoryRawStereoSource.release_frame()` removes a live stereo-pair entry when the source-owned frame is released. Releasing a detached worker snapshot cannot evict an original frame still in use. Source close also clears remaining live pair entries. Archived RAW replay keeps its immutable stereo-pair index, and live timestamp, skew and delivered-pair statistics remain available.
- `PipelineMonitor.retire()` removes finished-track frame sets, observations, deadlines, readiness flags, samples and attempt counters after pending work completes and the runner queues the final bean record. Late confirmed results remain eligible for their numerical and readiness events. Disappearing tentative tracks preserve successful early/late results as unconfirmed evidence before cleanup. Historical finalized beans cannot repopulate the monitor's confirmation set or create new work.
- Added current/peak retained-track and retired-track counters. The runner's historical bean identities and durable journal evidence remain intact. Cleanup clears monitor-owned state on close without discarding results still owned by the runner.

Only three production files differ from the source snapshot taken before this work: `live_source.py`, `machine_jobs/pipeline_measurements.py` and `machine_jobs/runner.py`. `runtime_gc.py` is byte-for-byte unchanged. Existing startup freeze, collection thresholds and shutdown collection are retained.

## Regression checks

**111 targeted tests passed**, covering live source ownership and statistics, archived RAW replay, deadline workers and process transport, machine job lifecycle, GC policy, runtime timing, diagnostic clips and ROI measurement paths.

The new coverage includes multiple held frames released out of order, duplicate release, detached snapshots, close cleanup, refusal to retire pending work, confirmed results arriving after the track disappears, unconfirmed early/late results, worker failure, historical rows not reviving retired tracks, and preserving runner-owned results through monitor close. A 500-bean lifecycle test retained the entire historical bean dictionary while measuring two pairs per bean: pipeline retention peaked at one track and ended at zero, with 1,000 measurements and 500 readiness events.

## Saved-recording comparisons

Ran the first 60 seconds of each recording with both the pre-change snapshot and the installed source. These were exhaustive, unpaced RAW replays with two numerical worker processes and mock ResNet18 inference. Controller and live-capture constructors were explicitly blocked; the active service's admission lock prevented a concurrent physical job. Original recordings were read without modification.

| Recording | Frames | Confirmed beans | Successful confirmed measurements | Retained tracks at end, before | Retained tracks at end, after | After peak |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Reference | 3,600 | 1,130 | 2,258 | 1,133 | 0 | 7 |
| White-painted beans | 3,570 | 815 | 1,623 | 821 | 0 | 7 |

All **3,881 confirmed measurements**, **1,945 final bean records**, eight successful unconfirmed measurements and 1,916 readiness records matched. Measurement comparisons retain every field except processing duration, host completion/deadline times and their timing-dependent availability flag. Readiness comparisons retain bean identity, measurement frame identities and mock-classification completion. Final bean records, including aggregate features, sample counts, measurement attempts and terminal status, match in full. Failed-measurement and inference-event counts also match.

Every monitored working collection was empty before close in both updated replays. Replay wall times were approximately 89 seconds for the reference segment and 82 seconds for the white segment. **These are correctness checks, not live throughput or deadline measurements.** The original archival data also has its own detection/measurement misses; cleanup intentionally preserves those results.

## Live-source allocation stress check

The installed frame/release methods processed **108,000 tiny synthetic stereo pairs** in 6.33 seconds. The live pair lookup peaked at one entry and ended at zero; detached snapshots and cumulative timestamp/skew/sequence statistics remained valid. The checksum matched the earlier pre-change probe.

This isolated workload retained 50 non-frozen GC-tracked objects, compared with 540,014 in the historical original-lifetime probe. Its explicit full scan took 0.037 ms, compared with 86.44 ms previously, and no automatic collection occurred during the synthetic frame loop. Remaining RSS growth was about 13 MiB, including cumulative scalar statistics. This is not a constant-memory claim for the whole application.

108,000 frames correspond to 30 minutes at 60 Hz, but this was an accelerated allocation/ownership check, **not a 30-minute live run**. The result does not predict a 0.037 ms full-application GC pause. Actual GC pauses, skipped exposures, memory growth and deadline success still need a sustained live validation.

## Activation and next validation

Restarted the idle `beano-machine-jobs.service` at **2026-12-30 15:53:57 UTC** after both replay comparisons passed. The authenticated catalog responded successfully. Machine configuration remained byte-for-byte unchanged; triggers, illumination, conveyor and vibration outputs were off before and after restart. No controller firmware was flashed, no valve connection was reset, and no physical run was started.

Subsequently completed an [eight-minute live validation](2026-12-30-gc-cleanup-eight-minute-validation.md) after the user reloaded beans. It retained the same 6% duty, 60 Hz capture, two workers, mock ResNet18, 5 ms nominal valve lead, All Pass-through recipe and existing GC policy. No full GC collections occurred during feeding, skipped exposures fell from nine to one, and all 5,622 confirmed tracks received two full stereo measurements. Overall readiness was 99.235%; see the linked report for the matched seven-minute comparison, per-minute variation and memory accounting.

## Evidence and reproduction

Evidence directory: `var/diagnostics/gc-retention-implementation-20261230/`.

- [Test and source-hash record](../../var/diagnostics/gc-retention-implementation-20261230/validation.json)
- [Reference comparison](../../var/diagnostics/gc-retention-implementation-20261230/comparison-reference.json)
- [White-bean comparison](../../var/diagnostics/gc-retention-implementation-20261230/comparison-white.json)
- [Installed live-source stress result](../../var/diagnostics/gc-retention-implementation-20261230/metadata-108000.json)
- [Service activation](../../var/diagnostics/gc-retention-implementation-20261230/activation.json)
- [Replay driver](../../var/diagnostics/gc-retention-implementation-20261230/replay_check.py), [canonical evidence extraction](../../var/diagnostics/gc-retention-implementation-20261230/replay_evidence.py), [comparison checker](../../var/diagnostics/gc-retention-implementation-20261230/compare_replay.py)

`before/src/beanoflight/` preserves the exact pre-change source, including pre-existing local edits. Each replay folder contains its request, result, durable SQLite journal, canonical evidence and retention report. Replay drivers refuse to overwrite existing result folders.

From `BeanoFlight`, repeat the installed allocation check with:

```sh
.venv/bin/python var/diagnostics/gc-retention-implementation-20261230/metadata_check.py --frames 108000 --output /tmp/beano-gc-installed.json
```

Targeted test command:

```sh
PYTHONPATH=src:beanosort/.venv/lib/python3.10/site-packages .venv/bin/python -m pytest -q tests/test_live_source.py tests/test_pipeline_measurements.py tests/test_raw_replay.py tests/test_machine_jobs.py tests/test_runtime_gc.py tests/test_runtime_timing.py tests/test_diagnostic_clips.py tests/test_roi_measurements.py
```
