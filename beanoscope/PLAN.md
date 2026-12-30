# BeanoScope development record

1. A separate Jetson application, with no imports into the controller or sorter. Build a dual-camera RAW grid, simulator, reference measurements, capture history and a local-only diagnostic entry point. Verify on a real archived FastCap recording first.
2. Validate direct and cumulative optical sweeps on integrated synthetic measurements. Retain original readings, association, uncertainty and timing metadata. Compare against an independent instrument before enabling real sweeps.
3. Compare labelled LED/capacitor configurations and the native colour response. Validate simultaneous illumination and thermal repeatability before drawing hardware conclusions.
4. Use validated waveforms to predict candidate exposure windows. Commission measured profiles and repeatable health checks only after a physical calibration.

## Integration map

- BeanoFastCap/native/fastcap_capture.cpp publishes lossless LE16 Bayer frames to seqlocked latest-frame regions. BeanoFlight/src/beanoflight/live_source.py provides SharedRawRegion. Use it read-only for fixed-setting diagnostics. Latest-frame transport can skip frames and has no timing-point ID. Never use it to reconstruct a physical sweep.
- BeanoFastCap/src/beanofastcap/{calibration,cameras,pairing,postprocess}.py provide native decoding, stable sensor identities, paired timestamps and independent LZ4 payloads. The October capture profiles describe a four-bit storage shift, decoded white level 4095 and RGGB, even though the nominal driver format is RG10. Use the per-camera profile. Do not apply production tone curves, white balance or illumination flat-fields.
- beano_esp/s3_controller/README.md and src/{timing.c,timing.h,main.c} describe synchronized 1 MHz RMT timing, CH1 shared lamps, divided J3-2/J3-3 active-low IMX296 triggers and the separate CH8 FastCam. Independent software selection of the wired banks is unavailable. TRIG PULSE sets the camera loop count; it does not set the lamp loop count. Never treat it as a bounded optical experiment.
- ESP_Web_controller/app/{main,safety,serial_manager}.py own the USB protocol and control leases. The independent valve controller and the sorter are separate processes. The machine job server owns data_root/service.lock (BeanoFlight/src/beanoflight/machine_jobs/server.py). A diagnostic live reader must acquire that same lock after an idle shutdown and require physical valve isolation. The local controller adapter accepts only scoped optical commands from the instrument.
- Status at discovery: V4L2 camera devices present. The controller API reported its S3 disconnected on this inspection. Device presence does not establish frame delivery. The installed system has no verified trigger-to-frame event ledger, measured shutter-edge delay/jitter or validated diagnostic electrical limits. These are commissioning work.

## Milestone acceptance

Live: valid Bayer measurements and saturation on both cameras, references compatible in format/settings/ROI, stale or missing data visible; verified on real archive and an isolated producer before supervised illumination. Oscilloscope: demonstrate recovery from integrals, exclusion at invalid points, distinguish increment from resolution. Hardware sweep gate: authoritative trigger IDs or validated bounded captures per point, finite lamp AND camera sequences on common clock, firmware limits and independent fault-off tests, physical target in place and operator approval. Advanced optimisers remain predictions until independently validated.

## Implemented and verified

- Phase 1 includes the simulator, archive reader, isolated native/SHM adapters, fixed-setting checks, dual RAW previews and grids, calibration captures, reference differences, history and exports. A paired October recording exercised the real decoder and storage path. Sources share measurement code; the fixed-setting Live viewer uses an external timing source.
- Phase 2 simulation includes direct, end-edge and complementary start-edge experiments, retained sample/trigger identities, noisy or saturated data, quantised time, independent reprocessing, uncertainty, temporal maps, CSV comparison and region-specific waveforms. Hardware sweep acquisition is gated.
- The first Phase 3/4 tools include capacitor setup and optical comparisons, three-reference bank additivity with ambient correction, native colour ratios, configurable scoring, and an integrated-brightness exposure window predictor. Operator-chosen optical limits, a commissioned physical pulse scheduler, reference-independent flat fields, automated linearity/health certification, and multi-objective exposure validation remain future work.
- The 18 December 2026 camera-only checkout used the real S3 and native producer at 45 Hz, with 50 µs XTR LOW and lamps off. Each camera delivered 2,701 frames in the 60-second acquisition with zero sequence drops. A four-pair 16 × 12 RAW reference was saved and read back through Experiment History. The previous camera formats, controls and trigger settings were restored. The Jetson report is at `imgcap/captures/stereo-pulse-check/20261218T115001.971829Z-native-scope/result.json` under the Beano workspace.
- The first physical comparison used a covered-lens dark, a lamps-off ambient map and an illuminated map of the same matte grey target. The operator confirmed the installed bank could run at 200 µs and 45 Hz. The external Waveform Controller gated the fixed CH1 train for this session. Each map averaged four timestamp-matched stereo pairs. All 192 cells in each camera were free of saturation. The common-scale maps, per-cell differences, acquisition settings and shutdown evidence are in `imgcap/captures/stereo-pulse-check/20261218T124712.136097Z-grey-target-lit/`. This verifies one fixed operating point.
- The next positioning test after this checkout was to repeat the matched camera/target setup after a single bank adjustment and compare the darkest useful cells. That fixed-setting checkout used the firmware already installed.

