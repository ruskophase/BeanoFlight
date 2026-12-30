# All Pass-through run ending at 16:02 SAST on 21 November 2026

The Jetson measured L* and projected area by the nominal decision deadline for **258 of 258 confirmed tracks**. A fresh confirmed crossing forecast was also available in time for **257 of 258 (99.6%)**. One additional track had provisional stereo evidence. Its physical identity remains unverified.

The machine journal identifies the completed live run as `f56e3ad2-41fc-5ba1-8ae7-08bd165d3303`. Active feed lasted 60.012 seconds. The machine used Candidate 3 at 59.5 Hz with the OpenCV lookup and the numeric All Pass-through profile. All 258 confirmed records have one measured stereo pair and a Pass-through decision. No valve command was issued. RAW, crops and FastCam recording were off. The capture producer reported its existing test override because the bound witness did not pass. [BeanoSort job](http://10.203.77.197:8090/jobs/op-d4080362-2238-4ad9-a3b8-ba6bf2804483)

| Metric | Current run | Previous loaded run |
|---|---:|---:|
| Stereo frame pairs processed | 3,684 | 3,701 |
| Confirmed tracks with timely L* and area | 258/258 | 223/224 |
| Confirmed tracks with both features and a fresh forecast in time | 257/258 | 220/224 |
| Median camera timestamp to frame ready | 21.94 ms | 21.97 ms |
| 99th percentile camera timestamp to frame ready | 22.80 ms | 22.62 ms |
| Skipped sequence numbers per camera over the acquisition | 23 | 12 |
| Skipped right-camera exposures during drain | 0 | 0 |

The runs had the same settings digest, calibration ID and measurement profile. The batches differed. Both camera readers reported zero unmatched frames this run, and maximum delivered pair skew was 1 µs. The 30 ms freshness check applies to the observation used for the forecast. The deadline is computed from a predicted nozzle crossing and the configured lead and notice times. [Previous loaded validation](2026-11-21-implemented-profile.md)

## The two track exceptions

- **Track 78, confirmed.** Frame 1540 supplied both features 34.99 ms before the nominal deadline. The next reader frame, 1541, came 33.612 ms later in camera time. One intervening exposure was skipped. The tracker confirmed the bean on that second observation. The result was available 37.94 ms after its exposure and 6.93 ms past the nominal deadline. The journal establishes both the gap and the late result. It does not isolate how much of the delay came from camera delivery, reader scheduling or computation on the confirmation frame.
- **Track 123, provisional.** Frame 1960 supplied the stereo features. In frame 1961 the provisional method found a second position and produced a forecast with 10.94 ms of nominal margin. The ordinary tracker subsequently closed the track without another accepted observation. Its two area measurements were 13.97 and 5.73 mm². The provisional record is outside the 258 confirmed tracks and the stock count. There are no saved images for visual adjudication.

Among confirmed tracks the ordinary tracker accepted at least three observations for 251 and two for seven. The profile deliberately retains the first usable stereo feature pair per track. Median computation time for a confirmed pair was 3.74 ms. Median time from exposure to both features was 30.03 ms. The first confirmed forecast and features together had a median 20.86 ms of margin.

## Frame delivery

Eighteen of the 23 skipped right-camera sequence numbers occurred before the first measured track at reader frame 54. The other five occurred during feeding. The camera timestamps and right-camera sequence numbers independently identify the following intervals. A wide interval in the table brackets a single skip between journaled observations, during which the runner processed intervening frames.

| Reader frames bracketing a skip | Skipped exposures | Evidence |
|---|---:|---|
| 1341–1366 | 1 | Between observations of tracks 67 and 68 |
| 1386–1443 | 1 | Between observations of tracks 69 and 70 |
| 1540–1541 | 1 | Between first and second observations of track 78 |
| 1938–1960 | 1 | Before track 123 first appeared |
| 2112–2141 | 1 | Between observations of tracks 136 and 137 |

This job started paused. On resume the camera thread still waits for both feed-enable HTTP replies. The controller logged the conveyor reply at 16:01:21.903 and the vibration reply at 16:01:22.124 SAST. This is a plausible contributor to the early skips and the 335.25 ms maximum frame age. The journal has no per-frame timing trace before the first track, so attribution of each startup skip remains open.

At feed stop, acknowledgement took 268.04 ms. The camera reader advanced 16 frames by the time it observed the reply and processed 135 pairs through drain completion. Right-camera sequence numbers were continuous throughout drain. To isolate the remaining losses, time feed-enable request and acknowledgement and record compact timing entries only on a reader sequence gap. Include exposure, frame-ready, tracking-complete, and the preceding frame's processing times. These measurements need no image writes.

## Population and material

Across the 258 measured tracks, median L* was 19.17 and the 5th–95th percentile interval was 14.37–27.44. L* is the mean of the two camera values per track. Median projected area was 31.58 mm², with a 5th–95th percentile interval of 17.83–49.26 mm². Area is the geometric mean of the two calibrated projections. These are count-weighted properties of observed tracks. No independent count of physical throughput or chute arrivals was recorded.

The Pi recorded the physical camera run in the simulation inventory environment. In that ledger, source **AmmoCrate---0010** went from 840 to 830 g net and Pass-through **AmmoCrate---0015** went from 220 to 230 g net. The job was reconciled and released with a 10 g transfer, zero recorded loss and zero discrepancy. The gross entries carry simulation provenance. They cannot independently validate the camera count or establish actual bean mass.
