"""Acquire and validate one S3 J9 FIFO window without touching camera resources."""

import time

import numpy as np

from .vibration import signature


class CaptureFailed(RuntimeError):
    """The S3 rejected this window and allows a fresh FIFO capture."""


def read_window(probe, calibration=None):
    clock = []
    for _ in range(3):
        a = time.monotonic_ns()
        device = int(probe("clock")[2]) * 1000
        b = time.monotonic_ns()
        clock.append((b - a, (a + b) // 2 - device))
    rtt, offset = min(clock)
    capture_id = int(probe("start")[2])
    deadline = time.monotonic() + 4
    while True:
        status = probe("status")
        if status[:2] == ["IMU", "READY"]:
            break
        if status == ["IMU", "STATE", "3"]:
            raise CaptureFailed(f"J9 acquisition failed: {status}")
        if status != ["IMU", "STATE", "1"] or time.monotonic() >= deadline:
            raise RuntimeError(f"J9 acquisition failed: {status}")
        time.sleep(0.1)
    ident, n, t0, t1, water = map(int, status[2:7])
    edges, poll_gap_us, enable_high_reads = map(int, status[8:11])
    if ident != capture_id or n != 1536 or t1 <= t0:
        raise RuntimeError("unexpected J9 window identity or size")
    raw = bytearray()
    for page in range(12):
        pkg = probe("page", capture_id=ident, page=page)
        if len(pkg) != 5 or list(map(int, pkg[2:4])) != [ident, page]:
            raise RuntimeError("out-of-order J9 page")
        raw.extend(bytes.fromhex(pkg[4]))
    check = 2166136261
    for b in raw:
        check = ((check ^ b) * 16777619) & 0xFFFFFFFF
    if len(raw) != n * 12 or check != int(status[7], 16):
        raise RuntimeError("invalid J9 FIFO payload")
    mat = np.frombuffer(raw, dtype="<i2").reshape(n, 6)
    rate = n * 1e6 / (t1 - t0)
    data = signature(mat[:, 3:] * 0.000488, mat[:, :3] * 0.070, rate, calibration)
    data.update(
        start_ns=t0 * 1000 + offset,
        end_ns=t1 * 1000 + offset,
        s3_start_us=t0,
        s3_end_us=t1,
        clock_bracket_ns=rtt,
        fifo_high_words=water,
        step_rising_edges=edges,
        step_pad_rate_sps=edges * 1e6 / (t1 - t0),
        maximum_pad_poll_us=poll_gap_us,
        enable_high_reads=enable_high_reads,
        fnv1a32=status[7],
    )
    if np.any((mat == -32768) | (mat == 32767)):
        data["quality_flags"].append("imu_clipped")
    if not 1500 <= rate <= 1800 or rtt > 250_000_000:
        data["quality_flags"].append("imu_timing")
    return data, raw