The Jetson GUI supports Simulation and timed live camera sessions on port 8094. Camera reservation happens at job admission and never runs per particle. The Waveform Controller owns USB.

The dedicated physical sweep path now spans the S3 RMT burst scheduler, the Waveform Controller optical lease and BeanoScope’s paired RAW capture. It is tested with stand-ins, including dropped frames, bounded output, competing ownership and operator disconnect. Electrical checkout, end-to-end optical validation and an independent shutter timing measurement remain commissioning steps. See the [S3 operational guide](S3-SWEEPS.md).

On 19 December 2026 the production S3 received firmware `0.12.3-peak-sorter-s3`. During the first camera-only burst both cameras returned three frames, but the Jetson took longer to close the streams than the acquisition deadline. BeanoScope now times frame delivery and driver shutdown separately. A repeat through the WebGUI completed all 20 bursts at nominal 45 Hz. Both IMX296s delivered 60 valid RAW frames, with at most 1 µs between corresponding driver timestamps. CH1 and CH8 registered zero edges, the previous camera settings were restored and both reservations were released. The saved experiment is `75b386903dcf49dcbcf0e9269cbe9272`. CH1 timing with lamp power isolated and measurements with powered illumination are the next commissioning steps.

The subsequent isolated electrical sweep, `1cb26e3292234c46b8d1f57d61a065f6`, used one nine-trigger baseline and nineteen nine-trigger timing points. The shared CH1 pad counted 171 rising edges. Both cameras delivered all 180 RAW frames at 22,222–22,223 µs intervals within bursts, with at most 1 µs between paired timestamps. Sorter admission was blocked during acquisition and available after release. The programmed widths were 200 µs CH1 HIGH and 486 µs XTR LOW, with XTR falling 540 through 180 µs before CH1. Independent scope readings of widths and offsets, fault-off testing on the new scheduler, and powered optical validation remain outstanding.

On 19 December the isolated stop checkout interrupted an active 20 Hz, 16-pulse CH1 burst after five pulses. Closing the operator browser ended the sweep after its attendance timeout and restored both cameras. Withholding the station client's heartbeat allowed one finite train of 16 pulses; the lease expired, rejected renewal by the stale client and the pad counters remained unchanged for another 5.70 seconds. The S3 reported FAILSAFE. These tests exercised the deployed software with USB connected and lamp power isolated. Header voltages, optical intensity and shutter timing require independent measurements. The checkout report is `imgcap/captures/stereo-pulse-check/20261219T105543Z-s3-scope-stop-check/result.json`.

The first powered grey-target sweep (19 December, experiment `4d14ccb9bdf34224b9535d3d62ae5a8b`) acquired 19 cumulative exposure offsets, at 20 µs increments, and one matched lamp-off baseline. Each camera delivered 180 RAW frames. All 192 grid cells per camera remained unclipped. The field-averaged native green response increased steadily during the programmed 200 µs pulse and reached a plateau afterward, with mid-pulse slopes of 6.45 DN/µs (CamL) and 6.18 DN/µs (CamR). Optical edges need finer timing and independent shutter calibration. The graph and report are in `imgcap/captures/stereo-pulse-check/20261219T105923Z-s3-scope-illuminated/`.

## Persistent camera benchmark, 19 December 2026

Both IMX296 cameras were triggered at 45 Hz with lamp and motor supplies isolated. Each sweep covered −40 to +320 µs, with one baseline, eight usable pairs per offset and one discarded settling pair per burst. Wall time includes camera setup, readout, reduction, restoration and saving.

| Acquisition | Increment (µs) | Offsets | Stereo pairs | Elapsed (s) | Experiment |
|---|---:|---:|---:|---:|---|
| isolated | 20 | 19 | 180 | 93.01 | `734ab97e85234f41a0900047b19bb2f8` |
| persistent | 20 | 19 | 180 | 19.26 | `8e7b86f8bb0945f3a11160e9fdcfe17a` |
| persistent | 5 | 73 | 666 | 80.36 | `849bfba8bade4f5aa21903f3d9cf171e` |

