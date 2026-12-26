"""Bounded camera acquisition. The native binary controls V4L2 only."""

import json
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from pathlib import Path

from beanofastcap import cameras
from beanofastcap.calibration_pack import CalibrationPack
from sources import CAMERAS, Diagnostic


@contextmanager
def fixed_camera_controls(profiles, info, *, burst_hz=0):
    restore = []
    configured = {}
    try:
        found = cameras.discover_imx296()
        states = []
        for key in CAMERAS:
            p = profiles[key]
            device = found.get(p["camera"]["stable_identity"])
            if device is None:
                raise ValueError(f"{key} identity missing")
            owner = subprocess.run(
                ["fuser", str(device)], capture_output=True, check=False, timeout=3
            )
            if owner.returncode != 1 or owner.stderr.strip():
                raise ValueError(
                    f"{key} has another camera owner or ownership could not be checked"
                )
            state = cameras.read_camera_state(device)
            cap = p["capture"]
            if (
                state.width,
                state.height,
                state.pixel_format,
            ) != (cap["width"], cap["height"], "RG10"):
                raise ValueError(
                    f"{key} original format differs from the supported native format"
                )
            if (
                not {
                    "gain",
                    "exposure",
                    "override_enable",
                    "bypass_mode",
                    "frame_rate",
                    "preferred_stride",
                    "override_capture_timeout_ms",
                }
                <= state.controls.keys()
            ):
                raise ValueError(
                    f"{key} is missing fixed-control readbacks needed for restoration"
                )
            states.append(state)
        for key, state in zip(CAMERAS, states):
            cap = profiles[key]["capture"]
            cfg = cap["controls"]
            fps = max(cfg["frame_rate_hz"], burst_hz)
            restore.append(state)
            cameras.configure_structural_controls(
                state.device,
                stride=cap["bytes_per_line"],
                fps=fps,
                gain=cfg["gain"],
                exposure=cfg["v4l2_exposure"],
            )
            actual = cameras.read_camera_state(state.device)
            if (
                actual.width,
                actual.height,
                actual.pixel_format,
                actual.bytes_per_line,
                actual.size_image,
            ) != (
                cap["width"],
                cap["height"],
                "RG10",
                cap["bytes_per_line"],
                cap["bytes_per_line"] * cap["height"],
            ):
                raise ValueError(f"{key} capture format differs from the calibrated layout")
            for name, value in [
                ("override_enable", 1),
                ("bypass_mode", 0),
                ("gain", cfg["gain"]),
                ("exposure", cfg["v4l2_exposure"]),
                ("frame_rate", round(fps * 1_000_000)),
            ]:
                if actual.controls.get(name) != value:
                    raise ValueError(f"{key} {name} readback differs from requested")
            configured[key] = actual
            info[key]["fixed_camera_readback"] = dict(
                asdict(actual), device=str(actual.device)
            )
        yield configured
    finally:
        errors = []
        for state in reversed(restore):
            try:
                cameras.restore_structural_controls(state.device, state)
                # Resetting preferred_stride alone can leave the active image padded.
                if cameras.read_camera_state(state.device) != state:
                    subprocess.run(
                        [
                            "v4l2-ctl", "-d", str(state.device),
                            f"--set-fmt-video=width={state.width},height={state.height},"
                            f"pixelformat={state.pixel_format},bytesperline={state.bytes_per_line}",
                        ],
                        check=True,
                        capture_output=True,
                        timeout=5,
                    )
                    if cameras.read_camera_state(state.device) != state:
                        raise cameras.CameraReadError(f"{state.device} settings differ after restoration")
            except (cameras.CameraReadError, OSError, subprocess.SubprocessError) as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError(
                "Camera restoration needs operator attention: " + ", ".join(errors)
            )


class NativeDiagnostic(Diagnostic):
    def __init__(self, pack, config, isolated, duration, *, web_session=False):
        if not 3 <= duration <= 600:
            raise ValueError("Camera session must be 3–600 seconds")
        CalibrationPack.load(pack)
        self.duration = duration
        self.child = None
        self.controls = ExitStack()
        self.fixed = {}
        self.last_check = 0.0
        self.tmp = None
        super().__init__(pack, None, config, isolated, web_session=web_session)

    def prepare_paths(self, unused):
        # Called only once the real machine-job interlock has been obtained.
        states = self.controls.enter_context(fixed_camera_controls(self.profiles, self.info))
        self.fixed = {state.device:state.controls.copy() for state in states.values()}
        self.tmp = tempfile.TemporaryDirectory(prefix="beanoscope-", dir="/dev/shm")
        paths = [Path(self.tmp.name) / (k + ".shm") for k in CAMERAS]
        binary = Path(cameras.__file__).resolve().parents[2] / "native/fastcap-capture"
        self.child = subprocess.Popen(
            [
                str(binary),
                "--left-device",
                str(states["CamL"].device),
                "--right-device",
                str(states["CamR"].device),
                "--left-preview",
                str(paths[0]),
                "--right-preview",
                str(paths[1]),
                "--preview-every",
                "1",
                "--duration",
                str(self.duration),
                "--no-store",
            ],
            stdin=subprocess.DEVNULL,
        )
        until = time.monotonic() + 5
        while not all(p.exists() for p in paths):
            if self.child.poll() is not None or time.monotonic() > until:
                raise ValueError("Native camera producer did not become ready")
            time.sleep(0.02)
        return paths

    def read(self, s):
        if self.child.poll() is not None:
            raise ValueError(
                f"Camera session ended (exit {self.child.returncode}); end diagnostics before starting another"
            )
        if time.monotonic() - self.last_check >= 3:
            for device, fixed in self.fixed.items():
                if cameras.read_camera_state(device).controls != fixed:
                    raise ValueError(
                        f"Fixed controls changed on {device}; acquisition is invalid"
                    )
            self.last_check = time.monotonic()
        return super().read(s)

    def close(self):
        try:
            if self.child is not None:
                if self.child.poll() is None:
                    self.child.terminate()
                    try:
                        self.child.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        self.child.kill()
                        self.child.wait()
                self.child = None
            self.controls.close()
        finally:
            super().close()
            if self.tmp:
                self.tmp.cleanup()
                self.tmp = None


def open_waveform_session(config, duration):
    """Read controller state once. Only the operator's controller tab owns the outputs."""
    from urllib.request import urlopen

    station = json.loads(config.read_text())
    if Path("/sys/module/imx296/parameters/trigger_mode").read_text().strip() != "Y":
        raise ValueError("External triggering is disabled on the Jetson cameras.")
    url = station["controller_url"].rstrip("/") + "/api/state"
    with urlopen(url, timeout=2) as response:
        state = json.load(response)
    if not state["connection"]["connected"] or not state["triggers"]["enabled"]:
        raise ValueError("In the Waveform Controller, click Start triggers, then start this session.")
    if any(state[name]["enabled"] for name in ("conveyor", "vibration_motor", "speaker")) or (
        state["valves"]["busy"] or state["valves"]["testing"] or any(state["valves"]["gate_states"].values())
    ):
        raise ValueError("Wait for the feeder, conveyor and valves to be idle.")
    source = NativeDiagnostic(Path(station["calibration_pack"]), config, True, duration, web_session=True)
    source.info["external_trigger_at_start"] = state["triggers"]
    source.info["operator_acquisition_record"] = (
        "External Waveform Controller. Operator confirmed feeder and valve isolation. "
        "Illumination is manually adjustable. Record the applied settings with each reference."
    )
    return source
