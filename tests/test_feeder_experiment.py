"""Hardware-free experiment tests. No serial device or camera is opened."""

import json
from argparse import Namespace
from concurrent.futures import Future
from unittest.mock import patch

import numpy as np
import pytest
from beanoflight.feeder_experiment.counting import LineCounter, window
from beanoflight.feeder_experiment.report import candidates
from beanoflight.feeder_experiment.run import (
    calibration_for_run,
    motor_command,
    schedule,
)
from beanoflight.feeder_experiment.sensors import imu_window
from beanoflight.feeder_experiment.vibration import signature

CAL = {"axis_signs": [1, 1, 1], "theta_deg": 0, "floor_deg": 0}


def track(y, ident=1, seen=True, status="confirmed"):
    return {
        "centroid_px": [12, y],
        "observed_on_this_frame": seen,
        "bean_sequence": ident,
        "status": status,
    }


def test_canonical_crossings_and_replays():
    c = LineCounter(50, 100)
    c.frame(5, 100_000_000, [track(40, status="tentative"), track(30, 2)])
    rows = [track(60), track(60, 2)]
    events = c.frame(6, 110_000_000, rows)
    assert [e.kind for e in events] == ["forward"] * 2
    assert events[0].time_ns == 105_000_000
    assert c.frame(6, 110_000_000, rows) == []
    assert c.frame(7, 120_000_000, [track(40)])[0].kind == "reverse"
    assert c.frame(8, 130_000_000, [track(51)])[0].kind == "repeat_forward"
    with pytest.raises(ValueError):
        c.frame(7, 140_000_000, [])


def test_occlusion_predictions_fragments_and_gaps():
    c = LineCounter(50, 100)
    c.frame(0, 1, [track(40)])
    assert not c.frame(1, 10_000_001, [track(60, seen=False)])
    assert c.frame(2, 20_000_001, [track(70)])[0].kind == "uncertain_forward"
    assert c.frame(3, 30_000_001, [track(71, 99)])[0].kind == "first_seen_below"
    assert len(c.counted) == 0
    assert (
        "camera_frame_gaps"
        in window([1, 10_000_001, 40_000_001], [], 1, 40_000_001, 100)["quality_flags"]
    )


def test_empty_window_versus_missing_camera_and_boundary():
    samples = list(range(0, 2_000_000_001, 10_000_000))
    m = window(samples, [], 100_000_000, 1_100_000_000, 100)
    assert (
        not m["quality_flags"] and m["beans_s"] == 0 and m["poisson95_beans_s"][1] > 0
    )
    assert window([], [], 0, 1_000_000_000, 100)["quality_flags"]
    c = LineCounter(0, 100)
    c.frame(0, 10_000_000, [track(-1)])
    e = c.frame(1, 20_000_000, [track(1)])
    assert window(samples, e, 0, 15_000_000, 100)["count"] == 0
    assert window(samples, e, 15_000_000, 30_000_000, 100)["count"] == 1


@pytest.mark.parametrize("theta,alpha", [(0, 0), (41, -12)])
def test_transformed_trajectory(theta, alpha):
    fs = 1660
    t = np.arange(1660) / fs
    w = 2 * np.pi * 125 * t
    ang = np.radians(theta - alpha)
    f = 2 * np.cos(w)
    n = np.sin(w)
    x = f * np.cos(ang) + n * np.sin(ang)
    y = -f * np.sin(ang) + n * np.cos(ang)
    a = np.column_stack((x + 0.5, y + 0.86, 0.02 * np.cos(w)))
    s = signature(a, np.zeros_like(a), fs, dict(CAL, theta_deg=theta, floor_deg=alpha))
    assert s["peak_hz"] == pytest.approx(125, abs=0.05)
    assert s["forward_rms_g"] == pytest.approx(2**0.5)
    assert s["normal_peak_g"] == pytest.approx(1, abs=0.005)
    assert s["phase_normal_minus_forward_deg"] == pytest.approx(-90, abs=0.1)
    assert s["handedness"] == "CCW" and s["ellipse_ratio"] == pytest.approx(
        0.5, abs=0.005
    )
    assert s["gamma"] == pytest.approx(1 / np.cos(np.radians(alpha)), rel=0.001)
    assert s["normal_displacement_um"] == pytest.approx(
        9.80665e6 / (2 * np.pi * 125) ** 2, rel=0.002
    )


