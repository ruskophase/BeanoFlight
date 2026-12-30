# Headless performance comparison — 29 December 2026

The operator restored motor and lamp power and authorized this 60-second repeat. The run used Candidate 11 unchanged: stereo cameras at 60 Hz, 50 µs trigger LOW, illumination lead 20 µs / lag 16 µs; speaker starting at 37 Hz and 8% drive with five-second feedback; LiDAR conveyor control with base 60 steps/s, forward. All Pass-through kept the valves disabled.

All image saves were disabled; numerical measurements and audit artifacts stayed on internal NVMe. This uses the same full colour/volume measurement kernel as the preceding runs, not a reduced measurement profile. ResNet18 classification was not run.

| Metric | SSD crops, dynamic clocks | No images, dynamic clocks | No images, headless locked clocks |
| --- | ---: | ---: | ---: |
| Confirmed bean tracks | 928 | 849 | 917 |
| Measured stereo pairs | 533 | 517 | 679 |
| Tracks with colour and volume (%) | 57.44 | 60.9 | 73.94 |
| Tracks with two measured stereo pairs | 0 | 0 | 1 |
| At least three trajectory observations (%) | 99.14 | 99.65 | 99.35 |
| Pairs meeting nominal decision deadline | 3 | 0 | 387 |
| Pairs meeting nominal decision deadline (%) | 0.56 | 0.0 | 57.0 |
| Mean measurement time (ms) | 52.033 | 52.855 | 31.371 |
| Median measurement time (ms) | 50.926 | 52.327 | 30.965 |
| 95th percentile measurement time (ms) | 65.065 | 65.242 | 36.322 |

The mean per-pair measurement duration changed by 40.65% lower relative to the previous no-image run. External SSD sectors written during this run: **0**. Saved image pairs: **0**.

Run status: **completed**, active duration **60.003 seconds**. Stop reason: `None`. The observed camera cadence was 59.984 Hz; maximum stereo timestamp skew was 1 µs.

The CPU cores were locked at 1.728 GHz, GPU at 1.020 GHz, and EMC at 3.199 GHz, in MAXN_SUPER. The physical and browser commissioning desktops were stopped. FDC-free S3 firmware 0.12.6 was also installed between the dynamic-clock comparison and this run. These are combined changes; this trial does not isolate each one. Bean flow and population also differ between live runs. Coverage uses confirmed tracks, not an independently counted physical bean population.

The nominal deadline includes the configured 4 ms valve lead and 4 ms actuator-notice allowance. Meeting that deadline here means the numerical measurement was ready in time; it is not a validation of classification, actual valve commands, or physical deflection.

All outputs stopped, control was released, and external-SSD routing was restored for future recording jobs. No camera or feed defaults were changed.

Current job: `83a83855-ed5a-40fd-a949-e78d834180be`.
No-image dynamic-clock baseline: `ca9a3f7d-4dc9-4a0f-9fed-259cc4462501`.
Stereo-recording baseline: `eb05005b-6c2a-4a97-aa4a-cad0952a78f5`.

Local evidence: `/home/doceave/Beano/BeanoFlight/var/diagnostics/performance-validation-20261229T143940Z`.
Internal job artifacts: `/home/doceave/Beano/BeanoFlight/var/machine-jobs/runs/83a83855-ed5a-40fd-a949-e78d834180be`.

## Remaining measurement gap

Colour and volume were obtained for 678 of 917 confirmed tracks (73.94%). Only
one track received two fully measured stereo pairs, while 911 tracks (99.35%)
had at least three trajectory observations. There is therefore adequate tracking
history for most confirmed beans, but full stereo measurement coverage remains
short of the two-pairs-per-bean target.

There were 36 unsuccessful measurement attempts: 28 unavailable stereo crops,
7 invalid or clipped silhouettes and 1 unavailable component mask. These are
additional to opportunities that were not scheduled. The next profiling work
should distinguish time spent preparing/processing a pair from opportunities
lost while the single measurement worker is busy; it should also inspect these
crop/silhouette failures. This trial does not yet establish the specific fix.

Speaker RMS measurements ranged from 2.617 to 3.160 g, with no speaker-fault
event. The CPU temperature was 51.187 °C before and 52.656 °C after the run;
these are endpoint readings, not a continuous temperature record. CPU/GPU/EMC
clock-lock settings were present in both endpoint snapshots.
