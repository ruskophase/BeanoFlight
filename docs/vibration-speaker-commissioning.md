# Vibration speaker commissioning plan

## Current peak RMS controller · Candidate 10

The operator sets starting frequency (37.0 Hz), fixed drive (8%) and update interval (5 s) in Waveform Controller or BeanoSort Sorter Controls. Both use the same station defaults. The S3 compares fresh three-axis AC RMS measurements, steps by 0.1 Hz and reverses when RMS falls. Equal readings continue in the same direction. The search turns inward at 30 and 50 Hz. This tracks a local vibration peak as the tray load changes. The separate early sensor check, over-range stop, sensor fault stop and lease watchdog remain active. Drive percentage specifies pulse duty. Electrical power is unmeasured.

Live jobs snapshot the applied profile when prepared. Click **Apply settings** during a run to start searching at the entered frequency and drive with the new interval. The original stop deadline stays in effect. Each controller-reported change is recorded in trial history. The job’s Feed motor settings page applies job-local changes and each resume starts from the most recently acknowledged settings. Trial history pairs the greatest measured RMS with the frequency at which that sample was acquired. Candidate 8 trials retain their target-band summaries. Previously prepared Candidate 8 jobs require re-preparation for the new controller. The commissioning record below describes earlier versions.


The first milestone is an operator-run feeder trial from either the Jetson WebGUI or BeanoSort on the Pi, with the cameras unplugged and illumination powered off. Use the existing S3, H-bridge, tray-mounted puck and J9 accelerometer. A standalone test batch and catch container are sufficient. Full sorting and optical timing validation belong to a later milestone.

## 1. Define the speaker settings

Add a versioned speaker configuration and an explicit controller capability. Start at 37.0 Hz and 5.0% drive duty. Default the permitted duty band to 4–10%, the target to 1.80 g three-axis AC RMS at the tray sensor, and the feedback interval to 2.0 seconds. Start commissioning in manual mode. Allow the operator to enable targeting. Begin with a 30–50 Hz tuning range and frequency steps of 0.10 Hz.

Duty means the fraction of each half-cycle during which its polarity is driven. Validate the starting duty against the configured band. Preserve old motor records under their original schema. Require an explicit speaker profile before a saved motor preset or a previously prepared motor job can drive the new actuator.

## 2. Implement the S3 drive and feedback

Drive CH3 and CH4 with equal, alternating pulses, both inputs low between pulses and at stop. Use hardware-timed outputs, with frequency and duty changes applied together at a full-cycle boundary. Start each run from its saved settings. Compute gravity-removed vector RMS on the S3 and report a timestamped summary. Verify that the continuous production measurement agrees with the bench calculation using archived XYZ recordings.

In manual mode, hold the applied frequency and duty. In targeting mode, use a fresh measurement from the current setting every update interval. Make bounded duty corrections first. When the response drifts or more duty is needed, compare nearby frequencies at fixed duty, then measure the chosen setting again. Hold the setting while the response is stable. Record settling time, time within the target band and time spent at a limit. A stale or invalid measurement inhibits increases. Persistent sensor failure in targeting mode stops the feeder and reports the reason. Test stop, disconnect, lease expiry and restart from idle.

## 3. Expose one feeder control path in both WebGUIs

Extend the station controller and BeanoSort Sorter Controls with the same speaker settings, explicit Apply, Start and Stop, and an optional timed feeder trial. Both interfaces use the existing control lease. Display saved starting values separately from measured RMS, applied frequency, applied duty and last sample time. Record the requested settings, applied values, timestamps, stop reason and operator observations for each trial.

The existing machine-job controller configures and enables triggers and strobe, then verifies both. Extract reusable feeder configuration and verification. The feeder trial calls only the feeder path and can complete with no imaging service, valve controller or optical hardware. Keep this trial outside inventory posting and classification. The shared feeder configuration can later be pinned into sorting jobs.

## 4. Verify and commission

1. Replay recorded accelerometer data and test with fake station adapters. Cover bounds, adjustment direction, measurement freshness, lease contention, cancellation, legacy settings, and preservation of operator defaults. Verify that the feeder trial issues zero camera, strobe, FastCam or valve requests.
2. With motor power isolated, check alternating polarity, pulse symmetry, update boundaries and idle levels at CH3 and CH4. Once verified, use the established bench setup of 6.0 V and a 0.15 A supply limit for an attended manual trial.
3. Run the same 90-second, 1.80 g trial from BeanoSort. Compare its measured response and duty with the flat-face bench run. Check stop and restart from both interfaces. Use a timed catch and scale if comparing material flow in grams per second.
4. Exercise the shared feeder alongside the conveyor and LiDAR in a separate attended test. Include a conveyor stop commanded by the LiDAR loop and verify the intended feeder behavior with the belt stationary.

Release the feeder milestone on the strength of these tests. Once illumination and cameras return, integrate the shared speaker control into full job startup, pause and resume, and validate optical timing and tracking under load.

## Implemented commissioning workflow

The candidate spans three sibling repositories. In `beano_esp`, the opt-in S3 build advertises `ACTUATOR=speaker-v1`. In `ESP_Web_controller`, the Jetson serves the speaker page at `/speaker`. In `BeanoFlight`, BeanoSort proxies that same workflow at `/sorter-controls/speaker` using its configured machine address, logged-in operator, CSRF protection and pinned connection. Both pages share one exclusive lease and one set of station defaults. General machine jobs receive a commissioning-mode error at lease acquisition. Existing inventory and motor recipe records retain their original meaning.

