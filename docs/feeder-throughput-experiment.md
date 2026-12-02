# Tray throughput experiment on the Jetson

The primary result is the number of unique, confirmed forward CamL track crossings divided by actual observation time. The trial uses standalone catch material. It makes no stock postings or valve selections. BeanoSort can continue to serve inventory on the Pi. The experiment needs exclusive control of the Jetson station while running.

## Returning to the machine

1. Leave the conveyor, vibration H-bridge and lamp supplies off for the controller handover. Reconnect the S3 using the machine's usual safe USB power arrangement. With the drives isolated, secure the J9 sensor and wires, position the catch container, and set aside enough beans to reproduce the starting load for both directions. Keep the optical inspection region clear for background acquisition. Record the bean type, initial tray loading, upstream supply and representative descending floor angle.
2. The previous temporary sweep's host still awaits confirmation that both motor supplies are off. Finish that handover before connecting a second serial owner. The new image is an opt-in build of the normal controller, identified as `0.9.3-feeder1-s3`. Its FIFO code runs only on explicit measurement requests. The normal ESP Web Controller service owns USB and grants its usual lease. Commission the prepared build and probe endpoint together. First exercise J9 acquisition and motor-disabled STEP/EN readback under a lease.
3. Confirm actual shaft rotation from **behind the motor, looking along the shaft toward the eccentric**. With the conveyor and lamps disabled, use a brief supervised vibration jog in the existing S3 controls. Record which electrical command produces physical CW. Stop, de-energise and wait for complete coast-down before checking the opposite direction. IN4 PWM is the existing firmware's `clockwise` command and IN3 PWM is `anticlockwise`. The experiment translates those names through the verified physical mapping. Use a separate invocation for each physical direction.
4. Establish axes with the drive supplies off. A resting gravity vector alone cannot establish forward and out. Check a known rightward and a known outward motion or use the three-pose gravity check below on a safely movable fixture with the same mount geometry. Measure the floor tangent independently. If a mount or sign is unresolved, the pilot can still show sensor-frame RMS, and the direction comparison waits for verified axes.
5. With the camera/strobe supply restored and the operator present, perform the pilot with beans. Watch for starvation, accumulation, bouncing and changing bed depth. Its two repeated increases and decreases between 25% and 30% give a time trace against the measured crossings. Use longer holds if the response is slow. At each transition examine when the downstream rate changes and settles. Use a conservative upper settling time across repeatable transitions. If feed is too sparse or the transitions have no discernible effect, increase observation duration and repeat the pilot. A flat response cannot establish a transport delay or the tray's capacity.
6. Compare the short pilot image strips with the matching frame sequences in `camera.jsonl`. Count centres passing the line, including simultaneous beans. Inspect edge entries, touching beans and the busiest interval. Record the audit counts, conditions and disagreements. Only then mark camera counting validated and enter the observed delay bound in the calibration file. A mounting or optical change warrants a new calibration record.
7. Run CW, stop and de-energise, observe coast-down, restore comparable loading, then run CCW. Each leg pair has 41 settings, 20 → 40 → 20% at 1% increments. The two directions take **13 min 40 s** of nominal dwell combined, plus setup, operator pauses and any longer measured settling time. Keep the conveyor at **20 forward steps/s** and the PWM carrier at **2,000 Hz**. Start with 2 s settling and an 8 s observation. Each interval starts from the acknowledged change and uses at least the measured settling bound.
8. Review the two directions before approving one in the calibration copy. The fine sweep has 81 settings at 0.5% spacing. Recheck plausible settings in three seeded, interleaved blocks of 30–60 s per setting. A direction or PWM can remain undecided. Stable delivery at fixed conveyor speed can reflect the upstream supply ceiling.

## Commands

From the BeanoFlight repository on this Jetson, the installed system Python provides NumPy, SciPy, OpenCV, LZ4 and Matplotlib.

```bash
cd /home/doceave/Beano/BeanoFlight
export PYTHONNOUSERSITE=1
export PYTHONPATH="$PWD/src"
lab() { /usr/bin/python3 -m beanoflight.feeder_experiment "$@"; }

lab plan direction --direction CW
lab plan fine --direction CCW
```

Create a working calibration copy from `docs/feeder-calibration.example.json`. Leave unknown fields unset. Store the paths to pose records, direction observations and count audit in `evidence_notes`. If measuring known gravity poses, `pose` takes one six-axis window under the normal exclusive control lease, with outputs stopped. Make three separately named records. For the last two, tilt the sensor assembly so the machine-right or machine-out axis respectively gains a known positive elevation. Supply the measured angles in degrees. Return it to its original placement before collecting data. The fit rejects ambiguous signs or substantial departure from the side plane.

```bash
lab pose --station var/machine-jobs/config.json --output ../diagnostics/feeder-throughput/rest
lab fit-mount --rest rest/pose.json --right-up right-up/pose.json --out-up out-up/pose.json \
  --right-angle "$measured_right_tilt_deg" --out-angle "$measured_out_tilt_deg"
```

