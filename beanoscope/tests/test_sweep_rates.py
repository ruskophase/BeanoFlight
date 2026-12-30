import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from app import Instrument
from optics import Settings
from physical_sweep import acquire, plan, station_limits, validate_counters
from sources import CAMERAS, Simulation
from sweep_cameras import SweepCameras

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/v4l2-pair.example.json"
FAST = {"scope_limits": {"max_camera_hz": 500, "max_lamp_hz": 500, "duty_permille": 9}}
REQUEST = {
    "hz": 500,
    "pulse": 18,
    "purpose": "illuminated",
    "exposure": 500,
    "sweep": {"frames": 2, "repeats": 1, "start": -20, "end": 60, "step": 20},
}


class SweepRateTests(unittest.TestCase):
    def test_station_240_and_360_hz_lamp_envelopes(self):
        caps = {"max_camera_hz": 500, "max_lamp_hz": 360, "duty_permille": 72, "max_lamp_multiplier": 8}
        limits = station_limits({"scope_limits": caps}, None)
        for mult, frames in ((4, 3), (6, 1)):
            sweep = dict(REQUEST["sweep"], lamp_multiplier=mult, frames=frames)
            job = REQUEST | {"hz": 60, "pulse": 200, "sweep": sweep}
            self.assertEqual(plan(job, limits)[-1], 16668)
            with self.assertRaisesRegex(ValueError, "lamp limit is 180 Hz"):
                plan(job | {"pulse": 1}, limits | {"max_lamp_hz": 180})
            with self.assertRaisesRegex(ValueError, "duty limit"):
                plan(job, limits | {"duty_permille": 36})
        with self.assertRaisesRegex(ValueError, "lamp limit is 360 Hz"):
            plan(job | {"sweep": sweep | {"lamp_multiplier": 7}}, limits)

    def test_60fps_with_180hz_illumination(self):
        caps = {"max_camera_hz": 500, "max_lamp_hz": 180, "duty_permille": 36, "max_lamp_multiplier": 8}
        limits = station_limits({"scope_limits": caps}, None)
        sweep = dict(REQUEST["sweep"], lamp_multiplier=3, frames=4)
        job = REQUEST | {"hz": 60, "pulse": 200, "sweep": sweep}
        self.assertEqual(plan(job, limits)[-1], 16668)
        for invalid in ({"purpose": "camera_only"}, {"sweep": sweep | {"frames": 5}},
                        {"sweep": sweep | {"lamp_multiplier": 3.5}}, {"sweep": sweep | {"lamp_multiplier": 4}},
                        {"sweep": sweep | {"step": 1, "repeats": 3}}):
            with self.assertRaises(ValueError):
                plan(job | invalid, limits)
        for change in ({"max_lamp_hz": 60}, {"duty_permille": 12}, {"max_lamp_multiplier": 1}):
            with self.assertRaises(ValueError):
                plan(job, limits | change)
        with self.assertRaisesRegex(ValueError, "neighbouring pulse"):
            plan(job | {"sweep": sweep | {"method": "direct", "start": 5200, "end": 5240}}, limits)
        before = dict(timestamp_us=1, paired=0, led_left=0, led_right=0, high_speed=0)
        after = before | dict(timestamp_us=2, paired=5, led_left=15, led_right=15)
        cmd = dict(point=1, cycles=5, lamp_us=200, lamp_multiplier=3)
        validate_counters(before, after, cmd)
        with self.assertRaises(ValueError):
            validate_counters(before, after | {"led_left": 5}, cmd)

    def test_installed_pair_and_commissioned_lamp_at_60(self):
        station = {"scope_limits": {"max_camera_hz": 500, "max_lamp_hz": 60, "duty_permille": 12}}
        limits = station_limits(station, None)
        job = REQUEST | {"hz": 60, "pulse": 200}
        self.assertEqual(plan(job, limits)[-1], 16667)
        with self.assertRaises(ValueError):
            plan(job | {"hz": 61, "purpose": "camera_only"}, limits)
        with self.assertRaises(ValueError):
            plan(job, limits | {"duty_permille": 9})
        with self.assertRaises(ValueError):
            plan(job, station_limits({}, None))

    def test_limits_and_period_boundaries(self):
        rig = SweepCameras(EXAMPLE)
        allowed = station_limits(FAST, rig)
        self.assertEqual(plan(REQUEST, allowed)[-1], 2000)
        for change in (
            {"hz": 501},
            {"pulse": 19},
            {"exposure": 2000},
            {"sweep": {"start": -1500, "end": 0, "step": 50}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan(REQUEST | change, allowed)
        for limits in (
            station_limits({}, rig),
            station_limits(FAST, None),
            allowed | {"max_lamp_hz": 45},
        ):
            with self.assertRaises(ValueError):
                plan(REQUEST, limits)
        self.assertEqual(
            plan(
                REQUEST | {"purpose": "camera_only", "pulse": 200},
                allowed | {"max_lamp_hz": 45},
            )[-1],
            2000,
        )
        self.assertEqual(plan(REQUEST | {"hz": 333}, allowed)[-1], 3004)
        with self.assertRaises(ValueError):
            station_limits({"scope_limits": {"max_camera_hz": 501}}, rig)

    def test_browser_api_simulation_at_500(self):
        with tempfile.TemporaryDirectory() as tmp:
            inst = Instrument(Simulation(), tmp)
            inst.start(REQUEST)
            inst.worker.join(5)
            self.assertEqual(inst.task["state"], "complete")
            meta = inst.store.get(inst.task["id"])["metadata"]
            self.assertEqual(
                (meta["source"], meta["settings"]["hz"]), ("simulation", 500)
            )
            with self.assertRaises(ValueError):
                inst.start(REQUEST | {"hz": 501})

    def test_camera_identity_trigger_mode_rate_and_byte_stride(self):
        rig = SweepCameras(EXAMPLE)

        def read(args, **kw):
            if args[0] == "fuser":
                return SimpleNamespace(returncode=1, stderr=b"")
            c = next(c for c in rig.profiles.values() if c["device"] == args[2])
            text = f"""Card type : {c["card"]}
Bus info : {c["bus"]}
Width/Height : 640/480
Pixel Format : 'RGGB'
Bytes per Line : 640
Size Image : 307200
Frames per second: 500.000
trigger_mode 0x0123 (int) : value=1
gain 0x0234 (int) : value=0
exposure_auto 0x0235 (int) : value=1"""
            return SimpleNamespace(stdout=text)

        with patch("sweep_cameras.subprocess.run", side_effect=read):
            with rig.cameras(500) as states:
                self.assertEqual(states["CamL"].fps, 500)
            rig.profiles["CamR"]["fixed_controls"]["trigger_mode"] = 0
            with self.assertRaisesRegex(ValueError, "trigger_mode"), rig.cameras(500):
                self.fail()
        c = rig.profiles["CamL"]
        c.update(width=4, height=4, bytes_per_line=6)
        buf = np.array(
            [[90, 50, 90, 50, 253, 253], [50, 20, 50, 20, 253, 253]] * 2, dtype="u1"
        )
        grid, *_ = rig.frame("CamL", buf.tobytes(), Settings(cols=1, rows=1))
        np.testing.assert_allclose(grid[0, 0], [90, 50, 20])
        c.update(
            pixel_format="RG10",
            bytes_per_line=12,
            bit_shift=4,
            decoded_white_level=1023,
        )
        grid, *_ = rig.frame(
            "CamL", (buf.astype("<u2") << 4).tobytes(), Settings(cols=1, rows=1)
        )
        np.testing.assert_allclose(grid[0, 0], [90, 50, 20])

    def test_500fps_physical_worker_with_fake_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "station.json"
            cfg.write_text(json.dumps({"controller_url": "fake", "data_root": tmp}))
            rig = SweepCameras(EXAMPLE)
            lease = Mock(firmware="test")
            lease.api.return_value = FAST
            lease.__enter__ = Mock(return_value=lease)
            lease.__exit__ = Mock(return_value=False)

            def point(folder, source, devices, ctrl, cmd, settings):
                shape = (2, settings.rows, settings.cols, 3)
                times = np.arange(cmd["cycles"]) * cmd["period_us"]
                rec = np.zeros((cmd["cycles"], 2, 2), dtype="i8")
                rec[:, :, 1] = times[:, None]
                return (
                    np.ones((cmd["cycles"] - 1, *shape)),
                    np.zeros(shape, bool),
                    rec,
                    {"command": cmd},
                )

            with (
                patch(
                    "beanoflight.machine_jobs.camera_access.idle_camera_reservation",
                    return_value=nullcontext(),
                ),
                patch.object(rig, "cameras", return_value=nullcontext({})),
                patch("physical_sweep.OpticalLease", return_value=lease),
                patch("physical_sweep.read_point", side_effect=point),
            ):
                m, a = acquire(cfg, REQUEST, lambda: False, lambda *x: None, rig)
                self.assertEqual(
                    m["burst_rate"]["measured_fps"], {k: 500 for k in CAMERAS}
                )
                self.assertEqual(a["burst_frame_records"].shape, (6, 3, 2, 2))
                lease.api.return_value = {"scope_limits": dict(FAST["scope_limits"], max_lamp_multiplier=8)}
                job = REQUEST | {"hz": 60, "sweep": dict(REQUEST["sweep"], lamp_multiplier=3)}
                m, a = acquire(cfg, job, lambda: False, lambda *x: None, rig)
                commands = [q["command"] for q in m["burst_records"]]
                self.assertEqual(commands[0]["lamp_us"], 0)
                self.assertNotIn("lamp_multiplier", commands[0])
                self.assertTrue(all(c["lamp_multiplier"] == 3 for c in commands[1:]))
                self.assertTrue(all(c["period_us"] == 16668 for c in commands))
                self.assertAlmostEqual(m["illumination"]["scheduled_hz"], 1e6 / 5556)
                self.assertEqual(a["burst_frame_records"].shape, (6, 3, 2, 2))
