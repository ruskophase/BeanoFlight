"""Regulator checks and replay use no hardware."""

import pytest
from beanoflight.feeder_experiment.rms_trial import (
    fresh_window,
    next_duty,
    trailing_sample,
)


def test_incremental_correction_and_deadband():
    assert next_duty(30, 2.81, None)[0] == 30
    assert next_duty(30, 2.4, None)[0] == 30.4
    assert next_duty(30, 3.2, None)[0] == 29.6
    assert next_duty(35, 2.0, None)[0] == 35
    assert next_duty(27, 3.5, None)[0] == 27
    assert next_duty(31, 2.9, 2.2)[0] == 31
    assert next_duty(35, 3, None)[0] < 35
    assert next_duty(35, 3, None, 2.6, (35, 45))[0] == 35
    assert next_duty(45, 2, None, 2.6, (35, 45))[0] == 45
    with pytest.raises(ValueError):
        next_duty(30, float("nan"), None)


def test_control_requires_fresh_drive_and_sensor_evidence():
    w = {
        "quality_flags": ["axes_unverified"],
        "start_ns": 31,
        "end_ns": 60,
        "peak_hz": 93,
        "vector_ac_rms_g": 2.81,
        "enable_high_reads": 0,
        "step_rising_edges": 19,
    }
    assert fresh_window(w, 30, 100)
    for hz in (50, 65.13, 150):
        assert fresh_window(w | {"peak_hz": hz}, 30, 100)
    for hz in (49.9, 150.1):
        with pytest.raises(RuntimeError, match="50–150 Hz"):
            fresh_window(w | {"peak_hz": hz}, 30, 100)
    harmonic = w | {"peak_hz": 260, "quality_flags": ["fundamental_ambiguous"]}
    assert fresh_window(harmonic | {"harmonic_pair_base_hz": 130}, 30, 100)
    with pytest.raises(RuntimeError, match="50–150 Hz"):
        fresh_window(harmonic | {"harmonic_pair_base_hz": 151}, 30, 100)
    assert not fresh_window(w | {"quality_flags": ["unstable_or_broad_peak"]}, 30, 100)
    for bad in (
        {"start_ns": 30},
        {"peak_hz": 0},
        {"quality_flags": ["imu_clipped"]},
        {"vector_ac_rms_g": float("inf")},
        {"enable_high_reads": 1},
    ):
        with pytest.raises(RuntimeError):
            fresh_window(w | bad, 30, 100)
    with pytest.raises(RuntimeError):
        fresh_window(w, 30, 5_000_000_000)


def test_trailing_sample_is_measurement_only_and_must_precede_stop():
    w = {
        "start_ns": 50_000_000,
        "end_ns": 80_000_000,
        "clock_bracket_ns": 10_000_000,
        "vector_ac_rms_g": 2.54,
        "step_pad_rate_sps": 20,
        "raw_file": "last.bin",
        "quality_flags": ["axes_unverified"],
    }
    row = trailing_sample(w, 30_000_000, 100_000_000, 32, 20)
    assert (
        row["rms_g"] == 2.54
        and row["filtered_g"] is None
        and not row["feedback_eligible"]
    )
    assert trailing_sample(w, 36_000_000, 100_000_000, 32, 20) is None
    assert trailing_sample(w, 30_000_000, 94_000_000, 32, 20) is None


def test_requested_target_changes_the_control_direction():
    assert next_duty(31, 2.60, None, 2.60)[0] == 31
    assert next_duty(31, 2.70, None, 2.60)[0] < 31
    assert next_duty(31, 2.70, None)[0] > 31


