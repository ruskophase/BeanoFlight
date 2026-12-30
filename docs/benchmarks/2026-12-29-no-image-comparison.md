# No-image comparison — 29 December 2026

Baseline job: `eb05005b-6c2a-4a97-aa4a-cad0952a78f5`. Comparison job: `ca9a3f7d-4dc9-4a0f-9fed-259cc4462501`.

Both runs used Candidate 11, 60 seconds, 60 Hz stereo acquisition, the same calibration/nozzle map and full colour/volume measurement kernel. Candidate 11 used the speaker at 8% drive starting at 37 Hz, with LiDAR conveyor feedback. All Pass-through sent no valve plans and ran no ResNet18 classification.

The comparison disabled image saving and put all artifacts on internal NVMe. The external SSD block counter recorded **zero sectors written** during the run. Original external-SSD routing was restored afterwards.

| Metric | SSD stereo crops | No image saves |
| --- | ---: | ---: |
| Confirmed tracks | 928 | 849 |
| Measured stereo pairs | 533 | 517 |
| Tracks with colour and volume (%) | 57.44 | 60.9 |
| Tracks with two measured pairs | 0 | 0 |
| Tracks with at least three trajectory observations (%) | 99.14 | 99.65 |
| Pairs meeting the nominal deadline | 3 | 0 |
| Saved image pairs | 533 | 0 |
| Mean measurement time (ms) | 52.033 | 52.855 |
| Median measurement time (ms) | 50.926 | 52.327 |
| 95th percentile measurement time (ms) | 65.065 | 65.242 |

No latency improvement was observed. Bean populations and flow differed, so these two live trials are not a controlled replay or a statistical equivalence test. They give no evidence that crop recording caused the roughly 53 ms per-pair measurement bottleneck. Coverage percentages use confirmed tracks, not an independent count of physical beans.

Both tests ran with the desktop services active and dynamic clocks in MAXN_SUPER. **Only after the comparison** were the desktop and browser commissioning desktop stopped and clocks locked: CPU 1.728 GHz, GPU 1.020 GHz, EMC 3.199 GHz. This performance setting has not yet been measured in a bean-flow trial.

Boot configuration now defaults to `BEANO_HEADLESS_PERFORMANCE` after 10 seconds. All existing boot entries and camera paths were preserved and validated. The clock service is enabled; user lingering was enabled so existing enabled user services can start without an interactive login. No reboot was performed.

The run completed normally; conveyor, speaker, illumination, triggers and valves were off, and control was released.
