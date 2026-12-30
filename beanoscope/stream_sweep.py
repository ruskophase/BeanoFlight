"""Persistent V4L2 readers for finite, individually witnessed S3 timing bursts."""

import os
import subprocess
import threading
import time
from queue import Full, Queue

import numpy as np
from beanofastcap.cameras import read_camera_state
from physical_sweep import reduce_point, stereo_records, stop_reader, validate_counters
from sources import CAMERAS


class CameraPipe:
    def __init__(self, folder, key, state, cycles, total, stack):
        self.state = state
        self.frames = Queue(maxsize=cycles + 1)
        self.error = None
        self.log = folder / (key + ".log")
        self.offset = 0
        reader, writer = os.pipe()
        raw = stack.enter_context(os.fdopen(reader, "rb"))
        with os.fdopen(writer, "wb"):
            log = stack.enter_context(self.log.open("wb"))
            self.proc = subprocess.Popen(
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
                    f"--stream-count={total + 1}",
                    f"--stream-to=/proc/self/fd/{writer}",
                ],
                pass_fds=(writer,),
                stdout=log,
                stderr=subprocess.STDOUT,
            )

        # One extra frame slot lets us positively detect unexpected triggers.
        # Read full RAW images off the pipe concurrently while both cameras stream.
        def drain():
            try:
                while True:
                    frame = raw.read(state.size_image)
                    if not frame:
                        return
                    if len(frame) != state.size_image:
                        raise ValueError("partial RAW frame")
                    self.frames.put_nowait(frame)
            except (Full, OSError, ValueError) as exc:
                self.error = (
                    f"{state.device}: RAW overflow or read error ({type(exc).__name__})"
                )

        thread = threading.Thread(target=drain, daemon=True)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(stop_reader, self.proc)

    def pending_log(self):
        if self.error or self.proc.poll() is not None:
            raise ValueError(self.error or f"{self.state.device} camera reader exited")
        with self.log.open("rb") as f:
            f.seek(self.offset)
            data = f.read()
        # A driver log write can be in flight while the stream is open.
        complete = data[: data.rfind(b"\n") + 1]
        return complete.decode(errors="replace"), len(complete)


def quiet_counters(previous, current):
    if current["timestamp_us"] <= previous["timestamp_us"] or any(
        current[key] != previous[key]
        for key in ("paired", "led_left", "led_right", "high_speed")
    ):
        raise ValueError("Unexpected S3 activity between timing points")


class StereoStream:
    def __init__(self, folder, devices, lease, cycles, points):
        self.folder = folder
        self.devices = devices
        self.read_state = read_camera_state
        self.lease = lease
        self.cycles = cycles
        self.total = cycles * points
        self.cameras = {}
        self.previous = None
        self.counters = None
        self.next_command = 0

    def wait_until(self, deadline):
        while time.monotonic() < deadline:
            self.lease.check()
            time.sleep(min(0.01, max(0, deadline - time.monotonic())))

    def open(self, stack):
        for key in CAMERAS:
            self.cameras[key] = CameraPipe(
                self.folder, key, self.devices[key], self.cycles, self.total, stack
            )
        deadline = time.monotonic() + 1.8
        while not all(
            "VIDIOC_STREAMON returned 0" in cam.pending_log()[0]
            for cam in self.cameras.values()
        ):
            self.lease.check()
            if time.monotonic() > deadline:
                raise ValueError("Both cameras must arm before the first timing point")
            time.sleep(0.01)
        self.wait_until(time.monotonic() + 0.85)

    def check_idle(self):
        for key, cam in self.cameras.items():
            if "cap dqbuf:" in cam.pending_log()[0] or not cam.frames.empty():
                raise ValueError(f"Unexpected {key} frame outside the requested burst")
            if self.read_state(self.devices[key].device) != self.devices[key]:
                raise ValueError(f"{key} camera settings changed")
        before = self.lease.api("timing/counters")
        if self.counters is not None:
            quiet_counters(self.counters, before)
        return before

    def point(self, source, command, settings):
        cycles, period = command["cycles"], command["period_us"]
        self.wait_until(self.next_command)
        before = self.check_idle()
        self.lease.check()
        reply = self.lease.api(
            "optics/burst", {"session": self.lease.session, **command}
        )
        if reply.get("scheduled_point") != command["point"]:
            raise ValueError("Burst acknowledgement did not match the point")
        self.next_command = time.monotonic() + (cycles + 1) * period / 1e6
        deadline = self.next_command + 2
        while True:
            self.lease.check()
            chunks = {key: cam.pending_log() for key, cam in self.cameras.items()}
            counts = [
                (self.cameras[key].frames.qsize(), chunk[0].count("cap dqbuf:"))
                for key, chunk in chunks.items()
            ]
            if any(max(pair) > cycles for pair in counts):
                raise ValueError("Extra RAW frames during timing point")
            if all(pair == (cycles, cycles) for pair in counts):
                break
            if time.monotonic() >= deadline:
                raise ValueError(
                    f"Missing RAW frames at point {command['point']}: {counts}"
                )
            time.sleep(0.005)
        after = self.lease.api("timing/counters")
        validate_counters(before, after, command)
        records = stereo_records(
            {k: v[0] for k, v in chunks.items()}, self.devices, cycles, period
        )
        if self.previous is not None and (
            np.any(records[0, :, 0] != self.previous[:, 0] + 1)
            or np.any(records[0, :, 1] - self.previous[:, 1] < period * 1.5)
        ):
            raise ValueError(
                "Camera sequence gap or insufficient separation between timing points"
            )
        self.previous = records[-1]
        self.counters = after
        for key, (_, size) in chunks.items():
            self.cameras[key].offset += size
        values, clipped = reduce_point(
            source,
            self.devices,
            self.lease,
            settings,
            cycles,
            lambda key: self.cameras[key].frames.get_nowait(),
        )
        return (
            values,
            clipped,
            records,
            {"command": command, "before": before, "after": after},
        )

    def finish(self, period):
        self.wait_until(max(self.next_command, time.monotonic() + 2 * period / 1e6))
        self.check_idle()
