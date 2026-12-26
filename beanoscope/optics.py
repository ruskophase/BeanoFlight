"""Native camera units (DN), microseconds and linear optical integrals."""

import math
from dataclasses import dataclass, fields, replace

import numpy as np
from beanofastcap.calibration import CFA_POSITIONS


@dataclass(frozen=True)
class Settings:
    cols: int = 16
    rows: int = 12
    roi: tuple = (0, 0, 1, 1)  # normalized x0,y0,x1,y1
    average: int = 4
    pulse: int = 200
    hz: float = 60
    exposure: float = 64.26
    offset: float = 45
    shutter_delay: float = 0
    shutter_extra: float = 14.26
    rise: float = 8
    fall: float = 12
    sag: float = 0.12
    sag_shape: str = "linear"
    overshoot: float = 0.04
    capacitance: float = 22000
    position: float = 0.32
    bank: str = "both"
    brightness: float = 9
    ambient: float = 0.06
    noise: float = 2
    jitter: float = 0.5
    drop: float = 0
    drift: float = 0.01
    seed: int = 296

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict) or value.keys() - {f.name for f in fields(cls)}:
            raise ValueError("Unknown acquisition setting")
        s = cls(**value)
        limits = {
            "cols": (1, 64),
            "rows": (1, 48),
            "average": (1, 32),
            "pulse": (1, 2000),
            "hz": (1, 500),
            "exposure": (15, 5000),
            "offset": (-6000, 6000),
            "shutter_delay": (-100, 100),
            "shutter_extra": (0, 30),
            "rise": (0.1, 100),
            "fall": (0.1, 100),
            "sag": (0, 0.8),
            "overshoot": (0, 0.5),
            "capacitance": (100, 200000),
            "position": (0, 1),
            "brightness": (0.1, 100),
            "ambient": (0, 2),
            "noise": (0, 50),
            "jitter": (0, 10),
            "drop": (0, 0.8),
            "drift": (0, 0.25),
            "seed": (0, 2**31 - 1),
        }
        for key, (lo, hi) in limits.items():
            n = getattr(s, key)
            if type(n) not in (float, int) or not lo <= n <= hi:
                raise ValueError(f"{key} must be between {lo} and {hi}")
        for key in ("rows", "cols", "pulse", "seed", "average"):
            if type(getattr(s, key)) is not int:
                raise ValueError(f"{key} must be a whole number")
        if s.sag_shape not in ("linear", "exponential"):
            raise ValueError("Unknown optical sag shape")
        if s.bank not in ("both", "neutral", "cool", "off", "covered"):
            raise ValueError("Unknown bank selection")
        if (
            not isinstance(s.roi, (tuple, list))
            or len(s.roi) != 4
            or any(type(x) not in (float, int) for x in s.roi)
        ):
            raise ValueError("ROI requires four fractional coordinates")
        x, y, X, Y = s.roi
        if not (0 <= x < X <= 1 and 0 <= y < Y <= 1):
            raise ValueError("ROI must fit in the camera field")
        if s.exposure <= s.shutter_extra:
            raise ValueError("Trigger LOW width must be positive")
        return replace(s, roi=tuple(s.roi))


def crop_edges(shape, s):
    h, w = shape
    x, y, X, Y = s.roi
    # Work in complete Bayer quads, preserving CFA phase at ROI edges.
    x0, x1 = int(x * w / 2) * 2, int(X * w / 2) * 2
    y0, y1 = int(y * h / 2) * 2, int(Y * h / 2) * 2
    if x1 - x0 < 2 * s.cols or y1 - y0 < 2 * s.rows:
        raise ValueError("ROI is too small for this grid of Bayer cells")
    return x0, y0, x1, y1


def gridmean(a, xe, ye):
    sums = np.add.reduceat(
        np.add.reduceat(a, ye[:-1], axis=0, dtype=np.float64), xe[:-1], axis=1
    )
    return sums / (np.diff(ye)[:, None] * np.diff(xe))


def grid_frame(raw, pattern, white, s):
    x, y, X, Y = crop_edges(raw.shape, s)
    crop = raw[y:Y, x:X]
    positions = CFA_POSITIONS[pattern]
    planes = [
        crop[i::2, j::2] for i, j in [positions[k] for k in ("R", "G1", "G2", "B")]
    ]
    h, w = planes[0].shape
    xe = np.linspace(0, w, s.cols + 1, dtype=int)
    ye = np.linspace(0, h, s.rows + 1, dtype=int)
    means = [gridmean(p, xe, ye) for p in planes]
    rgb = np.stack([means[0], (means[1] + means[2]) / 2, means[3]], axis=-1)
    sat = sum(gridmean(p >= white, xe, ye) for p in planes) / 4
    # A separate linear grey preview; rendering stretch is display-only.
    sy = max(1, math.ceil(h / 96))
    sx = max(1, math.ceil(w / 128))
    preview = sum(p[::sy, ::sx].astype(float) for p in planes) / 4
    return rgb, sat, np.uint8(np.clip(preview * 255 / white, 0, 255)), crop


