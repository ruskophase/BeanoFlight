"""After-run comparisons, including excluded measurements and candidate uncertainty."""

import csv
import json
import math
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.stats import chi2, t


def candidates(rows, near=0.95):
    """Require independent passes and keep an excluded observation visible at its setting."""
    if not 0 < near <= 1:
        raise ValueError("near-maximum fraction must be in (0,1]")
    groups = defaultdict(list)
    for r in rows:
        groups[r["direction"], r["pwm"]].append(r)
    table = []
    for (d, p), group in sorted(groups.items()):
        flags = sorted({f for row in group for f in row["flags"]})
        passes = {(r["run"], r["leg"]) for r in group}
        eligible = len(passes) >= 2 and len(group) >= 2 and not flags
        ns = sum(r["metrics"]["count"] for r in group)
        seconds = sum(r["metrics"]["seconds"] for r in group)
        rate = ns / seconds
        rates = np.array([r["metrics"]["beans_s"] for r in group])
        dispersion = float(rates.std(ddof=1)) if len(rates) > 1 else None
        # Conservative screening score. The repeated-window bound incorporates between-pass variability.
        # It is descriptive when legs share the same changing loading condition.
        lower = float(chi2.ppf(0.025, 2 * ns) / 2 / seconds) if ns else 0.0
        if dispersion is not None:
            lower = max(
                0,
                min(
                    lower,
                    float(
                        rates.mean()
                        - t.ppf(0.975, len(group) - 1)
                        * dispersion
                        / np.sqrt(len(group))
                    ),
                ),
            )
        # Inflate the provisional Poisson lower margin when the one-second bins are overdispersed.
        fano = max((r["metrics"].get("fano") or 0 for r in group), default=0)
        if fano > 1:
            lower = min(lower, max(0, rate - 1.96 * math.sqrt(ns * fano) / seconds))

        def max_measured(k, group=group):
            x = [
                r["imu"].get(
                    {
                        "gamma": "peak_gamma_windows",
                        "normal_displacement_um": "peak_normal_displacement_um_windows",
                    }.get(k, k),
                    r["imu"].get(k),
                )
                for r in group
            ]
            return max(x) if all(v is not None for v in x) else None

        sd = [
            r["metrics"]["rate_sd"]
            for r in group
            if r["metrics"]["rate_sd"] is not None
        ]
        table.append(
            {
                "direction": d,
                "pwm": p,
                "passes": len(passes),
                "eligible": eligible,
                "flags": flags,
                "beans_s": rate,
                "screening_lower_beans_s": lower,
                "between_pass_sd": dispersion,
                "within_window_sd": float(np.mean(sd)) if sd else None,
                "max_gamma": max_measured("gamma"),
                "max_normal_displacement_um": max_measured("normal_displacement_um"),
                "notes": [n for r in group for n in r["notes"]],
            }
        )
    valid = [
        r
        for r in table
        if r["eligible"]
        and r["beans_s"] > 0
        and r["screening_lower_beans_s"] > 0
        and r["max_gamma"] is not None
    ]
    if not valid:
        return {
            "settings": table,
            "candidates": {},
            "near_fraction": near,
            "pareto": [],
        }
    best = max(valid, key=lambda r: r["screening_lower_beans_s"])
    close = [
        r for r in valid if r["beans_s"] >= near * max(s["beans_s"] for s in valid)
    ]
    mild = min(close, key=lambda r: (r["max_gamma"], r["max_normal_displacement_um"]))
    stable = min(close, key=lambda r: (r["between_pass_sd"], r["within_window_sd"]))
    frontier = [
        r
        for r in valid
        if not any(
            s["beans_s"] >= r["beans_s"]
            and s["max_gamma"] <= r["max_gamma"]
            and (s["beans_s"] > r["beans_s"] or s["max_gamma"] < r["max_gamma"])
            for s in valid
        )
    ]
    return {
        "settings": table,
        "near_fraction": near,
        "pareto": frontier,
        "candidates": {
            "highest_credible_rate": best,
            "gentle_high_rate_by_peak_gamma": mild,
            "stable_high_rate": stable,
        },
    }


