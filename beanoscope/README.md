# BeanoScope

BeanoScope is a local browser instrument for the two camera fields on the bean sorter. Open **Live Illumination**, capture a reference, move a simulated bank using **Positioning controls**, then select **Reference difference**. Both heatmaps initially use the same locked DN scale. **Experiment History** also opens saved spatial maps from real FastCap recordings.

## Start on this machine

```sh
cd /home/doceave/Beano/BeanoFlight/beanoscope
./run.sh examples
./run.sh
```

Open [the local instrument](http://127.0.0.1:8094). These commands run the simulator and generate two reproducible example datasets with different modelled capacitor configurations. To serve a trusted LAN, bind its specific interface with `./run.sh --bind 10.203.77.198` and open [the Jetson instrument](http://10.203.77.198:8094). Use a different `--port` if an instance already listens there. Ctrl+C ends a foreground instance. The installed Jetson WebGUI is managed with `systemctl --user start beanoscope.service` and `systemctl --user stop beanoscope.service`. There is no automatic restart into a hardware mode.

The launcher uses the existing BeanoFlight Python environment, NumPy, and the adjacent BeanoFastCap sources. The web server and SQLite store use the Python standard library. The browser needs JavaScript and no external assets or cloud connection. On a second Linux checkout, keep BeanoFlight and BeanoFastCap as siblings. With Python 3.10 or later:

```sh
python3 -m venv .venv
.venv/bin/pip install numpy lz4
export BEANOSCOPE_PYTHON="$PWD/.venv/bin/python"
./run.sh examples
./run.sh test
./run.sh
```

Use the provisioned Jetson BeanoFlight environment for diagnostic acquisition, including its OpenCV/BeanoFlight dependencies, V4L2 tools, native FastCap binary and camera calibration pack. Build the existing capture binary with `make -C ../../BeanoFastCap native` if required. The shared-memory integration test also uses the BeanoFlight runtime. On a simulation-only installation, the other tests can run without it. This is a single-bench application: connected tabs share acquisition settings. Use loopback or a trusted LAN/VPN. For private remote use, forward the loopback port over SSH. On a host launched with `--web-cameras`, the shared mode selector can reserve the real cameras. A normal simulator, archive viewer or dedicated console capture keeps its original source.

## Start a live session in the WebGUI

Open [Live Illumination on the Jetson](http://10.203.77.198:8094/#live). Select **Live** in the header. With the feeder and valves isolated, use **Start triggers** in the linked Waveform Controller. Choose the camera duration (60 seconds by default), confirm isolation and press **Start live cameras**. BeanoScope opens the two IMX296 cameras and displays their RAW brightness heatmaps. Use **Start illumination** and **Stop illumination** in the Waveform Controller while camera triggers continue. Record the external timing settings when saving a reference.

Select **Simulation** to release the cameras early. Expiry or a camera fault releases the reservation without waiting for a browser. All tabs return to a labelled simulator, which retains its settings. Stop external illumination and triggers in the Waveform Controller when finished. The camera timer controls acquisition only. A sort already in progress blocks Live. During Live, new sorting jobs are refused and the machine job service stays online.

For this interface use `./run.sh --web-cameras --bind 10.203.77.198 --port 8094` or install the user unit `deploy/jetson/beanoscope.service`. It starts in Simulation on each launch. The camera pack and controller URL come from the machine job configuration. Use a specific trusted LAN address for `BEANOSCOPE_BIND` on another host. The job service must include the camera admission interlock for simultaneous service availability. Older services holding the exclusive station lock cause Live to refuse entry.

## Operating the S3 from Optical Oscilloscope

Open **Optical Oscilloscope** and select **Live** in the header. On a commissioned lamp station, **S3 optical acquisition** opens with **Illuminated grey target** selected. Set the timing, select **Prepare S3 sweep**, review the physical setup and select **Arm and run**. The switch preserves your timing entries. The S3 generates pulses only after arming. Selecting **Simulation** during your sweep requests a stop. The simulator supports 500 fps. Live shows the limits of the commissioned camera pair, controller and lamp, and saves measured in-burst camera rates. Live Illumination has its own camera-preview workflow. [S3 commissioning and operator guide](S3-SWEEPS.md)

## Real RAW without a machine run

```sh
bundle=../../20261031T142353.136137Z-white-beans-5min-50sps-reverse-vib28-fps59p5-valves-off
./run.sh examples --archive "$bundle"
./run.sh --archive "$bundle" --port 8095
```

Open [the archive viewer](http://127.0.0.1:8095). It reads lossless LZ4 blocks by recorded byte offset and pairs the two original monotonic timestamps using the recording's matching tolerance. The source badge identifies replay. The first command also makes a compact four-pair example available in the main instrument's history. Its scene contains sorting material rather than a calibration target. Archive replay never acquires the camera devices. To inspect hardware presence separately, run `./run.sh status`.

## Dedicated console camera session (optional)

The external-source Live mode opens the two **cameras** for a bounded fixed-setting session. The operator supplies a separately controlled, approved optical timing source. In this viewing mode the external source owns lamp and camera timing. Closing a browser cannot stop an independently operated lamp supply. Use the source's own stop and physical isolation. The Optical Oscilloscope panel has a separate finite-burst acquisition path.

1. Arrange an idle maintenance window. Check for active jobs at the station. Shut down the idle machine job service using the normal operator procedure and close other camera clients. Isolate the valves and feeder physically. BeanoScope takes the same existing `service.lock` as the job manager for the entire diagnostic session and refuses an occupied lock. It never takes over an active sort.
2. Position a matte neutral target in the bean plane, visible from both sides. Shield the high-power emitters from direct view. Record the target, lens/aperture, approved pulse configuration and thermal state. Before changing LED wiring or capacitors, isolate the supply and verify that stored charge has discharged.
3. Run the following on the Jetson **only after those conditions are met**. Substitute the actual confirmed setup for the note. This acquires by stable camera identity, applies the pack's fixed camera overrides, checks the gain and exposure register readbacks, and opens a no-store FastCap producer. The raw driver exposure register and the estimated externally triggered integration duration are distinct quantities.

```sh
pack=../../Camera_Tuner/beano-deed5ac0914f/final-product-2026-10-18_12-41-56-r4
./run.sh --cameras --pack "$pack" --duration 300 --valves-and-feed-isolated \
  --acquisition-note "Record the actual fixed source timing, target and aperture here" --port 8095
```

4. Use the approved external source to deliver triggers within the native capture startup timeout. Inspect both frame sequences and saturation. In **Calibration**, choose ROI and grid, capture a covered-lens dark and then an uncovered lamps-off ambient baseline at the same exposure/gain. Restore the approved illumination. Use **Capture Reference** with both camera windows fresh. Choose the locked positioning scale, adjust one bank, and check changes in the darkest cells, saturation and uniformity.
5. End external illumination at its own control. Exit the diagnostic server to release the camera controls and machine lock, remove the target, and return the sorter to its normal state using its normal startup checks. A producer timeout, disconnection or stale frame requires operator attention. Relaunch explicitly after a producer restart. An application stop never authorizes restarting the sorter.

An already configured dedicated producer can be attached using `--live LEFT_SHM RIGHT_SHM` with the same pack, isolation flag, note and machine lock. That adapter observes the producer's frames; fixed controls and physical exposure must be established at the producer. Latest-frame transport is intentionally sampled at display rate. Skipped source sequences include preview decimation and are **not** a camera-loss estimate. No reconstruction of physical pulse shape uses this transport.

For a camera-only check, leave illumination off and use the capture profile's frame rate and trigger width. The native producer prints its ready, progress and completion events to the diagnostic console. The Jetson can idle at 2,912 bytes per row. BeanoScope applies the capture profile's 2,944-byte stride, verifies the negotiated layout, and restores the previous controls and format when the session closes. Save a spatial reference for this check. A dark calibration also requires covered lenses.

## Measurements and units

- Live heatmaps use native Bayer planes with the pack's storage shift, stride, CFA and decoded white level. Green averages the two green sites. Neutral brightness is the Bayer site average. ROI edges align to complete Bayer quads. Field uniformity is P05/P95 across cell means; spatial summaries weight each useful cell equally. The grey preview is separately downsampled to 8-bit PNG. All quantitative arrays retain native-unit precision.
- Hover gives cell mean, pixel P05/median/P95, spatial SD and frame sequence. Temporal SD measures variation of region means across sampled frames. Green SNR divides matched-baseline-corrected green response by its temporal SD. Clipped regions are marked; they are excluded from quantitative differences and waveform recovery. Captures store frame IDs/timestamps, averaged RGB, saturation, temporal SD when available, preview and latest-frame spatial statistics. An ambient reference includes the dark offset. Select either baseline for subtraction. Existing illumination-derived flat-fields are deliberately bypassed.
- **Optical Oscilloscope** integrates the simulated optical signal for each frame. The two banks have distinct spatial patterns and native RGB response, exponential edges, selectable linear/exponential droop and an optional transient. Capacitance controls an illustrative optical model. Live simulation synthesizes Bayer mosaics. Sweep simulation integrates each cell/channel directly and includes quantisation, clipping, read noise, common-frame jitter, clocked event IDs, missing frames and thermal drift. Changing the seed changes a run reproducibly.
- Direct mode plots integrated brightness in DN. In end-edge cumulative mode, differentiate the baseline-corrected integrals against actual scheduled times to obtain relative intensity in DN/µs. In the complementary start-edge mode the derivative changes sign. Window validation checks the opposite edge and adjacent pulses, with an explicit eight-time-constant synthetic tail margin. The method follows the exposure-overlap analysis in [Neri, Ciarpi & Neri, section 3.3](https://www.mdpi.com/1424-8220/24/13/4103).
- Zero time is electrical lamp activation. The electrical schedule has integer microsecond ticks. Requested and quantised offsets are saved separately. The configurable shutter model uses the externally triggered camera's documented LOW duration plus 14.26 µs. The optical start delay is an assumption until independently measured. The electrical tick and slider increment do not establish effective optical resolution. [Raspberry Pi Global Shutter Camera documentation](https://www.raspberrypi.com/documentation/accessories/global-shutter-camera.html)
- Inspect central differences and local linear-fit slopes, raw integrals, native channels, cells and both cameras. The ±1 standard-error bands estimate repeat scatter and derivative noise under independent-error assumptions. Correlated drift, timing bias, calibration uncertainty and common illumination changes can dominate. The whole-field band uses a conservative spatial SE bound. Missing or saturated contributing regions make that field estimate unavailable. Smoothing can broaden edges. Edge crossings are interpolated; the early plateau uses 25–40% of driver-on time and the late plateau uses 70–85%. Exported stability duration uses a ±5% early-plateau band. Effective optical resolution remains unknown until measured on the installed cameras.
- In History, **Reprocess readings** fits a new slope window to the saved samples and creates a new linked experiment. The time slider and play control show both spatial fields across the sweep. A small local two-column scope CSV (`time_us,photodiode_V`, for example) can be overlaid with separate peak normalisation for visual timing comparison. Align zero independently.
- **Capacitor Bank Tuning** records setup metadata, computes ideal capacitance and compares optical metrics from simulated sweeps. The calculator assumes the capacitor supplies the full pulse current. For 20 A, 200 µs and 0.15 V allowed droop it gives about 26,667 µF. Optical and electrical droop describe different measurements. **LED Bank Analyser** compares the simultaneous reference to two separately recorded banks, subtracting their common ambient. **Exposure Optimiser** integrates a chosen reconstructed waveform over proposed windows, plots predicted energy and reports optional velocity-based blur bounds. These tools do not certify a capacitor size or apply settings to the machine.
- The configurable 0–100 score displays its components. The score and threshold preset is browser-local. Inspect individual criteria, camera response comparability, numerical values and clipping before choosing a position. Native RGB ratios provide relative camera response only.

## Storage, export and recovery

`data/experiments.sqlite3` indexes individual compressed numeric NPZ files using immutable acquisition IDs. Dates are UTC with local display in history. Names/notes are editable. Numerical reprocessing creates a new ID. Metadata retains software identity, capture configuration, evidence source, settings and conditions. In sweeps, `raw` axes are offset × repeat/frame × camera × row × column × RGB. `event_ids` identifies a frame within a sweep and camera; zero means missing, and missing brightness is NaN. `jitter_truth_us` exists only in simulations. `time` contains scheduled optical edge coordinates in µs. Scope exports include original measurements, unsmoothed and fitted slopes, sample counts and uncertainties. Use `numpy.load(path, allow_pickle=False)`.

History offers JSON metadata, NPZ, green full-field CSV, printing and graph PNG. The curve API accepts `cam=0|1`, `channel=0|1|2`, and zero-based `row`/`col` (both −1 for the whole field) on `/api/csv?id=...`. Normal use writes compact summaries. Keep the original FastCap bundle separately when full RAW retention is needed. Back up the entire data directory with the server stopped; restore into an empty directory and pass it with `--data`. Avoid copying a live SQLite index independently of its numerical files.

## Troubleshooting and validation

- **No maps** — check the source badge, frame age and sequence. For hardware, inspect both camera identities and S3 connectivity with `./run.sh status`. If the timing source has stopped, a detected video node still cannot provide new exposures.
- **Diagnostic lock busy** — the machine job service owns the machine. Verify idle status and arrange maintenance; never delete the lock file. For experiments during production use the simulator on another host or replay an archive.
- **Reference unavailable** — match camera source, profile, ROI, averaging and fixed acquisition settings. Wait for full fresh averaging windows. Use a fresh exposure-matched baseline after a setting change.
- **Grey waveform points** — inspect clipping, missing observations and acquisition coverage. Use a lower gain or shorter suitable exposure in a separate experiment. Keep cumulative windows long enough to isolate a single moving edge.
- **External triggers without reliable frames** — verify actual received frame counts, camera dividers, approved external timing and target placement. Current frame timestamps do not measure electrical-to-optical delay. Physical waveform acquisition remains a commissioning milestone.
- Run `./run.sh test` using the provisioned environment. Tests exercise Bayer decoding, ROI, saturation, frame association, sorter exclusion, simulated recovery, missing/jittered frames, complementary sweeps, uncertainty and persistence. See [the integration map and phase gates](PLAN.md) for commissioning status.

For optional browser regression testing, use a Python environment with Playwright and Chromium available and run `python tests/browser_smoke.py`. To use an existing Chromium executable, set `SCOPE_BROWSER_BIN` to its absolute path. Run `tests/browser_camera_mode.py` with the same BeanoScope import paths and browser runtime to test two tabs switching modes, ending a session and automatic expiry with fake cameras. The general browser test starts its own loopback simulator in a temporary data directory. It exercises the desktop/tablet layout, spatial references, baselines, bank comparisons, waveform reconstruction/reprocessing and history.
