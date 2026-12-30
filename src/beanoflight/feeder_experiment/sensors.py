"""Finite FIFO windows on J9 and an independent camera reader using BeanoFlight."""

import json
import math
import threading
import time
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np

from ..analysis import AnalysisEngine
from ..calibration import MetricPlaneCalibration
from ..detection import DetectorSettings, RawGreenDetector
from ..live_source import FastCapLiveProducer, SharedMemoryRawStereoSource
from .counting import LineCounter, window
from .imu import read_window


def imu_window(controller, directory, name, calibration):
    def probe(cmd, **args):
        return controller.api("feeder-experiment/probe", command=cmd, **args)[
            "reply"
        ].split()

    data, raw = read_window(probe, calibration)
    data["raw_file"] = f"{name}.bin"
    (directory / data["raw_file"]).write_bytes(raw)
    (directory / f"{name}.json").write_text(json.dumps(data, indent=2))
    return data


class Camera:
    def __init__(self, config, bundle, directory, line):
        self.config, self.directory = config, directory
        self.fps = bundle["cameras"]["frame_rate_hz"]
        self.counter = LineCounter(line, self.fps)
        self.frames, self.events = [], []
        self.lock = threading.Lock()
        self.ready, self.done = threading.Event(), threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._capture, daemon=True)
        self.last_received = 0
        self.audit_request = None

    def request_images(self, step, attempt):
        """Only the pilot requests short, bounded visual audits; no continuous RAW writes."""
        with self.lock:
            self.audit_request = (step, attempt)

    def _capture(self):
        pack = Path(self.config["calibration_pack"])
        paths = {
            c: Path("/dev/shm") / f"feeder-{self.directory.name}-{c}.raw"
            for c in ("CamL", "CamR")
        }
        duration = self.duration
        source = None
        with (
            (self.directory / "camera.jsonl").open("x", buffering=1) as log,
            (self.directory / "fastcap.jsonl").open("x", buffering=1) as cap,
        ):
            producer = FastCapLiveProducer(
                pack,
                self.directory / "fastcap",
                paths,
                duration_seconds=duration,
                frame_rate_hz=self.fps,
                controller_url=self.config["controller_url"] + "/api/state",
                test_override=True,
                event_callback=lambda e: cap.write(json.dumps(e) + "\n"),
            )
            try:
                cv2.setNumThreads(1)
                producer.start()
                source = SharedMemoryRawStereoSource(
                    pack,
                    paths,
                    frame_count=math.ceil(duration * self.fps),
                    fps=self.fps,
                    clock_source_timestamp_ns=producer.clock_source_timestamp_ns,
                    clock_monotonic_ns=producer.clock_monotonic_ns,
                    producer_check=producer.check_running,
                    crop_processing="calibrated",
                    use_opencv_green_lut=True,
                )
                background = source.acquire_background(15)
                cal = MetricPlaneCalibration.from_pinkplane(
                    pack / "geometry/homography.json",
                    image_size_px=(source.metadata.width, source.metadata.height),
                )
                engine = AnalysisEngine(
                    cal,
                    RawGreenDetector(DetectorSettings().updated(close_kernel=3)),
                    background,
                    positions_mapper=lambda pts: cal.pixels_to_mm(
                        source.undistort_points(pts)
                    ),
                )
                if not 0 < self.counter.line_y < source.metadata.height:
                    raise ValueError("counting line outside CamL image")
                source.prime()
                audit_frames = []
                audit_label = None
                for i in range(source.metadata.frame_count):
                    if self.done.is_set():
                        break
                    frame = source.frame(i)
                    try:
                        stamp = source.timestamp_ns(i)
                        clock = producer.clock_snapshot()
                        host_ns = clock.source_to_monotonic_ns(stamp)
                        tracks = engine.process(frame, i, stamp).tracks
                        fresh = [
                            {
                                "bean_sequence": t.bean_ref.sequence,
                                "status": t.status.value,
                                "centroid_px": t.history[-1].detection.centroid_px,
                                "observed_on_this_frame": True,
                            }
                            for t in tracks
                            if t.history and t.history[-1].frame_index == i
                        ]
                        sequence = int(frame.path.stem)
                        crossings = self.counter.frame(sequence, host_ns, fresh)
                        with self.lock:
                            if not audit_frames and self.audit_request and fresh:
                                audit_label = self.audit_request
                                self.audit_request = None
                        if audit_label is not None:
                            gray = cv2.resize(frame.detection_gray, (360, 216))
                            img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
                            y = round(
                                self.counter.line_y * 216 / source.metadata.height
                            )
                            cv2.line(img, (0, y), (359, y), (90, 175, 215), 1)
                            cv2.putText(
                                img, str(sequence), (3, 18), 0, 0.5, (255, 255, 255), 1
                            )
                            audit_frames.append(img)
                            if len(audit_frames) == 16:
                                sheet = np.vstack(
                                    [
                                        np.hstack(audit_frames[j : j + 4])
                                        for j in range(0, 16, 4)
                                    ]
                                )
                                cv2.imwrite(
                                    str(
                                        self.directory
                                        / f"audit-{audit_label[0]}-{audit_label[1]}-end-{sequence}.jpg"
                                    ),
                                    sheet,
                                )
                                audit_frames = []
                                audit_label = None
                        log.write(
                            json.dumps(
                                {
                                    "frame": sequence,
                                    "right_frame": frame.right_frame_index,
                                    "source_ns": stamp,
                                    "host_ns": host_ns,
                                    "clock": asdict(clock),
                                    "tracks": fresh,
                                    "events": [asdict(e) for e in crossings],
                                }
                            )
                            + "\n"
                        )
                        with self.lock:
                            self.events.extend(crossings)
                            self.frames.append(host_ns)
                            self.last_received = time.monotonic()
                        self.ready.set()
                        producer.drain_events()
                    finally:
                        source.release_frame(frame)
            except Exception as exc:  # noqa: BLE001 - relay worker failures to the motor watchdog
                self.error = exc
            finally:
                self.ready.set()
                try:
                    if source:
                        source.close()
                finally:
                    producer.close()

    def start(self):
        self.thread.start()
        if not self.ready.wait(30) or self.error or not self.frames:
            raise RuntimeError(f"camera failed to become ready: {self.error}")

    def check(self):
        if (
            self.error
            or not self.thread.is_alive()
            or time.monotonic() - self.last_received > 1.0
        ):
            raise RuntimeError(f"camera stream stale or stopped: {self.error}")

    def measure(self, a, b):
        with self.lock:
            return window(self.frames, self.events, a, b, self.fps)

    def close(self):
        self.done.set()
        if self.thread.ident:
            self.thread.join(10)


