"""Finite, isolated optical timing points. Host scheduling controls only the gaps between bursts."""

import json
import math
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
from optics import Settings, crop_edges
from sources import CAMERAS, IMX296_SWEEP_MAX_FPS, RawSource
from sweep import prepare, reduce_exposures


LEGACY_LIMITS = {"max_camera_hz": 45, "max_lamp_hz": 45, "duty_permille": 9}


def station_limits(status, rig):
    reported = status.get("scope_limits", LEGACY_LIMITS)
    if not isinstance(reported, dict) or any(
        type(reported.get(k)) is not int or not lo <= reported[k] <= hi
        for k, lo, hi in (
            ("max_camera_hz", 20, 500),
            ("max_lamp_hz", 20, 500),
            ("duty_permille", 1, 100),
        )
    ):
        raise ValueError("Invalid optical timing limits from controller")
    mult = reported.get("max_lamp_multiplier", 1)
    if type(mult) is not int or not 1 <= mult <= 8:
        raise ValueError("Invalid lamp multiplier limit from controller")
    return {**reported, "pair_max_fps": rig.max_fps if rig else IMX296_SWEEP_MAX_FPS}


def plan(body, limits=None):
    if body.get("camera_mode", "isolated") not in ("isolated", "persistent"):
        raise ValueError("Unknown sweep camera mode")
    hz = body.get("hz", 45)
    pulse = body.get("pulse", 200)
    exposure = body.get("exposure", 500)
    tail = body.get("tail_us", 100)
    if (
        type(hz) not in (int, float)
        or not 20 <= hz <= 500
        or type(pulse) is not int
        or not 1 <= pulse <= 200
        or type(exposure) not in (float, int)
        or not 30 <= exposure <= 2000
        or type(tail) is not int
        or not 0 <= tail <= 2000
    ):
        raise ValueError(
            "Require 20–500 Hz, 1–200 µs illumination, 30–2000 µs exposure and 0–2000 µs tail allowance"
        )
    limits = limits or station_limits({}, None)
    ceiling = min(limits["pair_max_fps"], limits["max_camera_hz"])
    if hz > ceiling:
        raise ValueError(
            f"Camera pair and connected controller support up to {ceiling:g} fps per burst"
        )
    lit = body.get("purpose") != "camera_only"
    sweep = body.get("sweep", {})
    mult = sweep.get("lamp_multiplier", 1) if isinstance(sweep, dict) else None
    if type(mult) is not int or not 1 <= mult <= limits.get("max_lamp_multiplier", 1):
        raise ValueError("Lamp multiplier exceeds the connected controller capability")
    if not lit and mult != 1:
        raise ValueError("Choose 1× for camera-only sweeps with the lamp disabled")
    slot = math.ceil(1_000_000 / (hz * mult))
    period = slot * mult
    if lit:
        if hz * mult > limits["max_lamp_hz"]:
            raise ValueError(
                f"{hz:g} fps × {mult} requests {hz * mult:g} Hz illumination. "
                f"The S3 lamp limit is {limits['max_lamp_hz']} Hz at any pulse width."
            )
        if pulse * 1000 > slot * limits["duty_permille"]:
            raise ValueError(
                f"At {hz * mult:g} Hz the {limits['duty_permille'] / 10:g}% duty limit "
                f"allows a CH1 pulse up to {slot * limits['duty_permille'] // 1000} µs."
            )
    geometry = {
        k: body[k]
        for k in ("rows", "cols", "roi", "shutter_extra", "shutter_delay")
        if k in body
    }
    s = Settings.parse(
        dict(hz=hz, pulse=pulse, exposure=exposure, jitter=0, **geometry)
    )
    p, times, duration = prepare(s, sweep, tail_end_us=pulse + tail)
    frames, repeats = p["frames"], p["repeats"]
    cycles = frames + 1  # discard a real settling pair at every stream start
    if cycles * mult > 16 or (len(times) * mult + 1) * repeats * cycles > 2700:
        raise ValueError(
            f"At {mult}× use at most {16 // mult - 1} frames per point. "
            "Allow 16 slots per burst and 2700 per sweep including baseline and settling."
        )
    low = round(s.exposure - s.shutter_extra)
    starts = np.rint(
        times - (duration if p["method"] == "end" else 0) - s.shutter_delay
    )
    lamp_width = 0 if body.get("purpose") == "camera_only" else pulse
    if (
        16 + max(0, starts.max()) + low >= period
        or 16 + max(0, -starts.min()) + lamp_width >= slot
    ):
        raise ValueError("Scheduled trigger or CH1 edge crosses the burst period")
    return s, p, times, duration, period