def signal_energy(t, s, bank, colour):
    """Antiderivative of a causal pulse with exponential edges and level droop."""
    t = np.asarray(t, dtype=float)
    p = s.pulse
    r = s.rise * (1 + 0.35 * bank + 0.12 * colour)
    f = s.fall * (1 + 0.3 * bank + 0.18 * colour)
    k = min(0.88, s.sag * 22000 / s.capacitance * (1 + 0.2 * bank)) / p
    u = np.clip(t, 0, p)
    exp = np.exp(-u / r)
    # integral of (1-exp(-u/r))*(1-k*u)
    energy = (
        u - k * u * u / 2 + r * np.expm1(-u / r) + k * (r * r * (1 - exp) - r * u * exp)
    )
    if s.sag_shape == "exponential" and k > 0:
        # Equal end-of-pulse fractional sag with an exponential plateau.
        rate = -math.log1p(-k * p) / p
        fast = rate + 1 / r
        energy = -np.expm1(-rate * u) / rate + np.expm1(-fast * u) / fast
    # decaying overshoot after turn-on: exp(-u/(2r))-exp(-u/r)
    energy += s.overshoot * (-2 * r * np.expm1(-u / (2 * r)) + r * np.expm1(-u / r))
    endpoint = (1 - math.exp(-p / r)) * (1 - k * p) + s.overshoot * (
        math.exp(-p / (2 * r)) - math.exp(-p / r)
    )
    return energy - endpoint * f * np.expm1(-np.maximum(t - p, 0) / f)


def spatial(x, y, s, cam, bank, channel):
    cx = (s.position, 0.77)[bank]
    if cam:
        cx = 1 - cx
    cy = (0.39, 0.64)[bank]
    field = 0.15 + 0.85 * np.exp(-((x - cx) ** 2 / 0.23 + (y - cy) ** 2 / 0.36))
    spectrum = ((1, 0.90, 0.77), (0.73, 0.90, 1.09))[bank][channel]
    return field * spectrum * (1 - 0.095 * cam) * s.brightness


def bank_indices(s):
    return {"both": (0, 1), "neutral": (0,), "cool": (1,), "off": (), "covered": ()}[
        s.bank
    ]


def sim_mosaic(s, cam, rng, ordinal):
    h, w = 192, 256
    yy, xx = np.mgrid[: h // 2, : w // 2]
    x = (xx + 0.5) / (w / 2)
    y = (yy + 0.5) / (h / 2)
    start = (
        round(s.offset - s.shutter_delay) + s.shutter_delay + rng.normal(0, s.jitter)
    )
    duration = round(s.exposure - s.shutter_extra) + s.shutter_extra
    result = np.empty((h, w))
    for row, col, channel in [(0, 0, 0), (0, 1, 1), (1, 0, 1), (1, 1, 2)]:
        light = np.zeros_like(x)
        for b in bank_indices(s):
            e = signal_energy(start + duration, s, b, channel) - signal_energy(
                start, s, b, channel
            )
            light += spatial(x, y, s, cam, b, channel) * e
        level = 32 + (s.ambient * duration if s.bank != "covered" else 0)
        result[row::2, col::2] = (
            level
            + light * (1 + s.drift * np.sin(ordinal / 150))
            + rng.normal(0, s.noise, x.shape)
        )
    return np.rint(np.clip(result, 0, 4095)).astype(np.uint16)


def metrics(rgb, saturation, repeat=None, low=300, high=3000):
    cells = (rgb[..., 0] + 2 * rgb[..., 1] + rgb[..., 2]) / 4
    mean = float(cells.mean())
    q5, q95 = np.percentile(cells, [5, 95])
    divide = lambda a, b: float(a / b) if b > 0 else None
    r, g, b = rgb.mean(axis=(0, 1))
    return {
        "mean": mean,
        "minimum": float(cells.min()),
        "p05": float(q5),
        "p95": float(q95),
        "min_mean": divide(cells.min(), mean),
        "min_max": divide(cells.min(), cells.max()),
        "uniformity": divide(q5, q95),
        "cv": divide(cells.std(), mean),
        "desirable": float(np.mean((cells >= low) & (cells <= high))),
        "saturation": float(saturation.mean()),
        "rg": divide(r, g),
        "bg": divide(b, g),
        "variation": None if repeat is None else float(repeat.mean()),
        "horizontal_dn": float(cells[:, -1].mean() - cells[:, 0].mean()),
        "vertical_dn": float(cells[-1].mean() - cells[0].mean()),
    }


def cell_statistics(crop, rows, cols, row, col):
    if not 0 <= row < rows or not 0 <= col < cols:
        raise ValueError("Cell outside useful region")
    ye, xe = [
        2 * np.linspace(0, v // 2, n + 1, dtype=int)
        for v, n in zip(crop.shape, (rows, cols))
    ]
    cell = crop[ye[row] : ye[row + 1], xe[col] : xe[col + 1]]
    q = np.percentile(cell, [5, 50, 95])
    return {
        "pixel_count": cell.size,
        "mean": float(cell.mean()),
        "sd": float(cell.std()),
        "p05": float(q[0]),
        "median": float(q[1]),
        "p95": float(q[2]),
    }