For a single-direction pilot where reversal is unresolved, keep `cw_from_behind_command` null. Record the directly observed electrical command and shaft direction in `pilot_direction_observation`, using the keys `electrical_command` and `physical_from_behind`. The pilot accepts that observed direction only. Comparative sweeps still require a verified two-direction mapping.

Use actual pose paths. A null `theta_deg` uses each run's measured stationary inclination once the axis signs are verified. An explicitly configured angle must agree with gravity. `floor_deg` is negative on a descending floor. Only use the following live commands during the attended experiment. `--loading` should consistently identify the comparable loading protocol, with individual departures recorded as notes.

```bash
common=(--station var/machine-jobs/config.json --calibration "$calibration_file" \
        --output ../diagnostics/feeder-throughput/runs --operator "$operator_name" --loading "$loading_protocol")
lab run pilot --direction CW --observe 15 "${common[@]}" --arm
lab run direction --direction CW "${common[@]}" --arm
lab run direction --direction CCW "${common[@]}" --arm
lab report "$cw_run_dir" "$ccw_run_dir" --output "$new_report_dir" --near 0.95
lab run fine --direction "$approved_direction" "${common[@]}" --arm
lab run repeat --direction "$approved_direction" --candidates "${candidate_duties[@]}" --seed 417 --observe 45 "${common[@]}" --arm
```

The terminal prints each requested and acknowledged PWM change, then live counts, beans/s and measured vibration. `hold` keeps the setting and extends observation until `resume`. `extend 10` adds ten seconds. `pause` stops both feeders. A pause followed by `resume` starts a fresh settling and measurement interval at that setting. `GOOD`, `EXCELLENT`, `POOR`, `EXCESSIVE`, `STARVED`, `ACCUMULATING`, `candidate` and `note TEXT` annotate the current attempt. `abort`, Ctrl-C, stale camera data, control errors and loss of the control lease end feeding. Use the machine's physical stop if required. The readback logs and controller watchdog are independent of the annotations.

## Evidence and interpretation

- **Optics.** FastCap supplies calibrated stereo pairs. BeanoFlight's existing detector and TrackManager operate on CamL. The counter accepts fresh centroids on consecutive exposures on opposite sides of the native-pixel line (default y = 544), with increasing camera y as forward. It interpolates the crossing time and permits one confirmed forward count per run/track. Reverse observations, repeated forward crossings, one-sided births, gaps and uncertain transitions are separate. The archive review below checks image geometry. Crowding can still merge beans or fragment IDs. Neither camera completeness nor physical identity is guaranteed. A frame heartbeat exists even when there are zero beans. The short pilot image strips are intended for visual validation. Normal sweeps store compact telemetry with no RAW image archive.
- **Clocks.** The S3 timestamps finite FIFO windows with its microsecond timer. The Jetson brackets controller-clock requests before each acquisition. The camera uses the existing Tegra-counter to monotonic clock model. Files retain both source times and clock evidence. A step uses a half-open Jetson monotonic observation interval fully inside one acknowledged setting. An ambiguous window or missing camera boundary stays flagged. The pilot includes settling-period camera events for testing alternative alignments.
- **IMU.** J9 uses SDA GPIO11 and SCL GPIO10, 400 kHz, WHO_AM_I 0x69 at 0x6b. The experiment selects a common **1.66 kHz** gyro and accelerometer FIFO rate, ±2000°/s and ±16 g, with 400 Hz accelerometer anti-alias bandwidth. The gyro's maximum ODR on this part is 1.66 kHz. Earlier 3.33 kHz accelerometer-only captures support an independent comparison. The low-priority task checks FIFO pattern and overflow, retains 1,536 six-axis records per window, and restores and reads back sensor registers. Raw files are little-endian signed int16 in gyro XYZ, accel XYZ order. Scale factors are 0.070 °/s and 0.000488 g per count. The camera measures throughout. J9 takes repeated roughly 0.93 s windows as time permits, with gaps during retrieval. Each window records actual duration, clock bracket, FIFO high-water, sampled STEP rising edges, maximum pad sampling gap and EN state. The controller reports direction, commanded/current speed and driver enable. The board has no shaft encoder or upstream mass-flow meter. [ST LSM6DS3 datasheet, register and bandwidth tables](https://community.st.com/ysqtg83639/attachments/ysqtg83639/stm32-mcu-products-forum/89677/2/%5BATT%5D11987.pdf)
- **Mechanics.** Subtract the window mean on each axis, rotate the axes to machine right/up/out, then to floor-forward/normal. RMS is the square root of the mean square of the dynamic component. Spectra report observed peaks, relative power, harmonics and half-window stability. Both axes are fitted to the same candidate frequency. Phase is normal minus forward. Positive loop rotation is CCW in the forward/normal plane. Displacement is the sinusoidal peak displacement in µm. Gamma uses the largest negative normal dynamic acceleration relative to gravity normal to the floor. Wall-mounted gyro RMS by axis and out-of-plane acceleration help reveal rocking. Wall motion may differ from floor motion. The representative interval signature is the measured window at median vector RMS; raw windows, maximum Gamma and normal displacement are retained.
- **Comparisons.** Each interval includes actual count and duration, approximately one-second bins, rate variability, Fano factor and a Poisson interval. The tentative ranking considers independent-pass variation and overdispersion. Consecutive legs can share loading drift. One good step does not establish significance. Flagged settings remain visible and cannot win. Reports identify tentative maximum credible rate, a low-Gamma point near the maximum and a stable high-rate point. They include a throughput/Gamma Pareto plot, trajectories, and individual mechanical plots. Gamma is one inspectable severity measure. The operator reviews the raw diagnostics, positive observations and videos before accepting a setting. The comparison report leaves feedback disabled. The separate attended RMS pilot below uses an operator-selected target.