def test_unverified_axes_and_no_signal():
    a = np.zeros((512, 3))
    s = signature(a, None, 1660, None)
    assert (
        "no_spectral_peak" in s["quality_flags"]
        and "gamma" not in s
        and "gyro_ac_rms_dps" not in s
    )
    a[:, 0] = np.sin(np.arange(512) * 0.21)
    assert "axes_unverified" in signature(a, None, 1660, None)["quality_flags"]
    rest = {"mean_sensor_g": [-0.5, -0.866, 0], "vector_ac_rms_g": 0.017}
    assert calibration_for_run(
        {"axes_verified": True, "axis_signs": [-1, -1, 1], "floor_deg": -8}, rest
    )["theta_deg"] == pytest.approx(30, abs=0.1)
    with pytest.raises(ValueError):
        calibration_for_run(
            {"axes_verified": True, "axis_signs": [1, 1, -1], "floor_deg": -8}, rest
        )


def test_schedules():
    assert schedule("pilot", [28, 30, 32]) == [("pilot", p) for p in (28, 30, 32)]
    assert [p for _, p in schedule("pilot")] == [25, 30, 25, 30, 25]
    for invalid in (float("nan"), 32.25, 41):
        with pytest.raises(ValueError):
            schedule("pilot", [invalid])
    for stage, length in [("direction", 41), ("fine", 81)]:
        p = [d for _, d in schedule(stage)]
        assert len(p) == length and p == p[::-1] and p.count(40) == 1 and p[0] == 20
    x = schedule("repeat", [28, 30, 32], 3)
    assert x == schedule("repeat", [28, 30, 32], 3) and len(x) == 9


def test_rankings_exclude_unreliable_fast_measurements():
    rows = []
    for p, rate, gamma, flags in [
        (28, 20, 0.8, []),
        (30, 21, 1.4, []),
        (32, 32, 3, ["excessive"]),
        (33, 40, 2, ["incomplete_camera_window"]),
    ]:
        for leg in ("up", "down"):
            rows.append(
                {
                    "run": "a",
                    "leg": leg,
                    "direction": "CW",
                    "pwm": p,
                    "flags": flags,
                    "notes": [],
                    "metrics": {
                        "count": 8 * rate,
                        "seconds": 8,
                        "beans_s": rate,
                        "rate_sd": 0.4,
                    },
                    "imu": {"gamma": gamma, "normal_displacement_um": 10},
                }
            )
    result = candidates(rows)
    assert result["candidates"]["gentle_high_rate_by_peak_gamma"]["pwm"] == 28
    assert result["candidates"]["highest_credible_rate"]["pwm"] == 30
    assert not candidates(rows[:1])["candidates"]


class Probe:
    def __init__(self, corrupt=False):
        self.raw = np.zeros((1536, 6), dtype="<i2").tobytes()
        self.hash = 2166136261
        for b in self.raw:
            self.hash = ((self.hash ^ b) * 16777619) & 0xFFFFFFFF
        self.corrupt = corrupt

    def api(self, path, command, **kw):
        import time

        if command == "clock":
            r = f"IMU CLOCK {time.monotonic_ns() // 1000}"
        elif command == "start":
            r = "IMU START 13"
        elif command == "status":
            r = f"IMU READY 13 1536 1000 926300 12 {self.hash + int(self.corrupt):08x} 0 1800 700"
        else:
            p = kw["page"]
            r = f"IMU PAGE 13 {p} " + self.raw[p * 1536 : (p + 1) * 1536].hex()
        return {"reply": r}


@pytest.mark.parametrize("corrupt", [False, True])
def test_fifo_pages(tmp_path, corrupt):
    if corrupt:
        with pytest.raises(RuntimeError, match="payload"):
            imu_window(Probe(True), tmp_path, "fifo", None)
    else:
        data = imu_window(Probe(), tmp_path, "fifo", None)
        assert (
            data["samples"] == 1536 and (tmp_path / "fifo.bin").stat().st_size == 18432
        )


