# Feed transitions and first-bean lightness

The Jetson machine-job runner now continues acquiring and analysing stereo frames while the conveyor and vibrator acknowledge start, pause, resume and final drain. This applies to both live All Pass-through and live cutoff jobs. The motivating run lost 17, 8 and 11 exposures at start, pause and resume respectively. [Baseline timing and independent camera observations](2026-11-21-feed-boundaries.md)

## Controller and journal

One worker serializes the existing motor requests. A pause immediately inhibits new valve plans and invalidates outstanding enables. Each enable checks the current intent before contacting each motor. A rapid pause followed by resume still sends both OFF requests before enabling either motor again. The job enters running and starts the scheduled camera clock only after both enable acknowledgements for a current request. The pause-clearance and final drain timers start at their respective OFF acknowledgements. Active time excludes pending starts, pauses and resumes.

Emergency stop remains available while a motor request is outstanding. Failure closes admission to further enables. Cleanup joins the feed worker and reasserts stop after an error before releasing control, covering the case where a previously sent enable finishes after the first stop.

Each live transition journals its request time, the acknowledgement times available for each controller endpoint, and the outcome. The opt-in numerical profile uses the existing `feed_timing` event for start, pause and resume. Other replies use `feed_result`. The reader indices at request and at reply collection bracket the work on the reader thread. The latter can follow the worker acknowledgement by part of a frame. Controller acknowledgements describe reported commands. Physical motor and bean movement require separate evidence. [Feed worker](../../src/beanoflight/machine_jobs/feed.py) · [Runner](../../src/beanoflight/machine_jobs/runner.py)

## First measurement

Before acquiring the controller or opening either camera, each live job exercises the same CPU uint8 OpenCV BGR-to-Lab conversion used by both measurement paths. It journals the elapsed time once as `measurement_warmup`. OpenCV incurs its lookup-table initialization cost on first use in the process.

I replayed the same archived stereo frame in eight fresh Jetson processes, with four paired cold and warm trials in randomized order. The test invoked the production warm-up function. Both cameras' L* and projected areas matched exactly in every trial.

| First stereo pair | Times in ms |
|---|---|
| Cold | 152.91, 153.07, 152.99, 152.85 |
| After warm-up | 3.77, 3.49, 3.35, 3.42 |

The first live measurement can still be affected by scene complexity, competing work and camera delivery. The archived timings describe one bean. [Shared feature code](../../src/beanoflight/statistics_features.py) · [Archived source windows](2026-11-21-follow-up-evidence.md)

## Regression coverage

Tests hold individual motor replies open while counting advancing stereo frames. They inject pause, end, emergency stop and a failed enable between the two motor requests. They also exercise stop during the second enable, commands received before startup, queued pause/resume ordering, scheduled camera start, selective valve admission and the two-second post-acknowledgement drain. [Machine job tests](../../tests/test_machine_jobs.py)

The combined Jetson regression suite passed all 150 tests. The machine-job service restarted at 17:14 SAST with the job journal idle, no controller lease and all reported outputs off. The authenticated catalog responded after restart. The before/after measurement above is archived RAW replay; live camera sequence losses after deployment still require a new run.
