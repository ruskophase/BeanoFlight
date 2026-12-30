"""Canonical CamL line crossings. All times are exposure times in one clock domain."""

import itertools
import math
from collections import Counter
from dataclasses import dataclass

import numpy as np
from scipy.stats import chi2


@dataclass(frozen=True)
class Crossing:
    track: int
    time_ns: int
    kind: str
    frame: int


class LineCounter:
    def __init__(self, line_y=544.0, fps=59.5):
        self.line_y = line_y
        self.period = 1e9 / fps
        self.previous = {}
        self.counted = set()
        self.last_frame = self.last_ns = -1
        self.seen = set()
        self.born_below = set()

    def frame(self, index, stamp, tracks):
        if index == self.last_frame and stamp == self.last_ns:
            return []
        if index <= self.last_frame or stamp <= self.last_ns:
            raise ValueError("camera sequence/time regression")
        self.last_frame, self.last_ns = index, stamp
        result = []
        for t in tracks:
            if not t["observed_on_this_frame"] or t["centroid_px"] is None:
                continue
            seq = t["bean_sequence"]
            y = t["centroid_px"][1]
            if not math.isfinite(y):
                raise ValueError("nonfinite centroid")
            if seq not in self.seen and y >= self.line_y:
                self.born_below.add(seq)
                result.append(Crossing(seq, stamp, "first_seen_below", index))
            self.seen.add(seq)
            previous = self.previous.get(seq)
            self.previous[seq] = (index, stamp, y)
            if previous is None:
                continue
            i, ts, p = previous
            if (y >= self.line_y) == (p >= self.line_y):
                continue
            when = ts + round((stamp - ts) * (self.line_y - p) / (y - p))
            forward = y > p
            if (
                index - i != 1
                or stamp - ts > 1.55 * self.period
                or t["status"] != "confirmed"
            ):
                kind = "uncertain_forward" if forward else "uncertain_reverse"
            elif not forward:
                kind = "reverse"
            elif seq in self.counted:
                kind = "repeat_forward"
            else:
                self.counted.add(seq)
                kind = "forward"
            result.append(Crossing(seq, when, kind, index))
        return result


def window(frames, events, start, end, fps):
    """Half-open interval; require camera evidence over both boundaries, even when empty."""
    if end <= start:
        raise ValueError("empty observation window")
    seconds = (end - start) / 1e9
    times = [t for t in frames if start - 1.55e9 / fps <= t <= end + 1.55e9 / fps]
    selected = [e for e in events if start <= e.time_ns < end]
    counts = Counter(e.kind for e in selected)
    issues = []
    if not times or times[0] > start or times[-1] < end:
        issues.append("incomplete_camera_window")
    gaps = sum(
        max(1, round((b - a) * fps / 1e9) - 1)
        for a, b in itertools.pairwise(times)
        if b - a > 1.55e9 / fps and b > start and a < end
    )
    if gaps:
        issues.append("camera_frame_gaps")
    if any(
        counts[k]
        for k in (
            "uncertain_forward",
            "uncertain_reverse",
            "first_seen_below",
            "repeat_forward",
        )
    ):
        issues.append("track_coverage_review")
    n = counts["forward"]
    # Equal-duration bins; retains all exposure time for non-integral windows.
    k = max(1, math.floor(seconds))
    bins = np.histogram(
        [(e.time_ns - start) / 1e9 for e in selected if e.kind == "forward"],
        bins=k,
        range=(0, seconds),
    )[0]
    fano = float(bins.var(ddof=1) / bins.mean()) if k > 1 and n else None
    return {
        "count": n,
        "seconds": seconds,
        "beans_s": n / seconds,
        "crossings": dict(counts),
        "missing_frames_estimate": gaps,
        "quality_flags": issues,
        "bin_counts": bins.tolist(),
        "bin_seconds": seconds / k,
        "rate_sd": float(bins.std(ddof=1) * k / seconds) if k > 1 else None,
        "fano": fano,
        "poisson95_beans_s": [
            float(chi2.ppf(0.025, 2 * n) / 2 / seconds) if n else 0.0,
            float(chi2.ppf(0.975, 2 * (n + 1)) / 2 / seconds),
        ],
    }