@pytest.mark.parametrize("failure", ["normal", "disconnect", "commands"])
def test_supervised_pilot_with_fake_instruments(tmp_path, monkeypatch, failure):
    import beanoflight.feeder_experiment.run as lab

    class Clock:
        ns = 10**9

        def monotonic(self):
            return self.ns / 1e9

        def monotonic_ns(self):
            return self.ns

        def sleep(self, n):
            self.ns += round(n * 1e9)

    clock = Clock()
    calls = []
    import queue
    from types import SimpleNamespace

    inbox = queue.Queue()
    monkeypatch.setattr(
        lab, "queue", SimpleNamespace(Queue=lambda: inbox, Empty=queue.Empty)
    )
    dispatched = []

    class Controller:
        owned = False
        error = None

        def __init__(self, *args):
            pass

        def acquire(self):
            self.owned = True

        def state(self):
            return {"device": {}}

        def configure(self, b):
            assert b["conveyor"]["speed_steps_per_second"] == 20

        def verify_configuration(self, b):
            pass

        def set_vibration(self, v, p):
            self.duty = p
            calls.append(("set", p))

        def feed(self, v):
            calls.append(("feed", v))

        def api(self, path, **kw):
            if path == "stop":
                calls.append(("stop", 0))
                return
            if path in ("conveyor/enabled", "vibration/enabled"):
                calls.append((path, kw["enabled"]))
                return
            if kw["command"] == "conveyor":
                return {
                    "reply": "CONV SPEED_SPS 20 DIR FORWARD ENABLED 1 CURRENT_SPS 20 DRIVER_ENABLED 1"
                }
            return {
                "reply": f"VIB FREQ_HZ 2000 DIR CLOCKWISE ENABLED 1 DUTY_PCT {self.duty}"
            }

        def close(self):
            self.owned = False

    class Cam:
        frames = (10**16,)

        def __init__(self, *args):
            pass

        def start(self):
            pass

        def check(self):
            if failure == "commands" and not dispatched and clock.monotonic() > 2:
                inbox.put("pause")
                inbox.put("resume")
                dispatched.append("paused")
            elif (
                failure == "commands" and len(dispatched) == 1 and clock.monotonic() > 4
            ):
                for command in ("hold", "extend 2", "GOOD", "resume"):
                    inbox.put(command)
                dispatched.append("held")
            if failure == "disconnect" and clock.monotonic() > 2:
                raise RuntimeError("camera disconnected")

        def close(self):
            calls.append(("closed", 0))

        def request_images(self, *a):
            pass

        def measure(self, a, b):
            return {
                "count": 1,
                "beans_s": 1 / (max(1, b - a) / 1e9),
                "seconds": (b - a) / 1e9,
                "quality_flags": [],
                "rate_sd": 0,
            }

    class Immediate:
        def __init__(self, **kw):
            pass

        def submit(self, fn, *args):
            f = Future()
            f.set_result(fn(*args))
            return f

        def shutdown(self, **kw):
            pass

    def imu(ctl, d, name, cal):
        return {
            "raw_file": name,
            "step_rising_edges": 0 if name == "stationary" else 21,
            "enable_high_reads": int(name == "stationary"),
            "maximum_pad_poll_us": 1800,
            "mean_sensor_g": [0, 1, 0],
            "vector_ac_rms_g": 0.01,
            "quality_flags": [],
            "start_ns": clock.ns + 100_000_000,
            "end_ns": clock.ns + 1_150_000_000,
            "clock_bracket_ns": 1_000_000,
        }

    def save(name, data):
        p = tmp_path / name
        p.write_text(json.dumps(data))
        return p

    (tmp_path / "geometry").mkdir()
    save("geometry/homography.json", {})
    bundle = save("bundle", {"conveyor": {}, "cameras": {"frame_rate_hz": 59.5}})
    station = save(
        "station",
        {
            "controller_url": "fake",
            "settings_file": str(bundle),
            "calibration_pack": str(tmp_path),
        },
    )
    calib = save("cal", {"cw_from_behind_command": "clockwise", "axes_verified": False})
    for k, v in {
        "Controller": Controller,
        "Camera": Cam,
        "imu_window": imu,
        "time": clock,
        "ThreadPoolExecutor": Immediate,
        "read_commands": lambda q: None,
        "verify_idle": lambda *a: None,
    }.items():
        monkeypatch.setattr(lab, k, v)
    monkeypatch.setattr(lab.sys.stdin, "isatty", lambda: True)
    with patch("beanoflight.feeder_experiment.report.report"):
        args = Namespace(
            arm=True,
            stage="pilot",
            station=station,
            calibration=calib,
            output=tmp_path / "runs",
            direction="CW",
            seed=0,
            candidates=[],
            operator="fixture",
            loading="fixture",
            settle=2,
            observe=8,
        )
        if failure == "disconnect":
            with pytest.raises(RuntimeError, match="disconnected"):
                lab.run(args)
        else:
            result = lab.run(args)
            steps = [
                json.loads(line)
                for line in (result / "steps.jsonl").read_text().splitlines()
            ]
            assert len(steps) == 5
            if failure == "commands":
                assert ("vibration/enabled", False) in calls and steps[0]["notes"] == [
                    "GOOD"
                ]
                assert steps[0]["metrics"]["seconds"] == 10
                assert (
                    "interrupted interval" in (result / "operation.jsonl").read_text()
                )
    assert calls[-2:] == [("stop", 0), ("closed", 0)]