class OpticalLease:
    def __init__(self, url, cancel):
        self.url = url.rstrip("/") + "/api/"
        self.client = "scope-" + secrets.token_hex(16)
        self.session = secrets.randbelow(0xFFFFFFFE) + 1
        self.cancel = cancel
        self.finished = threading.Event()
        self.error = None
        self.released = False

    def api(self, path, body=None):
        data = (
            None
            if body is None
            else json.dumps({"client_id": self.client, **body}).encode()
        )
        try:
            with urlopen(
                Request(self.url + path, data, {"Content-Type": "application/json"}),
                timeout=2,
            ) as response:
                return json.load(response)
        except HTTPError as exc:
            raise ValueError(
                f"Controller {path}: {exc.read(500).decode(errors='replace')}"
            ) from exc

    def check(self):
        if self.error:
            raise RuntimeError(f"Controller heartbeat lost: {self.error}")
        if self.cancel():
            raise InterruptedError("Sweep stopped")

    def __enter__(self):
        self.check()
        try:
            self.firmware = self.api("optics/arm", {"session": self.session})[
                "firmware"
            ]
        except Exception:
            # An acknowledgement can be lost after ARM. Release is scoped to our unique client.
            try:
                self.api("optics/release", {})
            except Exception:
                pass
            raise
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)
        self.thread.start()
        return self

    def _heartbeat(self):
        try:
            while not self.finished.wait(0.35):
                if self.cancel():
                    self.api("optics/release", {})
                    self.released = True
                    return
                self.api("optics/heartbeat", {})
        except Exception as exc:
            self.error = exc

    def __exit__(self, *exc):
        self.finished.set()
        self.thread.join(3)
        if not self.released:
            self.api("optics/release", {})


def validate_frames(log, size, cycles, period):
    records = []
    for line in log.splitlines():
        if "cap dqbuf:" not in line:
            continue
        m = re.search(r"seq:\s*(\d+) bytesused:\s*(\d+) ts:\s*([\d.]+)", line)
        if (
            not m
            or int(m[2]) != size
            or "ts-monotonic" not in line
            or "error" in line.lower()
        ):
            raise ValueError("Invalid RAW frame or driver flags")
        records.append((int(m[1]), int(Decimal(m[3]) * 1_000_000)))
    if len(records) != cycles:
        raise ValueError("Missing or extra RAW frames")
    for a, b in zip(records, records[1:]):
        if b[0] != a[0] + 1 or abs(b[1] - a[1] - period) > period * 0.1:
            raise ValueError("Frame sequence or timestamp cadence changed within burst")
    return np.asarray(records, dtype=np.int64)