def fit_mount(rest, right_up, out_up, right_angle, out_angle):
    """Fit a planar sensor mount against three known static specific-force directions."""
    from itertools import product

    poses = np.array(
        [m["mean_sensor_g"] for m in (rest, right_up, out_up)], dtype=float
    )
    if any(m["vector_ac_rms_g"] > 0.10 for m in (rest, right_up, out_up)) or not np.all(
        np.isfinite(poses)
    ):
        raise ValueError("use stationary pose records")
    norms = np.linalg.norm(poses, axis=1)
    if np.any((norms < 0.85) | (norms > 1.15)) or not all(
        10 <= a <= 65 for a in (right_angle, out_angle)
    ):
        raise ValueError(
            "use known positive 10–65 degree tilts; check gravity magnitude"
        )
    poses = poses / norms[:, None]
    r, z = np.radians([right_angle, out_angle])
    expected = np.array(
        [[0, 1, 0], [np.sin(r), np.cos(r), 0], [0, np.cos(z), np.sin(z)]]
    )
    proposals = []
    for sx, sy in product((-1, 1), repeat=2):
        signs = [sx, sy, sx * sy]
        x, y, out = (poses * signs).T
        theta = np.arctan2(x[0], y[0])
        if abs(theta) > np.pi / 2:
            continue
        proposed = np.array(
            [
                x * np.cos(theta) - y * np.sin(theta),
                x * np.sin(theta) + y * np.cos(theta),
                out,
            ]
        ).T
        error = np.linalg.norm(proposed - expected, axis=1).max()
        proposals.append((float(error), signs, float(np.degrees(theta))))
    proposals.sort()
    residual, signs, theta = proposals[0]
    if residual > 0.12 or proposals[1][0] - residual < 0.10:
        raise ValueError(
            "ambiguous orientation or non-planar mount; review pose labels and angles"
        )
    return {
        "axis_signs": signs,
        "theta_deg": theta,
        "max_unit_gravity_residual": residual,
    }
