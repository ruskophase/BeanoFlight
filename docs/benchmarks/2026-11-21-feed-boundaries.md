# Frame delivery during feed start, pause and resume

The camera reader skipped 36 exposures at three feed transitions during a standalone All Pass-through test. A separate process observed synchronized left and right publications for all 36 while the runner was waiting for controller acknowledgements. The camera producer continued at its normal cadence. [Measurements and timing records](2026-11-21-feed-boundary-results.json)

## Live test

On 21 November 2026 the Jetson ran job `a8913ac0-5f4b-5ffc-885a-7cd9e28e8377` using Candidate 3 at 59.5 Hz. It started directly, paused once, resumed after the pause drained, and fed for 24.006 active seconds. The job completed at 16:21:34 SAST. The independent observer read only the 64-byte publication headers into memory. It saw 1,796 consecutive sequences on each camera, including startup and shutdown. The machine reader processed 1,720 paired frames, had zero unmatched frames and counted 45 skipped sequence numbers per camera over its acquisition interval. The journal contains no valve plan. The controller ended idle and the test had no inventory posting or image recording.

| Transition | Request to acknowledgement | Skipped right exposures at transition | Both camera publications verified for skipped exposures |
|---|---:|---:|---:|
| Direct feed start | 279.0 ms | 17 | 17 |
| Operator pause | 144.8 ms | 8 | 8 |
| Resume | 200.1 ms | 11 | 11 |
| End-of-run feed stop | 148.1 ms | 0 | Reader processed 128 pairs through drain completion |

At start, the runner reserves frame zero, enables feed synchronously, and then reads that reserved frame. Its exposure was already 316.8 ms old when it became available to processing. Frames zero and one had right-camera sequences 30 and 48. At pause and resume, the intervals between finishing one frame and starting the next read were 144.9 and 200.3 ms respectively. At end of run the existing feed-stop worker waited for acknowledgement while the reader continued. All 71 confirmed tracks had timely L* and area and a fresh crossing forecast. Two additional tracks remained unconfirmed. There was no independent physical census.

## What the runner waits for

The controller client sends two HTTP requests in sequence, first for the conveyor and then for vibration. The HTTP handlers wait for the serial worker's reply. In 12 earlier completed jobs (three direct starts and nine initial resumes), the interval **between** the two successful HTTP response log entries ranged from 39.9 to 220.6 ms, with a median of 220.1 ms. This measures a lower bound on the caller's wait. The first request had already started by the time the first response was logged. [Runner](../../src/beanoflight/machine_jobs/runner.py) · [Controller client](../../src/beanoflight/machine_jobs/controller.py)

The ESP Web Controller's serial worker checks for queued commands and calls a serial line read when the queue is empty. That idle read has a 200 ms timeout. A command arriving during it can wait behind the read. I ran the same worker against a private pseudo-terminal with an immediately answering device emulator. Across six pairs of requests at different arrival times, the median combined duration was 314.0 ms. Median time from dispatch to the observed reply was 0.57 ms. Changing only the test port's read timeout to 10 ms brought the median combined duration to 19.2 ms. This isolates a software source of queue delay. The live trace does not partition serial queue time from USB and firmware time.

## The remaining nine exposures

- **Eight followed the first tentative track.** The runner spent 154.5 ms after tracking on frame 62, then jumped from right sequence 109 to 118. The ordinary tracker cancelled track 1 on that next frame. To check the cold-start hypothesis I replayed the same archived stereo bean in eight fresh Jetson processes, using the normal parallel two-view measurement path. In four cold processes the first feature pair took 152.75–152.93 ms. In four processes that first converted a small dummy BGR buffer to Lab, the feature pair took 3.35–3.52 ms. The archived lightness and area values matched exactly. The warm-up cost about 151–152 ms once before processing the bean. This reproduces the live stall's duration and identifies a likely cause. The live journal timed the overall frame stage, without individual OpenCV call timestamps.
- **One occurred inside the frame read.** Reader frames 1254 and 1255 spanned right sequence 1329. The preceding frame finished normally and the next read started 0.04 ms later. The read took 31.91 ms. The observer saw both cameras publish the missing exposure 12.63 ms after the read started, then the next exposure at about 29.33 ms. The status-write time on both frames was zero. These observations locate the delay inside the reader interval. Its precise scheduling or snapshot cause remains open.

The five mid-feed skips in the earlier 16:02 job predate these timing records. The new test establishes where its own skips occurred. [Earlier run analysis](2026-11-21-1602-all-pass-through.md)

## Implementation implications

1. Keep frame acquisition and measurement running through feed start, pause and resume. Serialize motor commands and retain request, acknowledgement, and failure as distinct events. Pause and emergency stop need immediate priority over a pending enable. Test cancellation between the conveyor and vibrator replies so a delayed enable cannot restart either motor. A camera backlog alone cannot restore a missed decision deadline.
2. Initialize the OpenCV BGR-to-Lab conversion before frame zero is reserved and before feed is enabled. Exercise the same data type and backend used for measurements. Test the first real bean after a service restart.
3. For remaining mid-feed gaps, retain sparse reader timing. Additional publication and snapshot timestamps would distinguish time waiting for a stable shared-memory frame from reader scheduling. The isolated serial timeout trial warrants separate evaluation of idle CPU usage, telemetry and stop latency before changing production serial behavior.

The idle Jetson machine-job service was restarted to enable timing evidence for its opt-in live numerical profiles. The runner records feed transitions, frame zero, and each right-camera sequence discontinuity, retaining only the previous frame's timing in memory. Feed commands, tracker thresholds and production serial settings were unchanged. All 110 relevant regression tests passed, including fake start/pause/resume timing and the asynchronous drain tests. [Sparse reader timing](../../src/beanoflight/machine_jobs/reader_timing.py)
