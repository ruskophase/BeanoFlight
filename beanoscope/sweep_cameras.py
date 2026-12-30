"""Read-only sweep adapter for preconfigured, externally triggered V4L2 stereo pairs."""

import json
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from beanofastcap.calibration import CFA_POSITIONS, decode_payload
from optics import grid_frame
from sources import CAMERAS

BAYER8 = {"BA81", "GBRG", "GRBG", "RGGB"}
BAYER16 = {
    "BG10",
    "GB10",
    "BA10",
    "RG10",
    "BG12",
    "GB12",
    "BA12",
    "RG12",
    "BYR2",
    "GB16",
    "GR16",
    "RG16",
}


@dataclass(frozen=True)
class SweepDevice:
    device: Path
    size_image: int
    fps: float
    controls: dict


class SweepCameras:
    def __init__(self, path):
        self.profile = json.loads(Path(path).read_text())
        p = self.profile
        if (
            p.get("schema") != "beanoscope-v4l2-pair/v1"
            or not p.get("name")
            or set(p["cameras"]) != set(CAMERAS)
        ):
            raise ValueError("Expected a named BeanoScope CamL/CamR V4L2 pair profile")
        self.profiles = p["cameras"]
        for key in CAMERAS:
            c = self.profiles[key]
            fmt = c["pixel_format"]
            stride, width, height = (
                c[k] for k in ("bytes_per_line", "width", "height")
            )
            word = 1 if fmt in BAYER8 else 2
            if (
                fmt not in BAYER8 | BAYER16
                or c["cfa"] not in CFA_POSITIONS
                or any(
                    type(n) is not int
                    for n in (
                        width,
                        height,
                        stride,
                        c["bit_shift"],
                        c["decoded_white_level"],
                    )
                )
                or min(width, height) < 2
                or width % 2
                or height % 2
                or stride < width * word
                or stride % word
                or not 0 <= c["bit_shift"] < 8 * word
                or not 1
                <= c["decoded_white_level"]
                <= (2 ** (8 * word - c["bit_shift"]) - 1)
                or (word == 1 and c["bit_shift"] != 0)
                or type(c["max_fps"]) not in (int, float)
                or not 20 <= c["max_fps"] <= 500
                or not Path(c["device"]).is_absolute()
                or not c["card"]
                or not c["bus"]
                or c["trigger_control"] not in c["fixed_controls"]
                or any(
                    not re.fullmatch(r"[a-zA-Z0-9_]+", name) or type(value) is not int
                    for name, value in c["fixed_controls"].items()
                )
            ):
                raise ValueError(f"Invalid calibrated camera mode for {key}")
        if (
            len({Path(c["device"]).resolve() for c in self.profiles.values()}) != 2
            or len({(c["card"], c["bus"]) for c in self.profiles.values()}) != 2
        ):
            raise ValueError(
                "The stereo pair must identify two distinct camera devices"
            )
        for name, lo, hi in (("shutter_extra", 0, 30), ("shutter_delay", -100, 100)):
            if type(p.get(name)) not in (float, int) or not lo <= p[name] <= hi:
                raise ValueError(
                    f"Supply a calibrated common {name} for this camera pair"
                )
        self.max_fps = min(c["max_fps"] for c in self.profiles.values())
        self.info = {
            k: {"camera": c["card"], "profile_id": p["name"], "capture_profile": c}
            for k, c in self.profiles.items()
        }

    def read_state(self, device):
        c = next(c for c in self.profiles.values() if Path(c["device"]) == device)
        result = subprocess.run(
            ["v4l2-ctl", "-d", str(device), "--all"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout

        def field(key, pattern):
            match = re.search(
                r"^\s*" + key + r"\s*:\s*" + pattern, result, re.MULTILINE
            )
            if not match:
                raise ValueError(f"{device} missing V4L2 readback for {key}")
            return match[1].strip()

        size = c["height"] * c["bytes_per_line"]
        if (
            field("Card type", r"([^\n]+)") != c["card"]
            or field("Bus info", r"([^\n]+)") != c["bus"]
            or field("Width/Height", r"(\d+/\d+)") != f"{c['width']}/{c['height']}"
            or field("Pixel Format", r"'([^']+)'") != c["pixel_format"]
            or int(field("Bytes per Line", r"(\d+)")) != c["bytes_per_line"]
            or int(field("Size Image", r"(\d+)")) != size
        ):
            raise ValueError(
                f"{device} identity or RAW layout differs from the commissioned mode"
            )
        for name, expected in c["fixed_controls"].items():
            match = re.search(
                r"^\s*" + re.escape(name) + r"\s+0x[0-9a-fA-F]+[^\n]*?\bvalue=(-?\d+)",
                result,
                re.MULTILINE,
            )
            if not match or int(match[1]) != expected:
                raise ValueError(f"{device} {name} differs from commissioned readback")
        return SweepDevice(
            device,
            size,
            float(field("Frames per second", r"([\d.]+)")),
            dict(c["fixed_controls"]),
        )

    @contextmanager
    def cameras(self, hz):
        states = {}
        for key, c in self.profiles.items():
            device = Path(c["device"])
            owner = subprocess.run(
                ["fuser", str(device)], capture_output=True, timeout=3, check=False
            )
            if owner.returncode != 1 or owner.stderr.strip():
                raise ValueError(f"{key} is busy or ownership is unknown")
            st = self.read_state(device)
            if hz > min(c["max_fps"], st.fps):
                raise ValueError(
                    f"{key} configured frame rate does not support {hz:g} fps"
                )
            self.info[key]["fixed_camera_readback"] = {
                "device": str(device),
                "frame_rate_hz": st.fps,
                "size_image": st.size_image,
                "controls": dict(st.controls),
            }
            states[key] = st
        yield states

    def frame(self, key, payload, settings):
        c = self.profiles[key]
        if c["pixel_format"] in BAYER8:
            raw = np.frombuffer(payload, dtype=np.uint8).reshape(
                c["height"], c["bytes_per_line"]
            )[:, : c["width"]]
        else:
            raw = decode_payload(payload, {"capture": c})
        return grid_frame(raw, c["cfa"], c["decoded_white_level"], settings)
