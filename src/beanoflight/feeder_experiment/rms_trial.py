"""Attended, finite CCW pilot using the tray's gravity-removed vector RMS."""

import json
import queue
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .regulation import (
    BAND_G,
    INITIAL_PWM,
    MAX_SAMPLE_AGE_S,
    STOP_RMS_G,
    fresh_window,
    next_duty,
)
from .run import Controller, motor_command, read_commands, verify_idle
from .sensors import Camera, imu_window


def trailing_sample(w, issued_ns, end_ns, duty, speed):
    # The final FIFO transfer can finish after STOP. Only attribute samples
    # whose entire capture, including clock uncertainty, preceded the deadline.
    margin = w["clock_bracket_ns"] // 2 + 10_000_000
    if not issued_ns <= w["start_ns"] - margin < w["end_ns"] + margin <= end_ns:
        return None
    return {
        "start_ns": w["start_ns"],
        "end_ns": w["end_ns"],
        "pwm": duty,
        "rms_g": w["vector_ac_rms_g"],
        "filtered_g": None,
        "frequency_hz": w.get("peak_hz"),
        "step_pad_sps": w["step_pad_rate_sps"],
        "conveyor_target_sps": speed,
        "raw_file": w["raw_file"],
        "evidence_flags": w["quality_flags"],
        "feedback_eligible": False,
        "returned_after_stop": True,
    }


