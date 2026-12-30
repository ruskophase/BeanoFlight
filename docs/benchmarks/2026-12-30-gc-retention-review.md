# Garbage-collection pause investigation — 30 December 2026

There is a concrete lifetime-management improvement to make before changing the collector policy: **retire live stereo-pair metadata when its frame has been released**. An isolated prototype substantially reduced the number of objects available for GC scanning. This investigation did not change application source, restart services or operate hardware.

Follow-up: recommendations 1 and 2 are now implemented. See the [cleanup implementation and validation](2026-12-30-gc-retention-cleanup.md). The original-lifetime results below were captured before that source change.

## What the live run established

The seven-minute 6% run recorded generation-two collections of 44.85 ms and 104.42 ms during feeding. Both reported zero objects reclaimed. They overlapped camera-processing calls of 52.02 ms and 110.64 ms; the following reader events skipped two and six exposures respectively. The collections therefore spent time examining referenced objects without recovering cyclic garbage in those events. Zero objects reclaimed is not proof that the application can never create cycles.

The startup freeze remains useful, but objects allocated later still enter normal GC generations. Python's collector supplements reference counting; it also supports generation-specific collection and frequency settings. [Python 3.10 GC documentation](https://docs.python.org/3.10/library/gc.html)

## Retention found in the source

`SharedMemoryRawStereoSource.frame()` adds a `_RawStereoPair` to `_stereo_pairs` for every delivered frame. Its inherited `release_frame()` closes the frame and removes it from `_active`, but leaves that pair entry behind. The live source therefore retains one pair and two `Path` objects, plus their associated containers, for every frame until the source is discarded. There were 25,353 delivered pairs in the seven-minute run.

The numerical pipeline copies the needed pair into each `FrameInput` before releasing the reader's frame. `PairWorker` then installs that pair in its own private source lookup. This permits the reader's old entry to be retired without changing the worker snapshot. Legacy asynchronous measurements hold their source frame until completion; the ROI monitor prepares its detached regions before releasing it. These ownership boundaries should be covered by integration tests before deploying a source-lifetime change.

There are also per-bean dictionaries/sets in `PipelineMonitor` (`frames`, `observed`, `third_ready`, `deadlines`, `confirmed`, `ready_reported`) that survive after finalization. Retiring these after outstanding work completes is a second candidate. It needs more careful lifecycle handling: `confirmed.update(beans)` currently reintroduces historical beans, and cancelled tentative tracks also require cleanup. Historical evidence should remain in the journal; only no-longer-needed working state should be retired.

## Isolated prototype results

The probe used the real live-source frame and release methods with tiny synthetic immutable Bayer payloads. The prototype additionally removed released pair entries. It kept detached frames and their pair metadata alive across subsequent releases, verified their contents, checked timestamp/skew/sequence invariants, and compared matching checksums. No live camera or numerical/inference worker was used.

| Workload | Implementation | Pair entries retained at end | Non-frozen GC-tracked objects | RSS growth | Explicit full scan at end |
| --- | --- | ---: | ---: | ---: | ---: |
| 25,353 frames | Current lifetime | 25,353 | 126,780 | 21.5 MiB | 19.18 ms |
| 25,353 frames | Retire released pairs | 0 | 50 | 3.3 MiB | 0.029 ms |
| 108,000 frames | Current lifetime | 108,000 | 540,014 | 88.5 MiB | 86.44 ms |
| 108,000 frames | Retire released pairs | 0 | 50 | 12.6 MiB | 0.031 ms |

The bounded version's lookup peaked at one entry in this sequential source probe. It triggered no automatic collections during either frame loop, while the current version triggered full collections. Frame counts correspond to about seven and thirty minutes at 60 Hz; these were accelerated allocation/lifetime tests, **not runs lasting those durations**. The production pipeline can have multiple frames in flight.

These numbers isolate one source of heap growth. They do not predict that the live 104 ms pause will become 0.03 ms: the full application has additional live objects, threads and allocations. The probe's remaining RSS growth includes retained scalar timestamps and statistics. This is not a complete constant-memory implementation.

An additional probe deferred automatic generation-two collection while retaining normal younger-generation thresholds. After pair retirement it showed no further useful improvement in this small workload. That is insufficient evidence to change the live GC policy. Every subprocess restored its original thresholds, enabled state and frozen-heap ownership.

## Recommended order

1. Add ownership-aware pair retirement specifically to the live source, and clear its pair lookup on close. Keep the immutable index used by archived RAW replay intact. Test multiple held frames, out-of-order release, detached worker snapshots, repeat release, source statistics and exception cleanup.
2. Add explicit retirement of completed per-bean pipeline bookkeeping once pending work has drained. Check identical measurements/readiness events on archived data, including late completions and cancelled tentative tracks.
3. Measure heap growth and full-collection pauses again with the real pipeline. If full scans remain disruptive, evaluate deferring **old-generation** collection during active feeding while leaving younger collections and reference counting in place. Perform full collection before feeding and after stopped-feed drain, or at a genuinely drained pause. Preserve/restore policy on every exit and impose memory-growth limits; simply moving a full scan to an arbitrary inter-frame gap is unsuitable when gaps are only about 16.7 ms. The controls used would be the documented generation thresholds and collection functions. [Python GC controls](https://docs.python.org/3.10/library/gc.html#gc.set_threshold)
4. Repeat a continuous live run of at least seven minutes with RSS, GC duration, skipped exposures and readiness by minute recorded. The current 99.16% result is the comparison baseline, not a predicted result after the change.

A background thread in the same CPython interpreter is not effective isolation for Python-heap collection: those threads share the global interpreter lock when operating on Python objects. A separate process can isolate its own heap, but cannot collect another process's heap; moving the camera pipeline into a process would be a larger architectural change. [Python thread/GIL documentation](https://docs.python.org/3.10/c-api/init.html#thread-state-and-the-global-interpreter-lock)

## Evidence

- [Seven-minute live result](2026-12-30-six-percent-seven-minute-validation.md)
- [Metadata probe source](../../var/diagnostics/gc-investigation-20261230/metadata_probe.py)
- [Current lifetime, 25,353 frames](../../var/diagnostics/gc-investigation-20261230/original.json)
- [Retired pairs, 25,353 frames](../../var/diagnostics/gc-investigation-20261230/release_pairs.json)
- [Retired pairs plus deferred full GC](../../var/diagnostics/gc-investigation-20261230/release_pairs_defer_full.json)
- [Current lifetime, 108,000 frames](../../var/diagnostics/gc-investigation-20261230/original-30min-equivalent.json)
- [Retired pairs, 108,000 frames](../../var/diagnostics/gc-investigation-20261230/release_pairs-30min-equivalent.json)

The historical probe imports installed application code, so rerunning its `original` variant after the cleanup no longer reproduces the old lifetime. Those historical results and the pre-change source snapshot are retained. To check the installed implementation, use `.venv/bin/python var/diagnostics/gc-retention-implementation-20261230/metadata_check.py --frames 108000 --output /tmp/beano-gc-installed.json` from `BeanoFlight`. This script never accesses physical devices; the follow-up report describes separate archived-recording checks and service activation.
