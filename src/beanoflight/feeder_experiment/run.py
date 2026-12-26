"""Supervised experiment conductor. One physical direction per invocation."""

import hashlib
import json
import math
import queue
import random
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from ..machine_jobs.controller import Controller as StationController
from .sensors import Camera, imu_window


class Controller(StationController):
    """Use the standard lease and watchdog, with STOPALL scoped to this S3."""

    def api(self, path, **data):
        return super().api("feeder-experiment/stop" if path == "stop" else path, **data)


def schedule(stage, candidates=(), seed=0):
    if stage == "pilot":
        duties = candidates or (25, 30, 25, 30, 25)
        if any(not 20 <= p <= 40 or not (float(p) * 10).is_integer() for p in duties):
            raise ValueError("pilot duty must be 20–40% in increments of 0.1%")
        return [("pilot", p) for p in duties]
    if stage == "repeat":
        if len(set(candidates)) < 2 or any(not 20 <= p <= 40 for p in candidates):
            raise ValueError(
                "give at least two different candidates in the 20–40% range"
            )
        rng = random.Random(seed)
        steps = []
        for i in range(3):
            block = list(dict.fromkeys(candidates))
            rng.shuffle(block)
            steps.extend((f"repeat-{i + 1}", p) for p in block)
        return steps
    unit = 1 if stage == "direction" else 0.5
    up = [20 + k * unit for k in range(round(20 / unit) + 1)]
    return [("up", p) for p in up] + [("down", p) for p in reversed(up[:-1])]


def calibration_for_run(settings, baseline):
    if not settings.get("axes_verified"):
        return None
    signs = np.asarray(settings["axis_signs"])
    if signs.shape != (3,) or not np.isin(signs, [-1, 1]).all() or signs.prod() != 1:
        raise ValueError("invalid signed sensor orientation")
    rest = np.asarray(baseline["mean_sensor_g"]) * signs
    if (
        not 0.85 <= np.linalg.norm(rest) <= 1.15
        or abs(rest[2]) > 0.15
        or baseline["vector_ac_rms_g"] > 0.10
    ):
        raise ValueError("stationary gravity/side-plane check failed")
    angle = math.degrees(math.atan2(rest[0], rest[1]))
    if not math.isfinite(settings["floor_deg"]) or abs(settings["floor_deg"]) >= 80:
        raise ValueError("invalid measured floor angle")
    override = settings.get("theta_deg")
    if override is not None and (
        not math.isfinite(override) or abs((override - angle + 180) % 360 - 180) > 10
    ):
        raise ValueError("configured sensor angle disagrees with stationary gravity")
    return {
        "axis_signs": signs.tolist(),
        "theta_deg": angle if override is None else override,
        "gravity_theta_deg": angle,
        "floor_deg": settings["floor_deg"],
    }


def verify_idle(controller, config):
    db = Path(config["data_root"]) / "journal.sqlite"
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        if conn.execute(
            "select 1 from jobs where state not in ('completed','failed','aborted','cancelled') limit 1"
        ).fetchone():
            raise RuntimeError("a station job is active")
    s = controller.state()
    if (
        s["lease"]["active"]
        or not s["connection"]["connected"]
        or any(
            s[k]["enabled"]
            for k in ("conveyor", "vibration_motor", "high_speed", "triggers", "strobe")
        )
        or s["valves"]["busy"]
        or s["valves"]["testing"]
        or any(s["valves"]["gate_states"].values())
    ):
        raise RuntimeError("station is disconnected, reserved or active")


def read_commands(commands):
    for line in sys.stdin:
        commands.put(line.strip())
    commands.put("abort terminal disconnected")


def motor_command(settings, stage, direction):
    reverse = {"clockwise": "anticlockwise", "anticlockwise": "clockwise"}
    cw = settings.get("cw_from_behind_command")
    if cw in reverse:
        return cw if direction == "CW" else reverse[cw]
    if stage == "pilot":
        observed = settings.get("pilot_direction_observation") or {}
        command = observed.get("electrical_command")
        if observed.get("physical_from_behind") == direction and command in reverse:
            return command
    raise ValueError("verify shaft rotation as seen from behind first")


