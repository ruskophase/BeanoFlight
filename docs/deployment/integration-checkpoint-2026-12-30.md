# Validated stereo-pipeline checkpoint — 30 December 2026

This checkpoint preserves the optical/calibration work, native capture timing, controller changes and the stereo pipeline tested in the eight-minute 6% trial. The trial achieved 99.235% on-time readiness across 5,622 confirmed tracks, with two complete stereo measurements for every track and no full GC collections during feeding. Classification used timing-only mock ResNet18 and all beans passed through; physical sorting performance is the next validation stage.

## Source revisions

| Project | Branch | Commit |
| --- | --- | --- |
| BeanoFastCap | `agent/restore-60fps-and-harden-startup` | [d6acadc](https://github.com/ruskophase/BeanoFastCap/commit/d6acadc225bd3e3342156118fc682826eb5ae469) |
| Camera_Tuner | `agent/configurable-60fps-calibration` | [1ab8572](https://github.com/ruskophase/Camera_Tuner/commit/1ab85721cd9c0b79b08f7f06cba4ef39b44e2097) |
| ESP_Web_controller | `agent/add-vibration-and-conveyor-controls` | [df3e365](https://github.com/ruskophase/ESP_Web_controller/commit/df3e365b270156a90489db28a1c93762fcf87121) |
| beano_dataset_tools | `agent/temp-90-flat-roi` | [c04b2be](https://github.com/ruskophase/beano_dataset_tools/commit/c04b2be7ee380d6b36b8cd3c0ae5950e65e1589c) |
| beano_esp | `agent/s2-mini-dual-timing` | [e5b479c](https://github.com/ruskophase/beano_esp/commit/e5b479c9ed4abe8109b0a6fcb8d64c7a4e36a4e5) |
| pinkplane-align | `agent/add-intrinsic-calibration` | [7316883](https://github.com/ruskophase/pinkplane-align/commit/73168837a5842c7b15cf56a162652a715d90ac79) |
| BeanoFlight | `agent/asynchronous-simulation` | This containing commit |

## Validation

- BeanoFlight: 540 passed, one skipped; BeanoSort control integration: 17 passed.
- FastCap: 54 passed, three skipped; native invariants passed.
- Camera Tuner: 58 passed. PinkPlane: 89 passed, two headless GUI skips.
- Waveform Controller changed UI paths: four passed. ESP host tests: 11 passed, plus native speaker control/RMS and lifecycle checks.
- Camera profile JSON and matching Candidate 11 copies verified.

The broad BeanoFlight suite required a compatible SciPy/Matplotlib test overlay because the host has older system scientific packages alongside NumPy 2. This overlay is machine-local and did not alter service dependencies. CI now installs the `test` extra and runs pytest, including the previously omitted function-based pipeline tests. The local run reported a 3D Matplotlib import warning; the tested reporting path uses two-dimensional plots.

## Current evidence and next stage

The [live report](../benchmarks/2026-12-30-gc-cleanup-eight-minute-validation.md), [portable analysis](../benchmarks/data/2026-12-30-gc-cleanup/summary.json), [chart](../benchmarks/data/2026-12-30-gc-cleanup/loading-readiness.png) and [exact validation request](../benchmarks/data/2026-12-30-gc-cleanup/request.json) are stored in Git. Full RAW clips, journals, model engines and local credentials remain machine-local.

The validation request overrides Candidate 11 to 6% speaker duty and 5 ms diagnostic lead. Loading the base Candidate 11 preset still gives its inherited 8% speaker duty and 4 ms valve lead. This checkpoint does not silently change those operator defaults.

Next, connect the bounded pipeline to real decisions and dispatch, validate it with firing disabled, then use short physical sorting trials with a known mixture. A simple validated colour rule can be the first decision source while trained ResNet18 weights are prepared. Judge actual purity and recovery from both output streams; timing-only inference and confirmed-track coverage do not establish those outcomes. Crowded groups remain the main association among residual timing misses.

The [machine-readable checkpoint](integration-checkpoint-2026-12-30.json) records the exact companion revisions and test counts.
