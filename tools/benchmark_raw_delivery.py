"""Time exact green-plane preparation on read-only archived CamL frames."""

import argparse
import ctypes
import json
import random
import subprocess
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
from replay_decision_coverage import check_idle, summary

from beanoflight.source import MMapRawVideoSource, _opencv_green_plane, _raw_green_plane


def native_candidate(directory):
    # The OpenCV uint16 average rounds half integers to even. Preserve row pitch.
    lib_path = Path(directory) / "green.so"
    subprocess.run(
        [
            "cc",
            "-O3",
            "-std=c99",
            "-shared",
            "-fPIC",
            "-x",
            "c",
            "-",
            "-o",
            str(lib_path),
        ],
        input=b"""
#include <stddef.h>
#include <stdint.h>
void green(const uint16_t *raw, size_t stride, size_t h, size_t w,
           const uint8_t *lut, uint8_t *out) {
    for(size_t y=0;y<h;y++){
        const uint16_t *top=raw+2*y*stride, *bottom=top+stride;
        for(size_t x=0;x<w;x++){
            unsigned sum=(unsigned)top[2*x+1]+bottom[2*x];
            out[y*w+x]=lut[(sum>>1)+((sum&3)==3)];
        }
    }
}
""",
        check=True,
    )
    fn = ctypes.CDLL(str(lib_path)).green
    fn.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    fn.restype = None

    def apply(mosaic, table):
        h, w = mosaic.shape
        assert (
            mosaic.dtype == np.uint16
            and mosaic.strides[1] == 2
            and not (h % 2 or w % 2)
        )
        assert (
            table.shape == (65536,)
            and table.dtype == np.uint8
            and table.flags.c_contiguous
        )
        result = np.empty((h // 2, w // 2), np.uint8)
        fn(
            mosaic.ctypes.data,
            mosaic.strides[0] // 2,
            h // 2,
            w // 2,
            table.ctypes.data,
            result.ctypes.data,
        )
        return result

    return apply


def cv_channels(mosaic, lut):
    h, w = mosaic.shape
    top = cv2.extractChannel(mosaic[::2].reshape(h // 2, w // 2, 2), 1)
    bottom = cv2.extractChannel(mosaic[1::2].reshape(h // 2, w // 2, 2), 0)
    return cv2.LUT(cv2.addWeighted(top, 0.5, bottom, 0.5, 0), lut)


def run(args):
    check_idle(args.station_journal)
    cv2.setNumThreads(2)
    rng = random.Random(20261121)
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        candidates = {
            "current": _raw_green_plane,
            "opencv_lut": _opencv_green_plane,
            "opencv_channels_lut": cv_channels,
            "fused_loop": native_candidate(tmp),
        }
        # Arbitrary uint16 values catch half-even rounding errors hidden by shifted sensor RAW.
        data = np.random.default_rng(1).integers(
            0, 65536, size=(80, 100), dtype=np.uint16
        )[:, 4:96]
        lut = np.random.default_rng(2).integers(0, 256, size=65536, dtype=np.uint8)
        expected = _raw_green_plane(data, lut)
        for name, func in candidates.items():
            if not np.array_equal(func(data, lut), expected):
                raise AssertionError(name + " failed pitched uint16 parity")
        for path in args.recordings:
            times = {k: [] for k in candidates}
            deltas = {k: [] for k in candidates}
            src = MMapRawVideoSource(path, crop_processing="calibrated")
            pixels = 0
            try:
                for j, i in enumerate(
                    np.linspace(
                        0, src.metadata.frame_count - 1, num=args.samples, dtype=int
                    )
                ):
                    if j % 32 == 0:
                        check_idle(args.station_journal)
                    f = src.frame(int(i))
                    try:
                        names = list(candidates)
                        rng.shuffle(names)
                        costs = {}
                        for name in names:
                            tick = time.perf_counter_ns()
                            a = candidates[name](f.mosaic, src._stored_detection_lut)
                            costs[name] = (time.perf_counter_ns() - tick) / 1e6
                            if not np.array_equal(a, f.detection_gray):
                                raise AssertionError((name, int(i)))
                        for name in names:
                            times[name].append(costs[name])
                            deltas[name].append(costs["current"] - costs[name])
                        pixels += f.detection_gray.size
                    finally:
                        src.release_frame(f)
            finally:
                src.close()
            out[path.name] = {
                "pixels_compared_per_variant": pixels,
                "frames": len(times["current"]),
                "stage_ms": {k: summary(v) for k, v in times.items()},
                "paired_saving_ms": {k: summary(v) for k, v in deltas.items()},
            }
    args.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("recordings", nargs="+", type=Path)
    p.add_argument("--samples", type=int, default=240)
    p.add_argument("--station-journal", type=Path)
    p.add_argument("--output", required=True, type=Path)
    run(p.parse_args())