## Reproduction and preparation evidence

Each run has a UUID, a manifest with source and calibration hashes and effective settings, a timestamped operation log, every camera frame and crossing, raw FIFO windows, CSV intervals and plots. Use a new output directory for each comparison. The acquisition/analysis lives in `src/beanoflight/feeder_experiment`, the probe endpoint in `ESP_Web_controller/app`, and the optional firmware in `beano_esp/s3_controller/main/feeder_imu.c`. The machine-job runner and production imaging pipeline remain separate from this standalone program.

The firmware was compiled on the Jetson without flashing. To reproduce the build from the Beano workspace root in a fresh build directory:

```bash
source .tools/esp-idf-v6.0.2/export.sh
idf.py -C beano_esp/s3_controller -B /tmp/beano-feeder-lab-build \
  -DBEANO_FEEDER_LAB=ON -DSDKCONFIG=/tmp/beano-feeder-lab-sdkconfig build
```

In the 26 October archived RAW data, manual inspection of CamL frames 500–531 found eight forward crossings. Frames 3136–3167, chosen for higher activity, contained sixteen. The counter matched both clips, including three beans crossing during one frame interval. All 81 accelerometer windows from the earlier loaded test at 50 steps/s reproduced the archived vector RMS to rounding. At 30% PWM the upward pass measured 3.154 g and the downward pass 1.719 g RMS; this motivates repeating directions and loading conditions. That run did not record concurrent throughput or gyro data. The evidence sheets and numeric replay are in `diagnostics/feeder-throughput/preparation` under the workspace root.

Once longer comparisons reproduce a useful point, save the operator-approved exact signature and loading. The next control experiment compares fixed PWM with bounded vibration feedback at several loads on a locally monotonic part of the measured map. A slower throughput controller and production WebGUI integration depend on that comparison.

### Attended RMS trial

The default is 30 seconds at 2.8 g. Add `--duration 120 --target-g 2.6` for a two-minute run at 2.6 g. The deadband is ±0.05 g around the requested target. The camera covers the full requested duration. Compare time to the first in-band observation, subsequent sampled RMS and PWM, conveyor changes, and camera crossings. Gaps between accelerometer windows have unknown vibration.

From BeanoFlight on the Jetson, with the loaded feeder, running supplies and catch container ready:

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONNOUSERSITE=1 PYTHONPATH=src /usr/bin/python3 -m beanoflight.feeder_experiment rms-trial --station var/machine-jobs/config.json --calibration ../diagnostics/feeder-throughput/commissioning-20261127/direction-verified-calibration.json --output ../diagnostics/feeder-throughput/runs --arm
```

The standalone pilot uses the observed CCW mapping. The default carrier is 2 kHz with a 30% starting duty and a 27–35% duty range. For the four-minute 4 kHz trial, add `--duration 240 --target-g 2.6 --carrier-hz 4000 --pwm-range 35 45`. By default the starting duty is 30% clamped to the requested range, so this trial starts at 35%. For a repeat, add `--initial-pwm 40.6 --conveyor-sps 16` to start from those last running setpoints. The original PWM limits continue to apply throughout feedback. Each J9 window measures the magnitude of three-axis dynamic acceleration with the per-axis mean removed. Outside the requested target’s ±0.05 g control band, the host adjusts the duty by at most 0.4 percentage points per window within the selected limits. A new window after each adjustment allows time for the tray to respond. Missing, stale or clipped readings stop the trial. The camera records forward crossings independently. At the console use `abort` to stop early. The operation journal records RMS, changes to PWM, knob movements and stop acknowledgement.

For RMS feedback, a switch between dominant peaks can be resolved as a fundamental and its second harmonic when both half-windows independently show the same 1:2 pair. Each peak must supply at least 20% of passband power, their combined share must reach 85% in each half, and the base estimates must agree within 1.5 half-window FFT bins. The raw spectra, ambiguity flags and separate base estimate are retained. An unresolved window holds duty; three in succession stop the drive.

The conveyor starts forward at 20 steps/s by default. With S3 build `0.9.3-feeder3-s3`, each physical clockwise knob click adds one step/s and each anticlockwise click subtracts one while the conveyor is enabled. The existing conveyor speed bounds and acceleration ramp apply. Record changes in feed speed when comparing throughput against a fixed-speed test.