1. Open **Speaker feeder**. Take feeder control, enter the starting settings and click **Apply starting settings**. Targeting defaults to off.
2. Enter the duration (90 seconds by default) and click **Start trial**. A duration of zero runs until Stop, release, watchdog or a fault. The timed stop runs on the S3. Keep the page open for the heartbeat.
3. The station reports the commanded frequency and duty separately from the settings used for the last accelerometer window. Feedback only changes the running trial. A subsequent start takes the applied starting values.
4. Choose a trial in **Trial history** to inspect its settings and observations or record an operator note. A missing start acknowledgement leaves the request on file for inspection. Stop explicitly before issuing a fresh attempt. Repeating a request with its original identifier never starts another run.

The firmware uses hardware-timed alternating pulses on CH3/GPIO36 and CH4/GPIO38. A fresh valid XYZ window comprises 1,536 samples. The regulator subtracts each axis mean, then computes vector RMS. Outside a ±0.035 g band it can move duty by at most 0.35 percentage points per update. Persistent error prompts a 0.10 Hz probe at fixed duty. With headroom it favours the stronger measured response and at minimum duty it favours closeness to target. It holds the setting inside the band. This is a local search. Duty is a drive command and electrical power remains unmeasured.

Invalid windows inhibit increases. Two consecutive unusable windows stop a targeted run. Clipping or a valid window of at least 4 g stops either mode. Failure to restore the accelerometer configuration latches a fault until controller restart. Operator stop interrupts the drive independently of a measurement in progress. Lease expiry and the S3 watchdog are separate stop paths.

The Jetson trial journal uses SQLite at `~/.config/beano-waveform/speaker-trials.sqlite3`, configurable with `BEANO_SPEAKER_TRIALS_FILE`. Use SQLite's backup API or stop the station before copying the database. Events carry device uptime, server receipt time and run sequence. The history reports missing sequence numbers, invalid windows, first entry into the target band, first three consecutive in-band windows, elapsed time bracketed by consecutive in-band samples and time commanded at a drive limit. Unobserved intervals are excluded. If the last report is still active after a disconnect, the eventual stop time and cause remain unknown until evidence arrives.

## Reproducing the software checks

Use three sibling checkouts with the station and BeanoSort development dependencies installed. From `ESP_Web_controller`, the following command starts an isolated preview with its own temporary journal. The preview compiles the production C regulator for the host, supplies a synthetic tray response and accepts requests through the real speaker API. All demo records expire when the preview process exits.

```sh
python tools/preview_speaker.py --host 127.0.0.1 --port 8096
```

From `beano_esp/s3_controller`, with the ESP-IDF environment active, build the candidate and run the host checks below. Use the two recording directories containing `feedback-windows.csv` and `feedback.i16le` as replay inputs.

```sh
idf.py -B /tmp/beano-speaker-build -D SDKCONFIG=/tmp/beano-speaker-build/sdkconfig -D BEANO_SPEAKER_FEEDER=ON build
cc -std=c11 -Wall -Wextra -Werror tests/speaker_control_test.c main/speaker_control.c -lm -o /tmp/speaker-control-test
/tmp/speaker-control-test
cc -std=c11 -D_POSIX_C_SOURCE=200809L -Wall -Wextra -Wno-unused-parameter -Werror -Itests/mock_idf tests/speaker_lifecycle_test.c main/speaker_control.c -lm -o /tmp/speaker-lifecycle-test
/tmp/speaker-lifecycle-test
python3 tests/replay_speaker.py /path/to/first-recording /path/to/second-recording
```

Run `python -m pytest -q tests` in the station checkout. In BeanoFlight, run `python -m pytest -q beanosort/tests/test_sorter_controls.py beanosort/tests/test_speaker_commissioning.py` with BeanoSort test dependencies and `python -m pytest -q tests/test_machine_jobs.py` with the image-processing dependencies. The cross-repository test connects both real HTTP route sets to the virtual station and verifies a timed run, notes, defaults and an empty stock ledger.

The offline comparison used the 90 windows in each of `20261215T153351Z-1p8g-fine-10pct` and `20261215T154459Z-1p8g-flat-face`. The largest absolute deviation from the archived RMS was 0.000493 g. This verifies the estimator on recorded samples. Signal timing at the H-bridge, live FIFO behaviour and physical response of the remounted tray still require commissioning. The first physical milestone is an unloaded CH3/CH4 scope check followed by an attended feeder-only trial. Conveyor interaction and optical sorting follow separately.

## Integrated sorting upgrade, 16 December 2026

Candidate 8 snapshots the physical speaker dashboard at 37 Hz and 8% starting drive, with targeting enabled at 1.8 g RMS, a 4–10% drive band and a two-second interval. It inherits Candidate 7 conveyor, LiDAR and optical settings. The station uses the same defaults for a fresh speaker journal and preserves previously applied settings. Applying a dashboard edit affects standalone trials. Each prepared sorting job retains its exact bundle.

Build the integrated S3 image with `-D BEANO_SPEAKER_SORTER=ON`. It reports both `ACTUATOR=speaker-v1` and `SORTER=speaker-v1`. The commissioning image remains available for standalone tests. Install the matching waveform service and machine-job service and list `candidate-settings-s3-speaker-v8.json` first in the machine-job catalog. Historical motor bundles retain their identities. A live speaker job requires the integrated capability and an acknowledged machine lease with its speaker profile.

Feeding starts after the normal camera readiness checks. Each start or resume opens a separately identifiable speaker segment at the job's starting settings. Pause and drain stop the speaker and conveyor. The station journal retains the segment readings. A device-reported feeder fault interrupts the job. The live motor panel can adjust conveyor speed while feedback regulates the tray. Release standalone speaker control before starting a job. Optical and material-flow performance require an attended sort after cameras and illumination are restored.