def stop_reader(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


def validate_counters(before, after, command):
    if after["timestamp_us"] <= before["timestamp_us"]:
        raise ValueError("S3 counters restarted or did not advance")
    cycles = command["cycles"]
    lamp = cycles * command.get("lamp_multiplier", 1) if command["lamp_us"] else 0
    for key, expected in (
        ("paired", cycles),
        ("led_left", lamp),
        ("led_right", lamp),
        ("high_speed", 0),
    ):
        if after[key] - before[key] != expected:
            raise ValueError(
                f"Unexpected {key} pad edge count at point {command['point']}"
            )


def external_trigger_enabled():
    return Path("/sys/module/imx296/parameters/trigger_mode").read_text().strip() == "Y"


def wait_for_burst_readers(readers, logs, devices, cycles, period, lease):
    arrival_deadline = time.monotonic() + cycles * period / 1e6 + 2
    while True:
        lease.check()
        pending = [
            key for key in readers if logs[key].read_text().count("cap dqbuf:") < cycles
        ]
        if not pending:
            break
        if time.monotonic() >= arrival_deadline or any(
            readers[key].poll() is not None for key in pending
        ):
            raise ValueError("Missing RAW frames from " + ", ".join(pending))
        time.sleep(0.02)
    # STREAMOFF can wait for outstanding empty buffers through the configured
    # driver timeout after every requested image has already been delivered.
    shutdown_s = (
        max(
            st.controls.get("override_capture_timeout_ms", 2500)
            for st in devices.values()
        )
        / 1000
    )
    close_deadline = time.monotonic() + shutdown_s + 2
    while any(reader.poll() is None for reader in readers.values()):
        lease.check()
        if time.monotonic() >= close_deadline:
            raise ValueError("Camera stream shutdown timed out after frame delivery")
        time.sleep(0.02)
    if any(reader.returncode for reader in readers.values()):
        raise ValueError("A camera reader failed during the burst")


def read_point(folder, source, devices, lease, command, settings):
    from beanofastcap.cameras import read_camera_state

    cycles = command["cycles"]
    period = command["period_us"]
    if (
        shutil.disk_usage(folder).free
        < cycles * sum(st.size_image for st in devices.values()) + 8_000_000
    ):
        raise ValueError("Insufficient RAM for both camera bursts")
    logs, readers, data = {}, {}, {}
    with ExitStack() as stack:
        for key in CAMERAS:
            state = devices[key]
            if getattr(source, "read_state", read_camera_state)(state.device) != state:
                raise ValueError(f"{key} camera settings changed")
            logs[key] = folder / (key + ".log")
            data[key] = folder / (key + ".raw")
            data[key].unlink(missing_ok=True)
            log = stack.enter_context(logs[key].open("w"))
            readers[key] = subprocess.Popen(
                [
                    "stdbuf",
                    "-oL",
                    "-eL",
                    "v4l2-ctl",
                    "-d",
                    str(state.device),
                    "--verbose",
                    "--stream-show-delta-now",
                    "--stream-mmap=4",
                    f"--stream-count={cycles}",
                    "--stream-to=" + str(data[key]),
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            stack.callback(stop_reader, readers[key])
        deadline = time.monotonic() + 1.8
        while not all(
            "VIDIOC_STREAMON returned 0" in path.read_text() for path in logs.values()
        ):
            lease.check()
            if time.monotonic() > deadline or any(
                r.poll() is not None for r in readers.values()
            ):
                raise ValueError("Both camera streams must arm before a burst")
            time.sleep(0.01)
        # STREAMON precedes sensor readiness on this driver. The isolated Jetson
        # stereo checkout used an 850 ms quiet interval before the first XTR.
        time.sleep(0.85)
        before = lease.api("timing/counters")
        if any("cap dqbuf:" in path.read_text() for path in logs.values()):
            raise ValueError("Unexpected frames before the requested trigger")
        lease.check()
        reply = lease.api("optics/burst", {"session": lease.session, **command})
        if reply.get("scheduled_point") != command["point"]:
            raise ValueError("Burst acknowledgement did not match the point")
        wait_for_burst_readers(readers, logs, devices, cycles, period, lease)
        after = lease.api("timing/counters")
        validate_counters(before, after, command)
    texts = {k: path.read_text() for k, path in logs.items()}
    records = stereo_records(texts, devices, cycles, period)
    with ExitStack() as stack:
        files = {}
        for key in CAMERAS:
            size = devices[key].size_image
            if data[key].stat().st_size != cycles * size:
                raise ValueError(f"{key} RAW byte count differs from burst")
            files[key] = stack.enter_context(data[key].open("rb"))
        values, clipped = reduce_point(
            source,
            devices,
            lease,
            settings,
            cycles,
            lambda key: files[key].read(devices[key].size_image),
        )
    return (
        values,
        clipped,
        records,
        {"command": command, "before": before, "after": after},
    )


def stereo_records(texts, devices, cycles, period):
    records = np.stack(
        [
            validate_frames(texts[k], devices[k].size_image, cycles, period)
            for k in CAMERAS
        ],
        axis=1,
    )
    if np.any(np.abs(records[:, 0, 1] - records[:, 1, 1]) > 5):
        raise ValueError("Corresponding camera timestamps differ by more than 5 µs")
    return records


def reduce_point(source, devices, lease, settings, cycles, next_payload):
    values = np.empty((cycles - 1, 2, settings.rows, settings.cols, 3), dtype="f4")
    clipped = np.zeros(values.shape[1:], dtype=bool)
    for c, key in enumerate(CAMERAS):
        for i in range(cycles):
            lease.check()
            payload = next_payload(key)
            if len(payload) != devices[key].size_image:
                raise ValueError(f"{key} incomplete RAW payload")
            if i:
                rgb, sat, _, _ = source.frame(key, payload, settings)
                values[i - 1, c] = rgb
                clipped[c] |= (sat > 0)[..., None]
    return values, clipped


def acquire(config, body, cancel, progress, rig=None):
    from beanofastcap.calibration_pack import CalibrationPack
    from beanoflight.machine_jobs.camera_access import idle_camera_reservation
    from diagnostic import fixed_camera_controls

    purpose = body["purpose"]
    station = json.loads(config.read_text())
    optical = OpticalLease(station["controller_url"], cancel)
    status = optical.api("optics/status") if rig or body.get("hz", 45) > 45 or body.get("sweep", {}).get("lamp_multiplier", 1) != 1 else {}
    limits = station_limits(status, rig)
    s, p, t, T, period = plan(body, limits)
    if rig is None:
        if not external_trigger_enabled():
            raise ValueError("Enable external triggering on the Jetson cameras")
        pack = Path(station["calibration_pack"])
        CalibrationPack.load(pack)
        source = RawSource(pack)
        camera_session = fixed_camera_controls(source.profiles, source.info, burst_hz=s.hz)
    else:
        for c in rig.profiles.values():
            crop_edges((c["height"], c["width"]), s)
        source = rig
        camera_session = rig.cameras(s.hz)
    frames, repeats = p["frames"], p["repeats"]
    shape = (2, s.rows, s.cols, 3)
    raw = np.empty((len(t), frames * repeats, *shape), dtype="f4")
    base = np.empty(raw.shape[1:], dtype="f4")
    saturated = np.zeros((len(t), *shape), dtype=bool)
    logs, evidence = [], []
    ids = np.zeros((len(t), frames * repeats, 2), dtype="i4")
    seed = secrets.randbits(32)
    rng = np.random.default_rng(seed)
    low = round(s.exposure - s.shutter_extra)
    with ExitStack() as stack:
        stack.enter_context(idle_camera_reservation(Path(station["data_root"])))
        devices = stack.enter_context(camera_session)
        folder = Path(
            stack.enter_context(
                tempfile.TemporaryDirectory(prefix="beanoscope-point-", dir="/dev/shm")
            )
        )
        readers = stack.enter_context(ExitStack())
        lease = stack.enter_context(optical)
        mode = body.get("camera_mode", "isolated")
        if mode == "persistent":
            from stream_sweep import StereoStream

            stream = StereoStream(
                folder, devices, lease, frames + 1, (len(t) + 1) * repeats
            )
            if rig is not None:
                stream.read_state = rig.read_state
            stream.open(readers)
        for repeat in range(repeats):
            order = list(range(len(t)))
            if p["order"] == "random":
                rng.shuffle(order)
            elif p["order"] == "alternating" and repeat % 2:
                order.reverse()
            for i in [-1, *order]:
                lease.check()
                start = (
                    0
                    if i < 0
                    else round(
                        t[i] - (T if p["method"] == "end" else 0) - s.shutter_delay
                    )
                )
                point = len(logs) + 1
                command = dict(
                    point=point,
                    period_us=period,
                    camera_delay_us=16 + max(start, 0),
                    low_us=low,
                    lamp_delay_us=16 + max(-start, 0),
                    lamp_us=0 if i < 0 or purpose == "camera_only" else s.pulse,
                    cycles=frames + 1,
                )
                if command["lamp_us"] and p["lamp_multiplier"] > 1:
                    command["lamp_multiplier"] = p["lamp_multiplier"]
                if mode == "persistent":
                    values, clip, records, log = stream.point(source, command, s)
                else:
                    values, clip, records, log = read_point(
                        folder, source, devices, lease, command, s
                    )
                logs.append(dict(log, repeat=repeat, index=int(i)))
                evidence.append(records)
                sl = slice(repeat * frames, (repeat + 1) * frames)
                if i < 0:
                    base[sl] = values
                    saturated |= clip
                else:
                    raw[i, sl] = values
                    saturated[i] |= clip
                    ids[i, sl, :] = (
                        (point - 1) * (frames + 1) + np.arange(2, frames + 2)
                    )[:, None]
                progress(point, (len(t) + 1) * repeats)
        if mode == "persistent":
            stream.finish(period)
        lease.check()
    arrays = dict(
        raw=raw,
        baseline=base,
        saturated=saturated,
        time=t,
        requested_time=np.arange(p["start"], p["end"] + 1, p["step"]),
        event_ids=ids,
        burst_frame_records=np.asarray(evidence),
    )
    arrays.update(reduce_exposures(t, raw, base, saturated, p))
    intervals = np.diff(arrays["burst_frame_records"][:, :, :, 1], axis=1)
    cadence = {
        key: float(1e6 / np.median(intervals[:, :, c]))
        for c, key in enumerate(CAMERAS)
        if np.all(intervals[:, :, c] > 0)
    }
    meta = dict(
        illumination={
            "multiplier": p["lamp_multiplier"],
            "scheduled_hz": 1e6 * p["lamp_multiplier"] / period if purpose != "camera_only" else 0,
            "lamp_period_us": period // p["lamp_multiplier"] if purpose != "camera_only" else None,
            "basis": "S3 scheduled CH1 rate within lit bursts; pad counts checked at every point. Exposure sweeps across the first flash in each camera period.",
        },
        burst_rate={
            "requested_fps": s.hz,
            "period_us": period,
            "measured_fps": cadence,
            "limits": limits,
        },
        source={
            "camera_only": "physical camera-only rehearsal",
            "electrical": "electrical commissioning (lamp supply isolated)",
            "illuminated": "physical optical sweep",
        }[purpose],
        settings={
            k: asdict(s)[k]
            for k in (
                "rows",
                "cols",
                "roi",
                "pulse",
                "hz",
                "exposure",
                "shutter_extra",
                "shutter_delay",
            )
        },
        sweep=p,
        cameras=source.info,
        firmware=lease.firmware,
        order_seed=seed,
        burst_records=logs,
        actual_exposure_us=None,
        estimated_exposure_us=T,
        shutter_uncertainty_us=None,
        effective_resolution_us=None,
        trigger_tick_us=1,
        estimated_tail_allowance_us=body.get("tail_us", 100),
        unit="decoded DN",
        purpose=purpose,
        scope_can_drive_outputs=True,
        outputs_requested={"stereo_xtr": True, "shared_ch1": purpose != "camera_only"},
        timing_basis=f"S3 scheduled ticks; assumed trigger-to-exposure start delay {s.shutter_delay} us and XTR LOW + {s.shutter_extra} us. Optical edges unmeasured.",
        camera_mode=mode,
        association=(
            "Continuously open camera pair, finite bursts with inter-burst silence, continuous driver sequences, stereo timestamps and S3 counters. First pair of each burst discarded."
            if mode == "persistent"
            else "One isolated burst per stream opening, contiguous driver sequence, timestamps and pad counts. First pair discarded."
        ),
        burst_frame_columns=["driver sequence", "driver timestamp (us)"],
        baseline="Matched lamp-off capture per repeat",
    )
    return meta, arrays