@pytest.mark.parametrize(
    "duration,carrier,bounds,initial,rms,requested_duty,conveyor_sps",
    [
        (120, 2000, (27, 35), 30, 2.70, None, 20),
        (240, 4000, (35, 45), 35, 2.50, None, 20),
        (240, 4000, (35, 45), 40.6, 2.50, 40.6, 16),
    ],
)
def test_trial_deadline_and_configuration(
    monkeypatch,
    tmp_path,
    duration,
    carrier,
    bounds,
    initial,
    rms,
    requested_duty,
    conveyor_sps,
):
    import json
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from beanoflight.feeder_experiment import rms_trial as lab

    now = 1_000_000_000

    def advance(seconds):
        nonlocal now
        now += round(seconds * 1e9)

    clock = SimpleNamespace(
        monotonic_ns=lambda: now, monotonic=lambda: now / 1e9, sleep=advance
    )
    ctl, cam = MagicMock(), MagicMock()
    ctl.owned, ctl.error, ctl.client_id = True, None, "test"
    ctl.state.return_value = {
        "connection": {"firmware": "0.9.3-feeder3-s3", "connected": True},
        "lease": {"client_id": "test"},
        "logs": [],
        "conveyor": {"speed_sps": conveyor_sps, "enabled": True},
        "vibration_motor": {"enabled": True},
    }
    worker = MagicMock()
    worker.__enter__.return_value = worker

    def submit(fn, *args):
        start = now + 100_000_000
        end = start + 950_000_000
        sample = {
            "start_ns": start,
            "end_ns": end,
            "clock_bracket_ns": 1_000_000,
            "quality_flags": [],
            "step_rising_edges": 19,
            "enable_high_reads": 0,
            "raw_file": "fake.bin",
            "vector_ac_rms_g": rms,
            "peak_hz": 92,
            "step_pad_rate_sps": 20,
        }
        return SimpleNamespace(
            done=lambda: now >= end + 1_000_000_000,
            result=lambda: sample,
            exception=lambda: None,
            cancelled=lambda: False,
        )

    worker.submit.side_effect = submit
    cam.measure.side_effect = lambda a, b: {"seconds": (b - a) / 1e9}
    monkeypatch.setattr(lab, "verify_idle", lambda *_: None)
    monkeypatch.setattr(lab, "read_commands", lambda *_: None)
    monkeypatch.setattr(lab.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(lab, "time", clock)
    monkeypatch.setattr(lab, "Controller", lambda *_: ctl)
    monkeypatch.setattr(lab, "Camera", lambda *_: cam)
    monkeypatch.setattr(lab, "ThreadPoolExecutor", lambda **kw: worker)
    monkeypatch.setattr(
        lab,
        "imu_window",
        lambda *_: {
            "vector_ac_rms_g": 0.01,
            "step_rising_edges": 0,
            "enable_high_reads": 1000,
            "quality_flags": [],
        },
    )

    def write(name, obj):
        path = tmp_path / name
        path.write_text(json.dumps(obj))
        return path

    config = write("settings", {"conveyor": {}})
    args = SimpleNamespace(
        arm=True,
        duration=duration,
        initial_pwm=requested_duty,
        conveyor_sps=conveyor_sps,
        carrier_hz=carrier,
        pwm_range=bounds,
        target_g=2.6,
        output=tmp_path,
        station=write(
            "station", {"controller_url": "fixture", "settings_file": str(config)}
        ),
        calibration=write(
            "cal", {"cw_from_behind_command": "anticlockwise", "line_y_px": 544}
        ),
    )
    path = lab.run_rms(args)
    meta = json.loads((path / "manifest.json").read_text())
    result = json.loads((path / "result.json").read_text())
    assert meta["duration_s"] == result["camera"]["seconds"] == duration
    assert meta["target_g"] == 2.6 and cam.duration == duration + 60
    assert meta["pwm_bounds"] == list(bounds) and meta["initial_pwm"] == initial
    assert (
        meta["starting_conveyor_sps"]
        == ctl.configure.call_args.args[0]["conveyor"]["speed_steps_per_second"]
        == conveyor_sps
    )
    vibration = ctl.configure.call_args.args[0]["vibration_motor"]
    assert vibration == {
        "frequency_hz": carrier,
        "direction": "clockwise",
        "duty_percent": initial,
    }
    updates = [call.args[1] for call in ctl.set_vibration.call_args_list]
    assert all(call.args[0] == vibration for call in ctl.set_vibration.call_args_list)
    assert all(bounds[0] <= value <= bounds[1] for value in updates)
    assert updates[-1] == (bounds[0] if rms > 2.6 else bounds[1])
    assert result["final_20s_camera"]["seconds"] == 20
    assert 0 <= now - result["end_ns"] < 40_000_000
    ctl.api.assert_called_once_with("stop")
    ctl.close.assert_called_once()


def test_stable_harmonic_pair_and_competing_frequencies():
    import numpy as np
    from beanoflight.feeder_experiment.vibration import signature

    rate, size = 1600, 1536
    t = np.arange(size) / rate
    second_half = np.arange(size) >= size // 2

    def measure(second_frequency, reverse_strength):
        a = np.sin(2 * np.pi * 90 * t) * np.where(second_half, 0.8, 1.0)
        b = np.sin(2 * np.pi * second_frequency * t) * np.where(
            second_half, reverse_strength, 0.8
        )
        x = np.column_stack([a, b, 0 * t])
        return signature(x, None, rate, None)

    pair = measure(180, 1.05)
    assert pair["harmonic_pair_base_hz"] == pytest.approx(90, abs=1.5)
    for mismatch in (measure(136, 1.05), measure(180, 7)):
        assert mismatch.get("harmonic_pair_base_hz") is None
    only_high = signature(
        np.column_stack([np.sin(2 * np.pi * 180 * t), 0 * t, 0 * t]), None, rate, None
    )
    assert only_high.get("harmonic_pair_base_hz") is None