def run(a):
    if not a.arm or not sys.stdin.isatty():
        raise ValueError("live experiment requires --arm and an attended terminal")
    if not (
        math.isfinite(a.settle)
        and math.isfinite(a.observe)
        and 0 <= a.settle <= 90
        and 5 <= a.observe <= 120
    ):
        raise ValueError("invalid dwell times")
    config = json.loads(a.station.read_text())
    settings = json.loads(a.calibration.read_text())
    command = motor_command(settings, a.stage, a.direction)
    calibrated = settings.get("delay_upper_s")
    if a.stage != "pilot" and (
        not settings.get("axes_verified")
        or not settings.get("camera_count_validated")
        or not isinstance(calibrated, (int, float))
        or not math.isfinite(calibrated)
        or not 0 <= calibrated <= 90
    ):
        raise ValueError(
            "complete the axes, count audit and delay pilot before comparing settings"
        )
    if (
        a.stage in ("fine", "repeat")
        and settings.get("operator_chosen_direction") != a.direction
    ):
        raise ValueError("record the operator-approved direction for this comparison")
    settle = max(a.settle, calibrated or 0.0)
    observe = max(a.observe, 30) if a.stage == "repeat" else a.observe
    sched = schedule(a.stage, a.candidates, a.seed)
    key = str(uuid.uuid4())
    directory = a.output / key
    directory.mkdir(parents=True, exist_ok=False)
    bundle = json.loads(Path(config["settings_file"]).read_text())
    vs = {"frequency_hz": 2000, "duty_percent": sched[0][1], "direction": command}
    bundle["vibration_motor"] = vs
    bundle["conveyor"]["speed_steps_per_second"] = 20
    bundle["conveyor"]["direction"] = "forward"
    controller = Controller(config["controller_url"], key)
    camera = Camera(config, bundle, directory, settings.get("line_y_px", 544))
    camera.duration = math.ceil((settle + observe + 3) * len(sched)) + 600
    commands = queue.Queue()
    workers = ThreadPoolExecutor(max_workers=1)

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    root = Path(__file__).resolve().parents[3]
    repo_head = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "HEAD"], text=True
    ).strip()
    manifest = {
        "run": key,
        "stage": a.stage,
        "operator": a.operator,
        "loading": a.loading,
        "direction": a.direction,
        "source_head": repo_head,
        "software": {p.name: digest(p) for p in Path(__file__).parent.glob("*.py")},
        "source_settings_sha256": digest(Path(config["settings_file"])),
        "configuration": bundle,
        "geometry_sha256": digest(
            Path(config["calibration_pack"]) / "geometry/homography.json"
        ),
        "calibration": settings,
        "seed": a.seed,
        "schedule": sched,
        "settle_s": settle,
        "observe_s": observe,
        "utc": datetime.now(timezone.utc).isoformat(),
        "clock": "Jetson CLOCK_MONOTONIC",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2))
    with (
        (directory / "operation.jsonl").open("x", buffering=1) as ops,
        (directory / "steps.jsonl").open("x", buffering=1) as steps,
    ):

        def log(event, display=False, **data):
            rec = dict(
                utc=datetime.now(timezone.utc).isoformat(),
                ns=time.monotonic_ns(),
                event=event,
                **data,
            )
            ops.write(json.dumps(rec) + "\n")
            if display:
                print(
                    f"{rec['utc']} | {event} | "
                    + " | ".join(f"{k}={v}" for k, v in data.items()),
                    flush=True,
                )

        def off(reason):
            try:
                log(
                    "PWM CHANGE REQUEST",
                    True,
                    dir=a.direction,
                    pwm_pct=0,
                    reason=reason,
                )
            finally:
                controller.api("stop")
            log(
                "STOP acknowledged",
                True,
                dir=a.direction,
                pwm_pct=0,
                conveyor_sps=0,
                reason=reason,
            )

        def stop_feed(reason):
            log("PWM CHANGE REQUEST", True, dir=a.direction, pwm_pct=0, reason=reason)
            controller.api("vibration/enabled", enabled=False)
            controller.api("conveyor/enabled", enabled=False)
            log("feed off acknowledged", True, reason=reason)

        def health():
            camera.check()
            if controller.error:
                raise RuntimeError(controller.error)
            controller.last_progress = time.monotonic()
            if time.monotonic() - started > camera.duration - 20:
                raise TimeoutError("experiment time limit")

        def probe(command):
            return controller.api("feeder-experiment/probe", command=command)["reply"]

        started = time.monotonic()
        try:
            verify_idle(controller, config)
            controller.acquire()
            base = imu_window(controller, directory, "stationary", None)
            if base["step_rising_edges"] or not base["enable_high_reads"]:
                raise RuntimeError("conveyor output was active during stationary check")
            if base["vector_ac_rms_g"] > 0.10 or any(
                k in base["quality_flags"] for k in ("imu_clipped", "imu_timing")
            ):
                raise RuntimeError("stationary J9 check failed")
            cal = calibration_for_run(settings, base)
            manifest.update(
                measured_calibration=cal, controller_device=controller.state()["device"]
            )
            (directory / "manifest.json").write_text(json.dumps(manifest, indent=2))
            log(
                "STATIONARY",
                True,
                mean_xyz_g=base["mean_sensor_g"],
                rms_g=base["vector_ac_rms_g"],
                axes=cal,
            )
            log(
                "PWM CONFIGURE disabled",
                True,
                pwm_pct=vs["duty_percent"],
                dir=a.direction,
                carrier_hz=2000,
            )
            controller.configure(bundle)
            controller.verify_configuration(bundle)
            camera.start()
            threading.Thread(
                target=read_commands, args=(commands,), daemon=True
            ).start()
            print(
                "Commands: pause, resume, hold, extend N, GOOD, EXCELLENT, POOR, EXCESSIVE, STARVED, ACCUMULATING, candidate, note TEXT, abort.",
                flush=True,
            )
            controller.last_progress = time.monotonic()
            controller.watch_progress = True
            feed_on = False
            for i, (leg, duty) in enumerate(sched):
                attempt = 0
                while True:
                    health()
                    if not commands.empty():
                        pending = commands.get_nowait()
                        if pending.startswith("abort"):
                            raise InterruptedError(pending)
                        commands.put(pending)
                    attempt += 1
                    why = "automatic" if attempt == 1 else "operator resume"
                    log(
                        "PWM CHANGE REQUEST",
                        True,
                        dir=a.direction,
                        pwm_pct=duty,
                        carrier_hz=2000,
                        conveyor_sps=20,
                        reason=why,
                    )
                    controller.set_vibration(vs, duty)
                    if not feed_on:
                        controller.feed(True)
                        feed_on = True
                    ack = time.monotonic_ns()
                    log(
                        "PWM acknowledged",
                        True,
                        dir=a.direction,
                        pwm_pct=duty,
                        command_ack_ns=ack,
                    )
                    start = ack + round(settle * 1e9)
                    end = start + round(observe * 1e9)
                    if a.stage == "pilot":
                        camera.request_images(i, attempt)
                    held = paused = False
                    flags = []
                    notes = []
                    imu = None
                    future = None
                    submit_ns = 0
                    windows = []
                    last_print = last_probe = 0
                    while True:
                        health()
                        now = time.monotonic_ns()
                        metric = (
                            camera.measure(start, min(now, end) if not held else now)
                            if now > start
                            else None
                        )
                        if future and future.done():
                            imu = future.result()
                            windows.append(imu)
                            future = None
                        if time.monotonic() - last_print >= 1:
                            compact = {
                                k: round(imu[k], 3)
                                for k in (
                                    "vector_ac_rms_g",
                                    "peak_hz",
                                    "forward_rms_g",
                                    "normal_rms_g",
                                    "phase_normal_minus_forward_deg",
                                    "gamma",
                                )
                                if imu and imu.get(k) is not None
                            }
                            print(
                                f"{a.direction} | PWM={duty:g}% | "
                                + (
                                    f"Beans={metric['count']} | Rate={metric['beans_s']:.2f}/s"
                                    if metric
                                    else "settling"
                                )
                                + (" | " + str(compact) if imu else " | IMU pending"),
                                flush=True,
                            )
                            last_print = time.monotonic()
                        if time.monotonic() - last_probe >= 1.5:
                            conv = probe("conveyor").split()
                            vib = probe("vibration").split()
                            c = dict(zip(conv[1::2], conv[2::2]))
                            v = dict(zip(vib[1::2], vib[2::2]))
                            log("controller readback", step=i, conveyor=c, vibration=v)
                            if (
                                c["SPEED_SPS"] != "20"
                                or c["DIR"] != "FORWARD"
                                or c["ENABLED"] != "1"
                                or v["ENABLED"] != "1"
                                or v["DIR"].lower() != command
                                or v["FREQ_HZ"] != "2000"
                                or float(v["DUTY_PCT"]) != duty
                            ):
                                raise RuntimeError("feed readback changed")
                            if now >= start and (
                                c["CURRENT_SPS"] != "20" or c["DRIVER_ENABLED"] != "1"
                            ):
                                flags.append("belt_speed_interruption")
                            last_probe = time.monotonic()
                        while not commands.empty():
                            cmd = commands.get_nowait()
                            verb, _, arg = cmd.partition(" ")
                            verb = verb.lower()
                            if verb == "abort":
                                raise InterruptedError(cmd)
                            if verb == "pause":
                                stop_feed("operator pause")
                                feed_on = False
                                paused = True
                                log(
                                    "interrupted interval",
                                    step=i,
                                    attempt=attempt,
                                    start_ns=start,
                                    metrics=metric,
                                )
                                break
                            if verb == "hold":
                                held = True
                            elif verb == "resume" and held:
                                held = False
                                end = max(end, now)
                            elif verb == "extend":
                                try:
                                    extra = float(arg)
                                    if not 0 < extra <= 120:
                                        raise ValueError
                                    end += round(extra * 1e9)
                                except ValueError:
                                    print(
                                        "Use extend N, with 0 < N <= 120 seconds.",
                                        flush=True,
                                    )
                            elif verb in (
                                "good",
                                "excellent",
                                "poor",
                                "excessive",
                                "candidate",
                                "starved",
                                "accumulating",
                                "note",
                            ):
                                notes.append(cmd)
                            else:
                                print("Unknown or inapplicable command.", flush=True)
                                continue
                            log(
                                "operator",
                                True,
                                command=cmd,
                                step=i,
                                attempt=attempt,
                                leg=leg,
                                direction=a.direction,
                                pwm_pct=duty,
                                metrics=metric,
                                imu_file=imu and imu["raw_file"],
                            )
                        if paused:
                            break
                        if (
                            now >= start
                            and future is None
                            and (not windows or held or now + 2.5e9 < end)
                        ):
                            submit_ns = now
                            future = workers.submit(
                                imu_window,
                                controller,
                                directory,
                                f"step-{i:03d}-{attempt}-{len(windows)}",
                                cal,
                            )
                        if (
                            now >= end
                            and not held
                            and windows
                            and future is None
                            and camera.frames[-1] >= end
                        ):
                            break
                        if now > max(end, submit_ns) + 15e9 and not held:
                            raise TimeoutError("unfinished observation")
                        time.sleep(0.05)
                    if paused:
                        while True:
                            health()
                            try:
                                cmd = commands.get(timeout=0.15).strip().lower()
                            except queue.Empty:
                                continue
                            if cmd.startswith("abort"):
                                raise InterruptedError(cmd)
                            if cmd == "resume":
                                break
                        if future:
                            future.result(timeout=8)
                        continue
                    metric = camera.measure(start, end)
                    for w in windows:
                        uncertainty = w["clock_bracket_ns"] // 2 + 10_000_000
                        if (
                            w["start_ns"] - uncertainty < start
                            or w["end_ns"] + uncertainty > end
                        ):
                            flags.append("imu_outside_window")
                        span_s = (w["end_ns"] - w["start_ns"]) / 1e9
                        if (
                            w["enable_high_reads"]
                            or w["maximum_pad_poll_us"] > 12000
                            or abs(w["step_rising_edges"] - 20 * span_s) > 1.2
                        ):
                            flags.append("conveyor_pad_readback")
                        flags.extend(w["quality_flags"])
                    imu = dict(
                        sorted(windows, key=lambda w: w["vector_ac_rms_g"])[
                            len(windows) // 2
                        ]
                    )
                    imu["window_files"] = [w["raw_file"] for w in windows]
                    imu["peak_gamma_windows"] = max(
                        (w["gamma"] for w in windows if "gamma" in w), default=None
                    )
                    imu["peak_normal_displacement_um_windows"] = max(
                        (
                            w["normal_displacement_um"]
                            for w in windows
                            if "normal_displacement_um" in w
                        ),
                        default=None,
                    )
                    flags += metric["quality_flags"]
                    flags.extend(
                        n.lower()
                        for n in notes
                        if n.lower() in ("poor", "excessive", "starved", "accumulating")
                    )
                    record = {
                        "step": i,
                        "leg": leg,
                        "pwm": duty,
                        "direction": a.direction,
                        "start_ns": start,
                        "end_ns": end,
                        "notes": notes,
                        "metrics": metric,
                        "imu": imu,
                        "flags": sorted(set(flags)),
                    }
                    if a.stage == "pilot":
                        record["ack_ns"] = ack
                        record["full_dwell_metrics"] = camera.measure(ack, end)
                    steps.write(json.dumps(record) + "\n")
                    log(
                        "STEP COMPLETE",
                        True,
                        step=i,
                        dir=a.direction,
                        pwm_pct=duty,
                        beans=metric["count"],
                        seconds=metric["seconds"],
                        beans_s=round(metric["beans_s"], 3),
                        imu={
                            k: imu.get(k)
                            for k in (
                                "peak_hz",
                                "forward_rms_g",
                                "normal_rms_g",
                                "phase_normal_minus_forward_deg",
                                "gamma",
                            )
                        },
                        quality=record["flags"] or "eligible",
                    )
                    break
        except (Exception, KeyboardInterrupt) as exc:
            log("experiment interrupted", error=repr(exc))
            raise
        finally:
            try:
                if controller.owned:
                    off("end or interruption")
            finally:
                controller.watch_progress = False
                try:
                    controller.close()
                finally:
                    camera.close()
                    workers.shutdown(wait=True, cancel_futures=True)
    from .report import report

    report([directory], directory / "report")
    return directory
