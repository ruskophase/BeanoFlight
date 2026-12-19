"""Equivalent-time simulation and analysis on a shared grid of exposure-edge times."""

import math
from dataclasses import asdict

import numpy as np
from optics import bank_indices, signal_energy, spatial


def prepare(s, p, *, tail_end_us=None):
    defaults = {
        "method": "end",
        "start": -40,
        "end": 320,
        "step": 5,
        "frames": 8,
        "repeats": 2,
        "order": "alternating",
        "smooth": 1,
        "lamp_multiplier": 1,
    }
    if not isinstance(p, dict) or p.keys() - defaults.keys():
        raise ValueError("Unknown sweep option")
    p = defaults | p
    if p["method"] not in ("direct", "end", "start") or p["order"] not in (
        "ascending",
        "alternating",
        "random",
    ):
        raise ValueError("Invalid sweep method or order")
    for key, low, high in [
        ("start", -6000, 6000),
        ("end", -6000, 6000),
        ("step", 1, 100),
        ("frames", 1, 64),
        ("repeats", 1, 12),
        ("smooth", 1, 9),
        ("lamp_multiplier", 1, 8),
    ]:
        if type(p[key]) is not int or not low <= p[key] <= high:
            raise ValueError(f"Invalid {key} (integer {low} to {high})")
    if p["smooth"] % 2 != 1:
        raise ValueError("Smoothing window must be odd")
    start, end, step = p["start"], p["end"], p["step"]
    if end <= start or (end - start) % step:
        raise ValueError("End must land on the timing grid")
    count = (end - start) // step + 1
    if (
        not 3 <= count <= 1001
        or count * p["frames"] * p["repeats"] * 2 * s.rows * s.cols * 3 > 8_000_000
    ):
        raise ValueError(
            "Sweep exceeds the sample budget. Reduce grid, repeats, frames or points."
        )
    # Simulation tail guard: after eight slowest time constants residual is <0.034% of edge signal.
    tail = s.pulse + 8 * s.fall * (1 + 0.3 + 0.36) if tail_end_us is None else tail_end_us
    period = 1e6 / (s.hz * p["lamp_multiplier"])
    if tail_end_us is not None:
        period = math.ceil(period)  # S3 uses the same whole-microsecond slot for every flash.
    duration = round(s.exposure - s.shutter_extra) + s.shutter_extra
    if duration >= period or s.pulse >= period:
        raise ValueError("Exposure and lamp duration must fit between consecutive lamp pulses")
    if duration <= s.shutter_extra:
        raise ValueError("Quantized trigger width must be at least one tick")
    offset = duration if p["method"] == "end" else 0
    requested = np.arange(start, end + 1, step, dtype=float)
    first_tick = math.floor(start - offset - s.shutter_delay + 0.5)
    actual = first_tick + (requested - start) + s.shutter_delay + offset
    first = actual[0] - offset
    last = actual[-1] + (0 if p["method"] == "end" else duration)
    margin = 6 * s.jitter
    if first - margin < -period + tail or last + margin >= period:
        raise ValueError("Exposure could overlap a neighbouring pulse")
    if p["method"] == "end" and actual[-1] - duration + margin > 0:
        raise ValueError(
            "Increase exposure so its beginning stays before the pulse at every offset"
        )
    if p["method"] == "start" and actual[0] + duration - margin < tail:
        raise ValueError("Increase exposure so its end stays beyond the assumed optical tail")
    return p, actual, duration


