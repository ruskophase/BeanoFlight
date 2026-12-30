# Mock ResNet18 and YOLO inference — 29 December 2026

The existing stereo ResNet18 classifier is inexpensive enough to remain the first classification integration to try. YOLO26n can also execute within one 60 Hz frame interval in isolation, but it performs a different task and does not replace calibrated colour, stereo correspondence, geometry or trajectory calculations.

These are local, warmed TensorRT measurements on the machine, not published vendor FPS. None of the model outputs controlled hardware, and no classification or segmentation accuracy was evaluated.

## Measured inference latency

All times are milliseconds per invocation. `GPU` excludes transfers; `H2D + GPU + D2H` includes the transfers reported by trtexec. CPU image preparation and application scheduling are separate.

| Model | Work per invocation | GPU median | GPU p99 | H2D + GPU + D2H median | H2D + GPU + D2H p99 | Samples |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Mock stereo ResNet18 | One bean, two 224 × 224 crops | 1.338 | 1.344 | 1.404 | 1.413 | 11191 |
| Mock stereo ResNet18, batch 4 | Four beans, eight 224 × 224 crops | 3.804 | 3.818 | 4.013 | 4.029 | 3948 |
| Mock YOLO26n detection | Two 640 × 640 camera images | 7.064 | 7.089 | 7.767 | 7.798 | 2128 |
| Mock YOLO26n segmentation | Two 640 × 640 camera images | 8.851 | 8.885 | 9.891 | 9.935 | 1700 |

The four-bean ResNet batch averages about 0.95 ms of GPU computation per bean, but an individual bean waits for the whole approximately 3.8 ms batch and any time spent forming it. Deadline-aware small batches are preferable to waiting for a full batch.

At 60 stereo frame pairs/s, running the detection engine on every pair would account for about 42.4% of one second of GPU compute time; segmentation about 53.1%. At 15 beans/s and two classified stereo observations per bean, the ResNet single-bean case would account for about 4.0%. These are arithmetic workload estimates from isolated measurements, not demonstrated utilization or end-to-end throughput under live capture.

## Inputs and model provenance

- ResNet18 uses the existing mock stereo classifier: shared stem/layer 1 for the two views, concatenation and 1×1 fusion, followed by layers 2–4 and four output categories. Its mock brightness labels are not trained bean categories. Two float32 RGB NCHW 224×224 inputs are required. This is the project's stereo ResNet18 variant, not a claim about every standard ResNet18 deployment.
- YOLO26n detection and segmentation were instantiated from Ultralytics architectures with random weights, seed 20261229, four classes, 640×640 inputs, dynamic batch 1–2, ONNX opset 17, and end-to-end export. The detection engine processes independent camera images, not paired-bean identity. External filtering, mask reconstruction and stereo matching are excluded.
- A 1456×1088 view was letterboxed to 640×640 for the reference input-preparation timing. Whether that resolution preserves enough bean detail must be tested with trained models. Segmentation was included because boxes alone do not provide the silhouettes used by our current geometry measurements.

The architecture/export references are [Ultralytics YOLO26](https://docs.ultralytics.com/models/yolo26/) and [TensorRT export](https://docs.ultralytics.com/integrations/tensorrt/). Model files, export settings and hashes are in `artifacts/inference-comparison-20261229/models.json`; engine build commands and hashes are in `engines.json`.

## Method

The Jetson was headless, in MAXN_SUPER, with CPU/GPU/EMC clocks locked at 1.728/1.020/3.199 GHz. No camera job or other inference benchmark ran concurrently. TensorRT 10.3.0 built native engines with FP16 permitted, TF32 disabled, workspace 1024 MiB and builder optimization level 3. Input/output buffers remain float32. Ultralytics 8.4.265 and Torch 2.5.1 were used only in a separate export environment; the production Python environment was not modified.

Each case ran three times with alternating order, one inference stream, a 1000 ms warm-up and at least five seconds of samples per repetition. Results pool the exported per-inference timings. trtexec pipelines enqueue/copy operations; this is an inference microbenchmark, not an application callback or cold-start latency measurement. RAW decoding, photometric calibration, tracking, geometry, external YOLO postprocessing, Python scheduling and valve dispatch are excluded. Live GPU/CPU contention remains to be measured before enabling classification in a sorting recipe.

Separate serial CPU preprocessing on synthetic BGR images, one OpenCV thread:

| Preparation | Mean ms | p99 ms |
| --- | ---: | ---: |
| Two 320px crops → normalized 224px RGB tensors | 2.012 | 2.051 |
| Two 1456×1088 views → normalized 640px RGB letterboxes | 4.752 | 4.816 |

The production stereo classifier overlaps work for its two views, so these serial preprocessing figures are reference costs rather than its measured application latency. Individual percentiles have not been added together.

## Reproduce and inspect

Run from the BeanoFlight directory with the machine idle:

```sh
.venv/bin/python tools/benchmark_mock_inference.py \
  --engine-directory artifacts/inference-comparison-20261229 \
  --output artifacts/inference-comparison-20261229/inference-results.json \
  --station-root var/machine-jobs/runs
```

`--station-root` reserves camera access and refuses to overlap an active machine job. Native engines must be rebuilt for a different GPU/TensorRT runtime. The exact export and build scripts used are retained with the local artifacts as `export-used.py` and `build-used.py`; they reference this workstation's paths. Engine files and large timing traces are intentionally local artifacts.

Evidence: `inference-results.json`, `aggregate-results.json`, all `*-times.json` traces and logs in `/home/doceave/Beano/BeanoFlight/artifacts/inference-comparison-20261229/`.
