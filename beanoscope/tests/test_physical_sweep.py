"""Exercise the physical capture path with all external devices replaced."""

import json
import tempfile
import threading
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from app import Instrument, curve
from physical_sweep import (
    OpticalLease,
    plan,
    validate_counters,
    validate_frames,
    wait_for_burst_readers,
)
from sources import Simulation


def request(purpose="electrical", **options):
    return {
        "purpose": purpose,
        "name": "Bench trial",
        "sweep": {
            "frames": 2,
            "repeats": 2,
            "step": 40,
            "start": -40,
            "end": 320,
            **options,
        },
    }


class PhysicalSweepTests(unittest.TestCase):
    def test_completed_burst_can_spend_driver_timeout_closing(self):
        clock = 0.0

        def advance(seconds):
            nonlocal clock
            clock += seconds

        reader = Mock(returncode=0)
        reader.poll.side_effect = lambda: None if clock < 2.6 else 0
        log = Mock()
        log.read_text.return_value = "cap dqbuf:\n" * 3
        devices = {
            "CamL": SimpleNamespace(controls={"override_capture_timeout_ms": 2500})
        }
        with (
            patch("physical_sweep.time.monotonic", lambda: clock),
            patch("physical_sweep.time.sleep", advance),
        ):
            wait_for_burst_readers(
                {"CamL": reader}, {"CamL": log}, devices, 3, 22223, Mock()
            )
            self.assertGreaterEqual(clock, 2.6)
            clock = 0.0
            log.read_text.return_value = "cap dqbuf:\n" * 2
            with self.assertRaisesRegex(ValueError, "Missing RAW frames from CamL"):
                wait_for_burst_readers(
                    {"CamL": reader}, {"CamL": log}, devices, 3, 22223, Mock()
                )
            self.assertLess(clock, 2.6)

    def test_timing_plan_and_limits(self):
        for method in ("start", "end", "direct"):
            body = request(method=method)
            body.update(shutter_delay=1.5, shutter_extra=14.26)
            s, _, offsets, duration, period = plan(body)
            self.assertEqual(period, 22223)
            self.assertAlmostEqual(duration, 500.26)
            electrical = (
                offsets - s.shutter_delay - (duration if method == "end" else 0)
            )
            np.testing.assert_allclose(electrical, electrical.round())
        for body in (
            request(frames=16),
            request(step=1, frames=4),
            request(method="start") | {"exposure": 40},
            request() | {"hz": 45.01},
            request() | {"pulse": 201},
            request() | {"roi": [0, 0, 0, 0]},
        ):
            with self.assertRaises(ValueError):
                plan(body)

    def test_frame_and_counter_evidence(self):
        def line(seq, time_us):
            return f"cap dqbuf: 0 seq: {seq} bytesused: 64 ts: 8.{time_us:06d} (ts-monotonic, ts-src-eof)"

        good = [line(11, 0), line(12, 22223), line(13, 44446)]
        records = validate_frames("\n".join(good), 64, 3, 22223)
        np.testing.assert_array_equal(records[:, 0], [11, 12, 13])
        for bad in (
            good[:-1],
            [good[0], good[0], good[2]],
            [good[0], good[1], line(13, 66669)],
            [good[0].replace("64", "62"), *good[1:]],
            [good[0] + " error", *good[1:]],
        ):
            with self.assertRaises(ValueError):
                validate_frames("\n".join(bad), 64, 3, 22223)
        before = dict(
            timestamp_us=1010, paired=99, high_speed=100, led_left=105, led_right=105
        )
        after = dict(
            timestamp_us=77000, paired=102, high_speed=100, led_left=108, led_right=108
        )
        cmd = dict(cycles=3, lamp_us=180, point=2)
        validate_counters(before, after, cmd)
        for changes in (
            {"timestamp_us": 10},
            {"paired": 101},
            {"high_speed": 101},
            {"led_right": 107},
        ):
            with self.assertRaises(ValueError):
                validate_counters(before, after | changes, cmd)

    def test_lost_arm_ack_releases_only_own_session(self):
        lease = OpticalLease("http://localhost", lambda: False)
        with patch.object(lease, "api", side_effect=[OSError("lost reply"), {}]) as api:
            with self.assertRaises(OSError):
                with lease:
                    self.fail("An unacknowledged ARM must not proceed")
        self.assertEqual(
            [c.args[0] for c in api.call_args_list], ["optics/arm", "optics/release"]
        )

    def test_capture_reconstruction_and_single_use_arm(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            config = Path(root) / "station.json"
            config.write_text(
                json.dumps(
                    dict(calibration_pack=root, data_root=root, controller_url="unused")
                )
            )
            inst = Instrument(Simulation(), root, optical_config=config)
            inst.optical_status = Mock(return_value={"supported": True, "busy": False})
            with self.assertRaisesRegex(ValueError, "Commission electrical"):
                inst.prepare_optical(request("illuminated"))
            gate = stack.enter_context(
                patch(
                    "beanoflight.machine_jobs.camera_access.idle_camera_reservation",
                    return_value=nullcontext(),
                )
            )
            stack.enter_context(
                patch("physical_sweep.external_trigger_enabled", return_value=True)
            )
            stack.enter_context(
                patch("beanofastcap.calibration_pack.CalibrationPack.load")
            )
            stack.enter_context(
                patch(
                    "physical_sweep.RawSource",
                    return_value=SimpleNamespace(profiles={}, info={}),
                )
            )
            stack.enter_context(
                patch("diagnostic.fixed_camera_controls", return_value=nullcontext({}))
            )
            stack.enter_context(
                patch(
                    "physical_sweep.OpticalLease",
                    return_value=nullcontext(
                        SimpleNamespace(firmware="test-stand-in", check=lambda: None)
                    ),
                )
            )
            commands = []

            def capture(folder, source, devices, lease, cmd, s):
                commands.append(cmd)
                start = cmd["camera_delay_us"] - cmd["lamp_delay_us"]
                energy = max(
                    0,
                    min(start + cmd["low_us"] + s.shutter_extra, cmd["lamp_us"])
                    - max(start, 0),
                )
                shape = (2, s.rows, s.cols, 3)
                values = np.full((cmd["cycles"] - 1, *shape), 10 + energy, dtype="f4")
                return (
                    values,
                    np.zeros(shape, dtype=bool),
                    np.zeros((cmd["cycles"], 2, 2), dtype="i8"),
                    {"command": cmd},
                )

            stack.enter_context(patch("physical_sweep.read_point", side_effect=capture))
            token = inst.prepare_optical(request())["token"]
            gate.assert_not_called()
            with self.assertRaisesRegex(ValueError, "confirmation"):
                inst.start_optical({"token": token})
            inst.start_optical({"token": token, "armed": True})
            inst.worker.join(10)
            self.assertEqual(inst.task["state"], "complete", inst.task)
            with self.assertRaisesRegex(ValueError, "fresh"):
                inst.start_optical({"token": token, "armed": True})
            self.assertEqual([c["point"] for c in commands], list(range(1, 23)))
            self.assertEqual(
                [c["point"] for c in commands if c["lamp_us"] == 0], [1, 12]
            )
            key = inst.task["id"]
            meta = inst.store.get(key)["metadata"]
            self.assertIsNone(meta["effective_resolution_us"])
            self.assertIsNone(meta["actual_exposure_us"])
            self.assertEqual(meta["purpose"], "electrical")
            self.assertEqual(meta["burst_records"][1]["index"], 0)
            self.assertEqual(meta["burst_records"][12]["index"], 9)
            signal = curve(inst.store, key, 1, 3, 4, 2)
            np.testing.assert_allclose(signal["slope"][2:5], 1, atol=0.005)
            updated = inst.reprocess({"id": key, "smooth": 3})["id"]
            with inst.store.arrays(updated) as data:
                self.assertEqual(data["burst_frame_records"].shape, (22, 3, 2, 2))
                self.assertNotIn("jitter_truth_us", data)
                self.assertEqual(len(np.unique(data["event_ids"][:, :, 0])), 40)

    def test_operator_disconnect_stops_without_publishing(self):
        with tempfile.TemporaryDirectory() as root:
            inst = Instrument(Simulation(), root, optical_config=Path(root))
            inst.optical_status = Mock(return_value={"supported": True, "busy": False})
            ready, expire = threading.Event(), threading.Event()

            def wait(config, body, cancel, progress):
                ready.set()
                expire.wait(3)
                if cancel():
                    raise InterruptedError()
                raise AssertionError("Missing operator heartbeat was ignored")

            with patch("physical_sweep.acquire", side_effect=wait):
                token = inst.prepare_optical(request("camera_only"))["token"]
                inst.start_optical({"armed": True, "token": token})
                self.assertTrue(ready.wait(2))
                inst.browser_deadline = 0
                expire.set()
                inst.worker.join(3)
            self.assertEqual(inst.task["state"], "stopped")
            self.assertEqual(inst.store.list(), [])
