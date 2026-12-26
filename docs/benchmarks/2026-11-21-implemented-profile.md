# Loaded All Pass-through validation, 21 November 2026

The updated Jetson completed standalone job `b4cc380d-e1cf-59a9-9c8e-def48e50df6a` at 15:54 SAST. Candidate 3 fed material for 60.009 seconds at 59.5 Hz. The job saved numerical evidence with the `stereo_provisional_v2` profile. It issued zero selection or valve commands and made no inventory posting. The controller returned to idle. [Results from the job journal and the archived stereo replay](2026-11-21-implemented-profile-results.json)

| Loaded validation | Result |
|---|---:|
| Feed-stop request to controller acknowledgement | 288.6 ms |
| Stereo frame pairs read from the stop request through drain completion | 137 |
| Missing right-camera exposures in that interval | 0 |
| Full run, processed stereo pairs | 3,701 |
| Full acquisition, skipped sequence numbers on each camera | 12 |
| Confirmed tracks | 224 |
| Confirmed tracks with timely L* and area | 223 |
| Both features and confirmed forecast ready by nominal deadline | 221 |
| Also met the 30 ms position freshness requirement | 220 |
| Provisional second positions / subsequently observed by ordinary tracker | 4 / 3 |

The reader advanced 18 frames between the request and its first poll that saw the acknowledgement. It continued through the two-second drain interval. The previous loaded run skipped 16 exposures at feed stop. This time right-camera sequence numbers advanced continuously from the first measured frame (reader index 102) through the final frame. The full-acquisition counters include startup and the interval before that first measurement. [Prior drain investigation](2026-11-21-follow-up-evidence.md)

The journal confirmed the OpenCV left-camera lookup. Median frame availability was 21.97 ms, compared with 23.59 ms in the preceding loaded run. The calibrated lookup is checked against all 65,536 input codes on startup and falls back to NumPy if they differ or OpenCV lacks support. The right-camera silhouette threshold is unchanged.

The provisional method found four isolated candidate positions in five searches. Three had a later ordinary observation with a motion residual of 0.09–0.86 mm. One, track 82, ended with provisional evidence only. The provisional records include the original per-view lightness and area, their area ratio, second-position timestamp, and forecast timing. A separate read-only preview of the existing tracker supplies the forecast. The ordinary tracker alone establishes the inventory's observed population count. One confirmed track (162) lacked a right match. Physical coverage of the entire batch remains unknown.

The saved 120-pair exception archive reproduced all four previously identified recoveries, including track 104 with its four original feature values. The live run saved no bean images. A Chromium test on disposable inventory exercised job preparation, start, pause, resume, finish, and transition to weighing. Separate controller-fake tests covered delayed acknowledgement, failed acknowledgement, and emergency stop during drain. A physical selective sort and a physical emergency stop were outside this validation.