def report(dirs, output, near=0.95):
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    context = None
    run_ids = set()
    for folder in dirs:
        meta = json.loads((folder / "manifest.json").read_text())
        if meta["run"] in run_ids:
            raise ValueError("same run supplied twice")
        run_ids.add(meta["run"])
        # Cross-direction comparisons require the same optical geometry, convention and loading protocol.
        ctx = (
            meta["loading"],
            meta["geometry_sha256"],
            meta["calibration"],
            meta["stage"],
            meta["configuration"]["cameras"],
            meta["settle_s"],
            meta["observe_s"],
        )
        if context is not None and ctx != context:
            raise ValueError(
                "comparison includes different calibration, stage, loading or dwell"
            )
        context = ctx
        for line in (folder / "steps.jsonl").read_text().splitlines():
            rows.append(dict(json.loads(line), run=meta["run"]))
    result = candidates(rows, near)
    result["directions"] = {}
    for direction in sorted({r["direction"] for r in rows}):
        subset = [r for r in rows if r["direction"] == direction]
        usable = [
            r
            for r in result["settings"]
            if r["direction"] == direction and r["eligible"]
        ]
        observed = max(subset, key=lambda r: r["metrics"]["beans_s"])
        result["directions"][direction] = {
            "highest_observed_beans_s": observed["metrics"]["beans_s"],
            "observed_pwm": observed["pwm"],
            "observed_flags": observed["flags"],
            "eligible_repeated_settings": len(usable),
            "strongest_repeated_setting": max(
                usable, key=lambda r: r["screening_lower_beans_s"]
            )
            if usable
            else None,
        }
    result["supply_evidence"] = (
        "operator reported supply limitation"
        if any("starved" in r["flags"] or "accumulating" in r["flags"] for r in rows)
        else "upstream mass flow unmeasured at fixed 20 steps/s"
    )
    result["decision"] = (
        "Operator review and longer interleaved comparisons required before choosing a reference."
    )
    (output / "comparison.json").write_text(
        json.dumps(result, indent=2, allow_nan=False)
    )
    if not rows:
        return
    axes = [
        ("metrics", "beans_s", "Forward beans/s"),
        ("imu", "peak_hz", "Mechanical peak (Hz)"),
        ("imu", "forward_peak_g", "Forward amplitude (g peak)"),
        ("imu", "normal_peak_g", "Normal amplitude (g peak)"),
        ("imu", "phase_normal_minus_forward_deg", "Normal minus forward phase (°)"),
        ("imu", "gamma", "Downward normal peak / normal gravity"),
        ("imu", "normal_displacement_um", "Normal displacement (µm peak)"),
        ("imu", "forward_displacement_um", "Forward displacement (µm peak)"),
        ("metrics", "rate_sd", "Within-window rate SD (beans/s)"),
        ("imu", "out_rms_g", "Out-of-plane acceleration (g RMS)"),
    ]
    with (output / "intervals.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "run",
                "direction_from_behind",
                "leg",
                "PWM_pct",
                "beans",
                "seconds",
                "flags",
                "notes",
            ]
            + [v for _, _, v in axes]
        )
        for r in rows:
            writer.writerow(
                [
                    r["run"],
                    r["direction"],
                    r["leg"],
                    r["pwm"],
                    r["metrics"]["count"],
                    r["metrics"]["seconds"],
                    ",".join(r["flags"]),
                    "; ".join(r["notes"]),
                ]
                + [r[g].get(k) for g, k, _ in axes]
            )
    fig, plots = plt.subplots(5, 2, figsize=(13, 17), constrained_layout=True)
    for ax, (section, key, label) in zip(plots.flat, axes):
        for d, leg in sorted({(r["direction"], r["leg"]) for r in rows}):
            group = [
                r
                for r in rows
                if r["direction"] == d
                and r["leg"] == leg
                and r[section].get(key) is not None
            ]
            if not group:
                continue
            ax.plot(
                [r["pwm"] for r in group],
                [r[section][key] for r in group],
                ".-",
                label=f"{d} {leg}",
            )
            if key == "beans_s":
                for r in group:
                    if r["flags"]:
                        ax.plot(r["pwm"], r[section][key], "rx")
                    if r["notes"]:
                        ax.annotate(
                            "/".join(r["notes"]),
                            (r["pwm"], r[section][key]),
                            fontsize=6,
                        )
        ax.set(xlabel="PWM duty (%)", ylabel=label)
        ax.grid(alpha=0.2)
        if ax.lines:
            ax.legend(fontsize=7)
    fig.savefig(output / "sweep.png", dpi=120)
    plt.close(fig)
    fig, (trade, loop) = plt.subplots(1, 2, figsize=(12, 5), constrained_layout=True)
    for r in result["settings"]:
        if r["max_gamma"] is not None:
            trade.scatter(
                r["max_gamma"],
                r["beans_s"],
                c=("steelblue" if r["eligible"] else "gray"),
                marker="o" if r["eligible"] else "x",
            )
    frontier = sorted(result["pareto"], key=lambda point: point["max_gamma"])
    if frontier:
        trade.plot(
            [r["max_gamma"] for r in frontier],
            [r["beans_s"] for r in frontier],
            color="teal",
            ls="--",
            label="Eligible Pareto frontier",
        )
        trade.legend(fontsize=8)
    for tag, r in result["candidates"].items():
        trade.annotate(tag, (r["max_gamma"], r["beans_s"]), fontsize=7)
    trade.set(xlabel="Maximum Gamma across repeats", ylabel="Counted beans/s")
    choices = {(r["direction"], r["pwm"]) for r in result["candidates"].values()}
    samples = [r for r in rows if (r["direction"], r["pwm"]) in choices] or rows
    phase = np.linspace(0, 2 * np.pi, 100)
    for r in samples[:6]:
        if "ellipse_coeff" in r["imu"]:
            xy = np.column_stack([np.cos(phase), np.sin(phase)]) @ np.asarray(
                r["imu"]["ellipse_coeff"]
            )
            loop.plot(*xy.T, label=f"{r['direction']} {r['leg']} {r['pwm']}%")
    loop.set(
        xlabel="Forward acceleration (g)",
        ylabel="Normal acceleration (g)",
        aspect="equal",
    )
    if loop.lines:
        loop.legend(fontsize=7)
    fig.savefig(output / "tradeoff-and-trajectory.png", dpi=120)
    plt.close(fig)
    if context[3] == "pilot":
        for folder in dirs:
            pilot_trace(folder, output)