def run_rms(a):
    if not a.arm or not sys.stdin.isatty():
        raise ValueError("rms-trial requires --arm and an attended terminal")
    if a.duration < 20:
        raise ValueError(
            "RMS trials need at least 20 seconds for the final comparison window"
        )
    if not 0 < a.target_g < STOP_RMS_G:
        raise ValueError(f"target RMS must be positive and below {STOP_RMS_G:g} g")
    lower, upper = a.pwm_range
    if not 0 < lower <= upper <= 100 or any(round(v, 1) != v for v in (lower, upper)):
        raise ValueError(
            "running PWM bounds must be ordered, positive percentages in 0.1% increments"
        )
    if not 1 <= a.carrier_hz <= 19531:
        raise ValueError("the S3 supports a vibration carrier of 1–19531 Hz")
    initial_pwm = (
        a.initial_pwm
        if a.initial_pwm is not None
        else max(lower, min(upper, INITIAL_PWM))
    )
    if not lower <= initial_pwm <= upper or round(initial_pwm, 1) != initial_pwm:
        raise ValueError(
            "starting PWM must be within the running limits in 0.1% increments"
        )
    if not 10 <= a.conveyor_sps <= 5000:
        raise ValueError("initial conveyor speed must be 10–5000 steps/s")
    cfg = json.loads(a.station.read_text())
    cal = json.loads(a.calibration.read_text())
    electrical = motor_command(cal, "pilot", "CCW")
    key = str(uuid.uuid4())
    p = a.output / key
    p.mkdir(parents=True)
    ctl = Controller(cfg["controller_url"], key)
    b = json.loads(Path(cfg["settings_file"]).read_text())
    vib = {
        "direction": electrical,
        "duty_percent": initial_pwm,
        "frequency_hz": a.carrier_hz,
    }
    b["vibration_motor"] = vib
    b["conveyor"].update(direction="forward", speed_steps_per_second=a.conveyor_sps)
    cam = Camera(cfg, b, p, cal["line_y_px"])
    cam.duration = a.duration + 60
    manifest = {
        "run": key,
        "direction_from_behind": "CCW",
        "electrical_command": electrical,
        "target_g": a.target_g,
        "deadband_g": BAND_G,
        "pwm_bounds": [lower, upper],
        "duration_s": a.duration,
        "initial_pwm": initial_pwm,
        "configuration": b,
        "calibration": cal,
        "filter_new_sample_weight": 0.6,
        "gain_percentage_points_per_g": 2.0,
        "max_change_per_window": 0.4,
        "max_sample_age_s": MAX_SAMPLE_AGE_S,
        "metric": "root sum square of mean-removed per-axis RMS in g",
        "starting_conveyor_sps": a.conveyor_sps,
    }
    (p / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print("Run directory", p, flush=True)
    commands = queue.Queue()
    threading.Thread(target=read_commands, args=(commands,), daemon=True).start()

    def check_operator():
        while not commands.empty():
            if commands.get_nowait().lower().strip().startswith(("abort", "stop")):
                raise InterruptedError("operator stop or terminal disconnected")

    def knob_events(state):
        return Counter(
            (row["time"], row["message"])
            for row in state["logs"]
            if row["level"] == "rx" and row["message"].startswith("KNOB ")
        )

    samples = []
    duty, filtered = initial_pwm, None
    verify_idle(ctl, cfg)
    if ctl.state()["connection"]["firmware"] != "0.9.3-feeder3-s3":
        raise RuntimeError("the encoder-capable S3 firmware is required")
    with (
        (p / "operation.jsonl").open("x", buffering=1) as journal,
        ThreadPoolExecutor(max_workers=1) as worker,
    ):

        def event(kind, **values):
            row = dict(
                utc=datetime.now(timezone.utc).isoformat(),
                ns=time.monotonic_ns(),
                event=kind,
                **values,
            )
            journal.write(json.dumps(row) + "\n")
            print(kind, values, flush=True)

        try:
            ctl.acquire()
            base = imu_window(ctl, p, "stationary", None)
            if (
                not 0 <= base["vector_ac_rms_g"] < 0.1
                or base["step_rising_edges"]
                or not base["enable_high_reads"]
                or {"imu_clipped", "imu_timing"}.intersection(base["quality_flags"])
            ):
                raise RuntimeError("stationary sensor or conveyor check failed")
            event("Stationary", rms_g=base["vector_ac_rms_g"])
            ctl.configure(b)
            ctl.verify_configuration(b)
            cam.start()
            seen = knob_events(ctl.state())
            check_operator()
            ctl.last_progress = time.monotonic()
            ctl.watch_progress = True
            event(
                "PWM change request", reason="start", pwm=duty, carrier_hz=a.carrier_hz
            )
            ctl.feed(True)
            start = issued = time.monotonic_ns()
            end = start + a.duration * 10**9
            event(
                "Feed acknowledged",
                pwm=duty,
                conveyor_sps=a.conveyor_sps,
                start_ns=start,
            )
            future = None
            last_poll = 0
            last_sample = start
            speed = a.conveyor_sps
            ambiguous_windows = 0
            while (now := time.monotonic_ns()) < end:
                cam.check()
                if ctl.error:
                    raise RuntimeError(ctl.error)
                ctl.last_progress = time.monotonic()
                check_operator()
                if now - last_poll >= 500_000_000:
                    snapshot = ctl.state()
                    recent = knob_events(snapshot)
                    for source_utc, message in (recent - seen).elements():
                        event("Encoder detent", source_utc=source_utc, message=message)
                    seen |= recent
                    if (
                        not snapshot["connection"]["connected"]
                        or snapshot["lease"]["client_id"] != ctl.client_id
                    ):
                        raise RuntimeError("lost controller or lease")
                    if (
                        not snapshot["conveyor"]["enabled"]
                        or not snapshot["vibration_motor"]["enabled"]
                    ):
                        raise RuntimeError("drive disabled")
                    if speed != snapshot["conveyor"]["speed_sps"]:
                        speed = snapshot["conveyor"]["speed_sps"]
                        event("Conveyor target observed", steps_s=speed)
                    last_poll = now
                if future is not None and future.done():
                    w = future.result()
                    future = None
                    stable = fresh_window(w, issued, time.monotonic_ns())
                    if stable:
                        ambiguous_windows = 0
                        proposed, filtered = next_duty(
                            duty,
                            w["vector_ac_rms_g"],
                            filtered,
                            a.target_g,
                            (lower, upper),
                        )
                    else:
                        ambiguous_windows += 1
                        if ambiguous_windows >= 3:
                            raise RuntimeError(
                                "three consecutive ambiguous mechanical spectra"
                            )
                        proposed = duty
                    samples.append(
                        {
                            "start_ns": w["start_ns"],
                            "end_ns": w["end_ns"],
                            "pwm": duty,
                            "rms_g": w["vector_ac_rms_g"],
                            "filtered_g": filtered,
                            "frequency_hz": w["peak_hz"],
                            "harmonic_pair_base_hz": w.get("harmonic_pair_base_hz"),
                            "evidence_flags": w["quality_flags"],
                            "feedback_eligible": stable,
                            "step_pad_sps": w["step_pad_rate_sps"],
                            "conveyor_target_sps": speed,
                            "raw_file": w["raw_file"],
                        }
                    )
                    event("RMS", **samples[-1])
                    last_sample = time.monotonic_ns()
                    if proposed != duty and end - last_sample > 2_000_000_000:
                        event("PWM change request", reason="feedback", pwm=proposed)
                        ctl.set_vibration(vib, proposed)
                        issued = time.monotonic_ns()
                        duty = proposed
                        event("PWM acknowledged", pwm=duty)
                if now - last_sample > 8e9:
                    raise RuntimeError(
                        "accelerometer stopped providing fresh measurements"
                    )
                if (
                    future is None
                    and now - start >= 2.5e9
                    and now - issued >= 800_000_000
                    and end - now > 2.5e9
                ):
                    future = worker.submit(
                        imu_window, ctl, p, f"window-{len(samples):02d}", None
                    )
                time.sleep(0.03)
        except BaseException as exc:
            event("Interrupted", error=repr(exc))
            raise
        finally:
            if ctl.owned:
                try:
                    try:
                        event("Stop requested", reason="trial exit")
                    finally:
                        ctl.api("stop")
                    event("Stop acknowledged", pwm=0, conveyor_sps=0)
                finally:
                    ctl.watch_progress = False
                    try:
                        worker.shutdown(wait=True, cancel_futures=True)
                    finally:
                        try:
                            ctl.close()
                        finally:
                            cam.close()
    if future is not None and not future.cancelled() and future.exception() is None:
        tail = trailing_sample(future.result(), issued, end, duty, speed)
        if tail is not None:
            samples.append(tail)
    m = cam.measure(start, end)
    result = {
        "run": key,
        "start_ns": start,
        "end_ns": end,
        "samples": samples,
        "camera": m,
        "final_20s_camera": cam.measure(end - 20_000_000_000, end),
    }
    (p / "result.json").write_text(json.dumps(result, indent=2))
    return p