All expected frames arrived. The persistent streams retained continuous driver sequences across offsets. The largest difference between paired timestamps was 1 µs. CH1 and CH8 registered zero pulses, both camera configurations were restored and the controller lease was released after every acquisition. A powered fine sweep and independent optical timing calibration remain outstanding.

### 60 Hz commissioning, 19 December 2026

The operator approved the installed bank for 200 µs at 60 Hz. The previous application was backed up before installing station firmware `0.12.4-peak-sorter-s3`. Flash readback matched the new application byte for byte. The installed build advertises 60 Hz on CH1 and 12 parts per thousand maximum duty. The generic firmware build retains its earlier limits.

With the lamp supply off, the real camera sweep `9cdef8927b32405c9d5f3aa3e5d2bbfd` acquired 20 bursts of nine pairs at a programmed period of 16,667 µs. Both IMX296 streams measured 59.9988 fps within bursts. All 180 pairs had consecutive driver sequence numbers, with a maximum 1 µs between corresponding timestamps. The controller counted zero LED edges. Camera controls were restored and the lease released. This checkout validates camera timing. A powered optical sweep is a separate experiment.

### 180 Hz CH1 electrical checkout, 19 December 2026

With the motor and lamp supplies isolated, the sorter S3 received `0.12.5-peak-sorter-s3` and flash readback matched the staged image byte for byte. BeanoScope recorded experiment `a964bdd6b30c4ed19b3eb3c674d17588` with 200 µs CH1 pulses scheduled every 5,556 µs and one stereo trigger every 16,668 µs. The baseline produced five stereo pairs and zero lamp edges. Each of 19 subsequent bursts produced five pairs and 15 CH1 edges, giving 100 stereo pairs and 285 CH1 pulses in total. Both cameras measured 59.995 fps within bursts with consecutive sequences and at most 1 µs timestamp separation. Camera settings were restored, the lease was released, and the edge counters remained stationary afterward. The pad counters verify electrical pulse counts. Pulse width at the terminal and optical response under load were not independently measured in this checkout.

### 240 and 360 Hz CH1 electrical checkout, 19 December 2026

The operator approved up to 360 Hz at 200 µs. The installed station image advertises 360 Hz and 72 parts per thousand duty. Flash readback matched the archived build in `diagnostics/beanoscope/s3-optics-0.12.5-360hz/`. Both electrical sweeps used a programmed 200 µs CH1 pulse, 500 µs camera exposure, −40 to +320 µs offsets at 20 µs increments, and ambient baselines with CH1 off. Lamp and motor supplies remained off.

| Nominal CH1 rate | Scheduled spacing | Analysed frames per point × repeats | Camera pairs including settling and ambient | CH1 pulses counted | Experiment ID |
|---|---|---|---|---|---|
| 240 Hz | 4,167 µs | 3 × 1 | 80 | 304 | `8e22d7dc4e7342a5b977390fa09fcb4e` |
| 360 Hz | 2,778 µs | 1 × 2 | 80 | 456 | `6411dabdb49049feb1926b19eac24ded` |

Both cameras measured 59.995 fps within bursts. Their frame sequences were continuous and their paired timestamps agreed within 1 µs. Both jobs restored camera controls and released the S3. The counters remained stationary after completion. The deployed Live page enabled **Prepare S3 sweep** for both settings. Measuring optical performance at these rates requires a powered illuminated sweep.

### Illuminated sweeps from 45 to 360 Hz

Six grey-target sweeps used 200 µs lamp commands, approximately 500 µs exposures and 5 µs timing increments. Relative to 60 Hz, full-pulse green response fell by 1.37% on CamL and 1.44% on CamR at 240 Hz, and by 2.14% and 2.21% at 360 Hz. The reconstructed pulse width at half maximum stayed near 200 µs. These data describe finite bursts with gaps between offsets. Each value in the summary averages the useful field and subtracts the pre-pulse reading from the post-pulse reading. Each waveform contains the ambient-corrected cumulative signal and its five-point fitted derivative at the saved exposure-end times. [Comparison plot](../docs/benchmarks/2026-12-19-beanoscope/six-rate-optical-comparison.png) · [Measurements and run IDs](../docs/benchmarks/2026-12-19-beanoscope/six-rate-measurements.csv) · [Green waveforms](../docs/benchmarks/2026-12-19-beanoscope/green-waveforms.csv)