def pilot_trace(folder, output):
    meta = json.loads((folder / "manifest.json").read_text())
    ops = [
        json.loads(row) for row in (folder / "operation.jsonl").read_text().splitlines()
    ]
    changes = [o for o in ops if o["event"] == "PWM acknowledged"]
    if not changes:
        return
    origin = changes[0]["ns"]
    camera = [
        json.loads(row) for row in (folder / "camera.jsonl").read_text().splitlines()
    ]
    if len(camera) < 2:
        return
    crossings = [
        (e["time_ns"] - origin) / 1e9
        for f in camera
        for e in f["events"]
        if e["kind"] == "forward"
    ]
    edges = np.arange(
        math.ceil((camera[0]["host_ns"] - origin) / 1e9),
        math.floor((camera[-1]["host_ns"] - origin) / 1e9) + 1,
    )
    if len(edges) < 2:
        return
    counts = np.histogram(crossings, bins=edges)[0].astype(float)
    times = np.array([(f["host_ns"] - origin) / 1e9 for f in camera])
    dropped = np.diff(times) > 1.55 / meta["configuration"]["cameras"]["frame_rate_hz"]
    for lo, hi in zip(times[:-1][dropped], times[1:][dropped]):
        counts[(edges[:-1] < hi) & (edges[1:] > lo)] = np.nan
    with (output / f"delay-{meta['run']}.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["seconds_since_first_ack", "forward_count_per_second", "camera_coverage"]
        )
        for x, y in zip(edges[:-1], counts):
            writer.writerow(
                [
                    x,
                    y if np.isfinite(y) else "",
                    "complete" if np.isfinite(y) else "frame_gap",
                ]
            )
    fig, ax = plt.subplots(figsize=(12, 4), constrained_layout=True)
    ax.step(edges[:-1], counts, where="post")
    for o in changes:
        x = (o["ns"] - origin) / 1e9
        ax.axvline(x, ls=":", c="gray")
        ax.text(
            x,
            0.97,
            str(o["pwm_pct"]) + "%",
            transform=ax.get_xaxis_transform(),
            va="top",
        )
    ax.set(
        xlabel="Seconds since first PWM acknowledgement",
        ylabel="Forward crossings per 1 s",
    )
    fig.savefig(output / f"delay-{meta['run']}.png", dpi=120)
    plt.close(fig)