def derivative(t, level, error, width=1):
    """Local slopes on actual abscissas. Invalid neighbours break reconstruction."""
    result = np.full_like(level, np.nan, dtype=float)
    uncertainty = result.copy()
    radius = max(1, width // 2)
    for i in range(1, len(t) - 1):
        a = max(0, i - radius)
        b = min(len(t), i + radius + 1)
        x = t[a:b] - np.mean(t[a:b])
        if width == 1:
            left = t[i] - t[i - 1]
            right = t[i + 1] - t[i]
            weights = np.array(
                [
                    -right / (left * (left + right)),
                    (right - left) / (left * right),
                    left / (right * (left + right)),
                ]
            )
        else:
            weights = x / np.dot(x, x)
        result[i] = np.tensordot(weights, level[a:b], axes=1)
        uncertainty[i] = np.sqrt(np.tensordot(weights**2, error[a:b] ** 2, axes=1))
    return result, uncertainty


def simulate(s, config, progress=lambda a, b: None, cancel=lambda: False):
    p, t, T = prepare(s, config)
    rng = np.random.default_rng(s.seed)
    n = len(t)
    nr = p["repeats"] * p["frames"]
    shape = (n, nr, 2, s.rows, s.cols, 3)
    raw = np.full(shape, np.nan, dtype=np.float32)
    saturated = np.zeros((n, 2, s.rows, s.cols, 3), bool)
    jitter = np.full((n, nr), np.nan)
    ids = np.zeros((n, nr, 2), np.int32)
    x0, y0, x1, y1 = s.roi
    y, x = np.mgrid[: s.rows, : s.cols]
    x = x0 + (x + 0.5) * (x1 - x0) / s.cols
    y = y0 + (y + 0.5) * (y1 - y0) / s.rows
    maps = np.array(
        [
            [[spatial(x, y, s, c, b, k) for k in range(3)] for c in range(2)]
            for b in range(2)
        ]
    ).transpose(0, 1, 3, 4, 2)
    base = 32 + (s.ambient * T if s.bank != "covered" else 0)
    # Exposure-matched LED-off measurements, shared across offsets. Their constant cancels in differentiation.
    baseline = base + rng.normal(0, s.noise, (nr, 2, s.rows, s.cols, 3))
    ordinal = 0
    for repeat in range(p["repeats"]):
        order = np.arange(n)
        if p["order"] == "random":
            rng.shuffle(order)
        elif p["order"] == "alternating" and repeat % 2:
            order = order[::-1]
        for i in order:
            if cancel():
                raise InterruptedError("Sweep stopped")
            sl = slice(repeat * p["frames"], (repeat + 1) * p["frames"])
            error = rng.normal(0, s.jitter, p["frames"])
            starts = t[i] + error - (T if p["method"] == "end" else 0)
            jitter[i, sl] = error
            intensity = np.zeros((p["frames"], 2, s.rows, s.cols, 3))
            for b in bank_indices(s):
                e = np.stack(
                    [
                        signal_energy(starts + T, s, b, k)
                        - signal_energy(starts, s, b, k)
                        for k in range(3)
                    ],
                    axis=-1,
                )
                intensity += maps[b] * e[:, None, None, None, :]
            ordinals = ordinal + np.arange(1, p["frames"] + 1)
            values = (
                base
                + intensity
                * (1 + s.drift * np.sin(ordinals / 150))[:, None, None, None, None]
                + rng.normal(0, s.noise, intensity.shape)
            )
            received = rng.random((p["frames"], 2)) >= s.drop
            ids[i, sl] = ordinals[:, None] * received
            values = np.where(received[:, :, None, None, None], values, np.nan)
            saturated[i] |= np.any(values >= 4094.5, axis=0)
            raw[i, sl] = np.clip(np.rint(values), 0, 4095)
            ordinal += p["frames"]
            progress(ordinal, n * nr)
    arrays = {
        "time": t,
        "requested_time": np.arange(p["start"], p["end"] + 1, p["step"]),
        "raw": raw,
        "baseline": baseline.astype("f4"),
        "saturated": saturated,
        "event_ids": ids,
        "jitter_truth_us": jitter,
    }
    arrays.update(reduce_exposures(t, raw, arrays["baseline"], saturated, p))
    meta = {
        "settings": asdict(s),
        "sweep": p,
        "illumination": {
            "multiplier": p["lamp_multiplier"],
            "scheduled_hz": s.hz * p["lamp_multiplier"] if bank_indices(s) else 0,
            "basis": "Simulation of identical pulses; every exposure samples the first lamp slot. No inter-flash recharge model.",
        },
        "source": "simulation",
        "cameras": ["CamL", "CamR"],
        "unit": "decoded DN",
        "trigger_tick_us": 1,
        "actual_exposure_us": T,
        "actual_exposure_basis": "simulation model",
        "effective_resolution_us": None,
        "shutter_uncertainty_us": None,
        "baseline": "matched synthetic ambient + black",
        "missing_camera_frames": int(np.count_nonzero(ids == 0)),
        "axes": "time, [exposure repeat], camera, row, column, RGB",
    }
    return meta, arrays


def reduce_exposures(t, raw, baseline, saturated, p):
    nr = raw.shape[1]
    valid = np.isfinite(raw)
    counts = valid.sum(axis=1)
    average = np.divide(
        np.nansum(raw, axis=1, dtype=float),
        counts,
        out=np.full(counts.shape, np.nan),
        where=counts > 0,
    )
    variance = np.nansum((raw - average[:, None]) ** 2, axis=1, dtype=float)
    se = np.sqrt(
        np.divide(
            variance,
            counts * np.maximum(counts - 1, 1),
            out=np.full_like(average, np.nan),
            where=counts > 1,
        )
    )
    corrected = average - baseline.mean(axis=0)
    # A clipped region or missing point must not contribute to a quantitative waveform.
    corrected[saturated] = np.nan
    arrays = {
        "counts": counts.astype("u2"),
        "energy": corrected,
        "energy_se": np.hypot(se, baseline.std(axis=0, ddof=1) / math.sqrt(nr))
        if nr > 1
        else np.full_like(se, np.nan),
    }
    if p["method"] != "direct":
        sign = -1 if p["method"] == "start" else 1
        for key, width in [("slope", 1), ("smooth", p["smooth"])]:
            out, err = derivative(t, corrected, se, width)
            arrays[key] = sign * out
            arrays[key + "_se"] = err
    return arrays


def characteristics(t, y, pulse):
    """Interpolate threshold crossings on a complete contiguous waveform only."""
    result = {
        "peak": None,
        "plateau": None,
        "sag_pct": None,
        "rise_us": None,
        "fall_us": None,
        "fwhm_us": None,
        "delay10_us": None,
        "area_dn": None,
        "overshoot_pct": None,
        "undershoot_pct": None,
        "residual_dn_per_us": None,
        "stable_duration_us": None,
        "stable_from_us": None,
    }
    good = np.flatnonzero(np.isfinite(y))
    if len(good) < 5 or np.any(np.diff(good) != 1):
        return result
    t = t[good]
    y = y[good]
    early = (t >= 0.25 * pulse) & (t <= 0.4 * pulse)
    late = (t >= 0.7 * pulse) & (t <= 0.85 * pulse)
    if not early.any() or not late.any():
        return result
    plateau = float(y[early].mean())
    if plateau <= 0:
        return result

    def crossing(fraction, up):
        target = plateau * fraction
        indices = np.flatnonzero(
            ((y[:-1] < target) & (y[1:] >= target) & (t[:-1] < pulse * 0.4))
            if up
            else ((y[:-1] >= target) & (y[1:] < target) & (t[1:] >= pulse * 0.85))
        )
        if not len(indices):
            return None
        i = indices[0]
        return float(t[i] + (target - y[i]) * (t[i + 1] - t[i]) / (y[i + 1] - y[i]))

    a, b = crossing(0.1, True), crossing(0.9, True)
    c, d = crossing(0.9, False), crossing(0.1, False)
    peak = float(y.max())
    e, f = crossing(0.5 * peak / plateau, True), crossing(0.5 * peak / plateau, False)
    result.update(
        peak=peak,
        plateau=plateau,
        sag_pct=100 * (1 - float(y[late].mean()) / plateau),
        delay10_us=a,
        rise_us=None if a is None or b is None else b - a,
        fall_us=None if c is None or d is None else d - c,
        fwhm_us=None if e is None or f is None else f - e,
        overshoot_pct=100 * (peak / plateau - 1),
    )
    after = y[t > pulse]
    if len(after):
        result["undershoot_pct"] = float(max(0, -after.min()) * 100 / plateau)
        result["residual_dn_per_us"] = float(after[-1])
    ok = (t >= 0) & (t <= pulse) & (abs(y - plateau) <= 0.05 * plateau)
    indices = np.flatnonzero(ok)
    if len(indices):
        segments = np.split(indices, np.flatnonzero(np.diff(indices) != 1) + 1)
        segment = max(segments, key=lambda z: t[z[-1]] - t[z[0]])
        result["stable_from_us"] = float(t[segment[0]])
        result["stable_duration_us"] = float(t[segment[-1]] - t[segment[0]])
    if t[0] < 0 and t[-1] > pulse and abs(y[-1]) < 0.01 * plateau:
        result["area_dn"] = float(np.sum(np.diff(t) * (y[1:] + y[:-1]) / 2))
    return result