def test_three_known_poses_disambiguate_signs():
    from beanoflight.feeder_experiment.sensors import fit_mount

    a = np.radians(32)
    t = np.radians(44)

    def pose(right, up, out):
        axes = np.array(
            [
                right * np.cos(t) + up * np.sin(t),
                -right * np.sin(t) + up * np.cos(t),
                out,
            ]
        ) * [-1, 1, -1]
        return {"mean_sensor_g": axes, "vector_ac_rms_g": 0.01}

    fit = fit_mount(
        pose(0, 1, 0),
        pose(np.sin(a), np.cos(a), 0),
        pose(0, np.cos(a), np.sin(a)),
        32,
        32,
    )
    assert fit["axis_signs"] == [-1, 1, -1] and fit["theta_deg"] == pytest.approx(44)
    with pytest.raises(ValueError):
        fit_mount(*[pose(0, 1, 0)] * 3, 32, 32)


def test_report_from_recorded_intervals(tmp_path):
    from beanoflight.feeder_experiment.report import report

    run = tmp_path / "run"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "run": "fake",
                "loading": "fixture",
                "geometry_sha256": "fixture",
                "calibration": {},
                "stage": "direction",
                "configuration": {"cameras": {}},
                "settle_s": 2,
                "observe_s": 8,
            }
        )
    )
    rows = [
        {
            "direction": "CW",
            "pwm": 28,
            "leg": leg,
            "flags": [],
            "notes": ["GOOD"],
            "imu": {
                "gamma": 0.8,
                "normal_displacement_um": 15,
                "ellipse_coeff": [[1, 0], [0, 0.5]],
            },
            "metrics": {
                "beans_s": 12,
                "seconds": 8,
                "count": 96,
                "rate_sd": 1.5,
                "fano": 0.8,
            },
        }
        for leg in ("up", "down")
    ]
    (run / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    dest = tmp_path / "results"
    report([run], dest)
    result = json.loads((dest / "comparison.json").read_text())
    assert result["candidates"]["gentle_high_rate_by_peak_gamma"]["pwm"] == 28
    for name in ("intervals.csv", "tradeoff-and-trajectory.png", "sweep.png"):
        assert (dest / name).stat().st_size > 100


def test_delay_trace_does_not_turn_a_camera_outage_into_zero_flow(tmp_path):
    import csv

    from beanoflight.feeder_experiment.report import pilot_trace

    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {"run": "pilot", "configuration": {"cameras": {"frame_rate_hz": 10}}}
        )
    )
    (tmp_path / "operation.jsonl").write_text(
        json.dumps({"event": "PWM acknowledged", "ns": 1_000_000_000, "pwm_pct": 25})
    )
    frames = [
        {"host_ns": t, "events": []}
        for t in range(1_000_000_000, 5_000_000_001, 100_000_000)
        if not 2_300_000_000 < t < 2_900_000_000
    ]
    (tmp_path / "camera.jsonl").write_text("\n".join(json.dumps(row) for row in frames))
    pilot_trace(tmp_path, tmp_path)
    with (tmp_path / "delay-pilot.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["forward_count_per_second"] == "0.0"
    assert (
        rows[1]["camera_coverage"] == "frame_gap"
        and rows[1]["forward_count_per_second"] == ""
    )


def test_pilot_does_not_infer_reversal_from_one_direction():
    settings = {
        "pilot_direction_observation": {
            "physical_from_behind": "CCW",
            "electrical_command": "clockwise",
        }
    }
    assert motor_command(settings, "pilot", "CCW") == "clockwise"
    for stage, direction in [("pilot", "CW"), ("direction", "CCW"), ("fine", "CCW")]:
        with pytest.raises(ValueError, match="verify shaft rotation"):
            motor_command(settings, stage, direction)
