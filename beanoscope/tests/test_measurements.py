import fcntl
import json
import struct
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from app import Instrument, curve
from optics import (
    Settings,
    cell_statistics,
    crop_edges,
    grid_frame,
    signal_energy,
    spatial,
)
from sources import CAMERAS, Acquisition, Diagnostic, Simulation
from sweep import characteristics, derivative, prepare, simulate


class NativeMeasurementTests(unittest.TestCase):
    def test_bayer_all_patterns_and_padded_unit_values(self):
        from beanofastcap.calibration import CFA_POSITIONS, decode_payload

        for pattern, positions in CFA_POSITIONS.items():
            words = np.empty((8, 14), dtype="<u2")
            words[:] = 65535
            for name, (y, x) in positions.items():
                words[y::2, x:12:2] = {"R": 1701, "G1": 500, "G2": 700, "B": 4095}[
                    name
                ] << 4
            mosaic = decode_payload(
                words.tobytes(),
                {
                    "capture": {
                        "height": 8,
                        "width": 12,
                        "bit_shift": 4,
                        "bytes_per_line": 28,
                    }
                },
            )
            rgb, sat, _preview, cut = grid_frame(
                mosaic, pattern, 4095, replace(Settings(), rows=2, cols=3)
            )
            np.testing.assert_array_equal(rgb[0, 0], [1701, 600, 4095])
            np.testing.assert_allclose(sat, 0.25)
            self.assertEqual(cell_statistics(cut, 2, 3, 0, 2)["pixel_count"], 16)

    def test_roi_preserves_phase_and_rejects_small_regions(self):
        self.assertEqual(
            crop_edges(
                (20, 24),
                replace(Settings(), rows=2, cols=3, roi=(0.15, 0.15, 0.85, 0.85)),
            ),
            (2, 2, 20, 16),
        )
        with self.assertRaises(ValueError):
            crop_edges((8, 8), Settings())

    def test_invalid_numeric_inputs_and_reversed_roi(self):
        for change in (
            {"hz": float("nan")},
            {"cols": 3.5},
            {"drop": True},
            {"roi": [1, 0, 0, 1]},
            {"sensor": "x"},
        ):
            with self.assertRaises(ValueError):
                Settings.parse(change)


class WaveformTests(unittest.TestCase):
    def setUp(self):
        self.s = replace(
            Settings(),
            cols=2,
            rows=2,
            exposure=500,
            noise=0,
            jitter=0,
            drift=0,
            bank="neutral",
        )
        self.plan = {"frames": 3, "repeats": 2, "step": 2, "smooth": 5}

    def test_reconstruction_against_independent_optical_truth_both_edges(self):
        # Use the analytical instantaneous intensity, independent of integral/differentiation code.
        outputs = []
        for method in ("start", "end"):
            meta, a = simulate(self.s, self.plan | {"method": method})
            t = a["time"]
            inside = (t > 4) & (t < 196)
            k = self.s.sag / self.s.pulse
            r = self.s.rise
            expected = (1 - np.exp(-t[inside] / r)) * (
                1 - k * t[inside]
            ) + self.s.overshoot * (
                np.exp(-t[inside] / (2 * r)) - np.exp(-t[inside] / r)
            )
            expected *= spatial(0.25, 0.25, self.s, 0, 0, 0)
            got = a["slope"][inside, 0, 0, 0, 0]
            np.testing.assert_allclose(got, expected, atol=0.28, rtol=0.03)
            after = (t > 205) & (t < 239)
            expected_tail = (
                spatial(0.25, 0.25, self.s, 0, 0, 0)
                * (1 - k * self.s.pulse)
                * np.exp(-(t[after] - self.s.pulse) / self.s.fall)
            )
            np.testing.assert_allclose(
                a["slope"][after, 0, 0, 0, 0], expected_tail, atol=0.27
            )
            self.assertIsNone(meta["effective_resolution_us"])
            outputs.append(a["smooth"][inside, 0, 0, 0, 0].mean())
        self.assertAlmostEqual(*outputs, delta=0.08)

    def test_direct_is_integral_not_instantaneous(self):
        s = replace(self.s, exposure=30)
        m, a = simulate(s, self.plan | {"method": "direct"})
        self.assertNotIn("slope", a)
        i = np.argmin(abs(a["time"] - 60))
        t = a["time"][i]
        expected = spatial(0.25, 0.25, s, 0, 0, 0) * (
            signal_energy(t + m["actual_exposure_us"], s, 0, 0)
            - signal_energy(t, s, 0, 0)
        )
        self.assertAlmostEqual(a["energy"][i, 0, 0, 0, 0], expected, delta=0.51)

    def test_exposure_windows_and_submicrosecond_rejection(self):
        for s, p in [
            (replace(self.s, exposure=30), {}),
            (replace(self.s, exposure=30), {"method": "start"}),
            (self.s, {"step": 0.25}),
            (replace(self.s, hz=120, exposure=5000), {"start": -5000, "end": -4500}),
        ]:
            with self.assertRaises(ValueError):
                prepare(s, p)
        _, t, _T = prepare(replace(self.s, shutter_delay=0.4), {})
        np.testing.assert_allclose(np.diff(t), 5)
        self.assertNotEqual(t[0], -40)

    def test_irregular_times_and_missing_neighbours(self):
        t = np.array([0.0, 1.0, 3.0, 4.0, 8.0])
        y = t**2
        slope, sd = derivative(t, y, np.ones(5), 1)
        np.testing.assert_allclose(slope[1:-1], 2 * t[1:-1])
        self.assertTrue(np.all(sd[1:-1] > 0))
        y[2] = np.nan
        self.assertTrue(np.isnan(derivative(t, y, y, 1)[0]).all())

    def test_saturation_invalidates_only_affected_regions(self):
        _m, a = simulate(replace(self.s, brightness=100), self.plan)
        self.assertTrue(a["saturated"].any())
        self.assertTrue(np.isnan(a["energy"][a["saturated"]]).all())
        self.assertTrue(np.isfinite(a["energy"][~a["saturated"]]).any())
        self.assertTrue(np.nanmax(a["raw"]) <= 4095)

    def test_lost_frames_random_order_and_reproducibility(self):
        s = replace(self.s, noise=3, jitter=1, drop=0.3, drift=0.04, bank="both")
        m, a = simulate(s, self.plan | {"order": "random"})
        _m2, b = simulate(s, self.plan | {"order": "random"})
        self.assertGreater(m["missing_camera_frames"], 0)
        np.testing.assert_equal(a["raw"], b["raw"])
        for c in (0, 1):
            ids = a["event_ids"][:, :, c]
            ids = ids[ids > 0]
            self.assertEqual(len(set(ids)), len(ids))
        np.testing.assert_equal(
            a["counts"][:, :, 0, 0, 0], (a["event_ids"] > 0).sum(axis=1)
        )
        self.assertTrue(np.nanmax(a["slope_se"]) > 0)

    def test_rectangular_pulse_edge_metrics_and_ambient(self):
        t = np.arange(-50.0, 351.0)
        y = np.zeros_like(t)
        y[(t >= 0) & (t <= 200)] = 10
        m = characteristics(t, y, 200)
        self.assertAlmostEqual(m["fwhm_us"], 201)
        self.assertAlmostEqual(m["rise_us"], 0.8)
        a = simulate(self.s, self.plan)[1]
        b = simulate(replace(self.s, ambient=0.26), self.plan)[1]
        np.testing.assert_allclose(a["energy"], b["energy"], atol=1.1)

    def test_smoothing_broadens_edges_and_unavailable_metrics(self):
        t = np.arange(-20.0, 151.0)
        integral = np.clip(t, 0, 100)
        small = derivative(t, integral, integral * 0)[0]
        wide = derivative(t, integral, integral * 0, 9)[0]
        self.assertGreater(
            characteristics(t, wide, 100)["rise_us"],
            characteristics(t, small, 100)["rise_us"],
        )
        wide[10] = np.nan
        self.assertIsNone(characteristics(t, wide, 100)["rise_us"])

    def test_exponential_sag_matches_independent_instantaneous_model(self):
        s = replace(self.s, sag=0.55, sag_shape="exponential", overshoot=0.38)
        t = np.array([2.0, 30.0, 60.0, 135.0, 190.0])
        slope = (
            signal_energy(t + 0.001, s, 0, 0) - signal_energy(t - 0.001, s, 0, 0)
        ) / 0.002
        actual = (1 - np.exp(-t / s.rise)) * (1 - s.sag) ** (
            t / s.pulse
        ) + s.overshoot * (np.exp(-t / (2 * s.rise)) - np.exp(-t / s.rise))
        np.testing.assert_allclose(slope, actual, rtol=1e-6)

    def test_half_tick_offsets_always_produce_strictly_increasing_edges(self):
        _, t, _ = prepare(
            replace(self.s, shutter_delay=0.5, shutter_extra=14, exposure=500),
            self.plan | {"step": 1},
        )
        np.testing.assert_array_equal(np.diff(t), 1)

    def test_maximum_work_and_cancellation(self):
        with self.assertRaises(ValueError):
            prepare(
                replace(self.s, rows=48, cols=64),
                {"step": 1, "repeats": 10, "frames": 64},
            )
        with self.assertRaises(InterruptedError):
            simulate(self.s, self.plan, cancel=lambda: True)


class InstrumentTests(unittest.TestCase):
    def test_capture_restore_and_exposure_specific_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Instrument(Simulation(), tmp)
            s = replace(Settings(), average=1, rows=2, cols=2)
            scope.configure(asdict(s))
            scope.live()
            key = scope.capture({"name": "Target A", "notes": "test"})["id"]
            np.testing.assert_allclose(scope.live()["cameras"]["CamL"]["difference"], 0)
            scope.configure(asdict(replace(s, bank="off")))
            dark = scope.capture({"kind": "ambient", "confirmed": True})["id"]
            scope.configure(asdict(s))
            self.assertEqual(scope.live()["baseline"], dark)
            scope.configure(asdict(replace(s, exposure=80)))
            self.assertIsNone(scope.live()["baseline"])
            with self.assertRaises(ValueError):
                scope.use(key)
            reopened = Instrument(Simulation(), tmp)
            reopened.configure(asdict(s))
            reopened.use(key)
            self.assertEqual(
                reopened.store.get(key)["metadata"]["source"], "simulation"
            )
            with self.assertRaises(ValueError):
                reopened.capture({"kind": "dark", "confirmed": True})

    def test_sweep_history_curve_and_missing_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Instrument(Simulation(), tmp)
            scope.configure(asdict(replace(Settings(), rows=2, cols=3)))
            scope.start(
                {
                    "sweep": {"frames": 2, "repeats": 1, "step": 10},
                    "equipment": {"label": "bench"},
                }
            )
            scope.worker.join(5)
            self.assertEqual(scope.task["state"], "complete")
            key = scope.task["id"]
            r = curve(scope.store, key, 0, -1, -1, 1)
            self.assertIn("metrics", r)
            self.assertEqual(len(r["energy"]), 37)
            with self.assertRaises(ValueError):
                curve(scope.store, key, 0, 3, 3, 0)
            scope.store.edit(key, "New name", "Changed notes")
            self.assertEqual(scope.store.list("Changed")[0]["name"], "New name")

    def test_reprocessing_preserves_raw_measurements_and_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            inst = Instrument(Simulation(), tmp)
            inst.configure(asdict(replace(Settings(), rows=1, cols=1)))
            inst.start({"sweep": {"frames": 2, "repeats": 1, "step": 10}})
            inst.worker.join(5)
            parent = inst.task["id"]
            child = inst.reprocess({"id": parent, "smooth": 7})["id"]
            self.assertEqual(
                inst.store.get(child)["metadata"]["reprocessed_from"], parent
            )
            with inst.store.arrays(parent) as old, inst.store.arrays(child) as new:
                np.testing.assert_array_equal(old["raw"], new["raw"])
                self.assertFalse(
                    np.allclose(old["smooth"], new["smooth"], equal_nan=True)
                )

    def test_stale_window_must_be_refilled(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Instrument(Simulation(), tmp)
            scope.configure(asdict(replace(Settings(), average=2, rows=1, cols=1)))
            with patch("sources.time.monotonic", return_value=20):
                scope.live()
            with patch("sources.time.monotonic", return_value=24):
                self.assertEqual(scope.live()["cameras"]["CamL"]["window"], 1)
                with self.assertRaisesRegex(ValueError, "full, fresh"):
                    scope.capture({})

    def test_real_interlock_sequence_and_stale_region(self):
        try:
            from beanoflight.live_source import SharedRawRegion

            self.assertTrue(callable(SharedRawRegion))
        except ModuleNotFoundError as exc:
            self.skipTest(f"BeanoFlight camera runtime unavailable: {exc}")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "machine.json"
            config.write_text(json.dumps({"data_root": tmp}))
            lock = root / "service.lock"
            lock.touch()
            paths = []

            def write(path, n):
                payload = np.full((8, 8), n, dtype="<u2").tobytes()
                with path.open("r+b" if path.exists() else "wb") as out:
                    out.write(
                        struct.pack(
                            "<8s6I4Q",
                            b"BFCAP01",
                            1,
                            64,
                            8,
                            8,
                            16,
                            len(payload),
                            2 * n,
                            n,
                            n * 1000,
                            len(payload),
                        )
                        + payload
                    )

            for k in CAMERAS:
                (root / k).mkdir()
                (root / k / "profile.json").write_text(
                    json.dumps(
                        {
                            "capture": {
                                "height": 8,
                                "width": 8,
                                "bytes_per_line": 16,
                                "cfa": "RGGB",
                                "decoded_white_level": 4095,
                            },
                            "calibration": {},
                        }
                    )
                )
                path = root / (k + ".shm")
                write(path, 10)
                paths.append(path)
            with lock.open("r+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    Diagnostic(root, paths, config, True)
            with self.assertRaises(ValueError):
                Diagnostic(root, paths, config, False)
            source = Diagnostic(root, paths, config, True)
            try:
                acq = Acquisition(
                    source, replace(Settings(), cols=2, rows=2, average=1)
                )
                with patch("sources.time.monotonic", return_value=20):
                    self.assertEqual(acq.sample(), {})
                for p in paths:
                    write(p, 11)
                with patch("sources.time.monotonic", return_value=21):
                    self.assertFalse(acq.sample()["CamL"]["stale"])
                with patch("sources.time.monotonic", return_value=24):
                    self.assertTrue(acq.sample()["CamL"]["stale"])
                write(paths[0], 1)
                with self.assertRaisesRegex(ValueError, "restarted"):
                    source.read(acq.s)
            finally:
                source.close()
            with lock.open("r+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


class CameraSetupTests(unittest.TestCase):
    def test_failed_camera_configuration_restores_both_controls_and_releases_lock(self):
        from contextlib import ExitStack
        from types import SimpleNamespace

        from beanofastcap.cameras import CameraReadError, CameraState
        from diagnostic import NativeDiagnostic

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            config = root / "machine.json"
            config.write_text(json.dumps({"data_root": tmp}))
            lock = root / "service.lock"
            lock.touch()
            devices = {}
            for k in CAMERAS:
                devices[k] = root / (k + ".video")
                (root / k).mkdir()
                profile = {
                    "camera": {"stable_identity": k},
                    "capture": {
                        "width": 16,
                        "height": 16,
                        "bytes_per_line": 32,
                        "controls": {
                            "frame_rate_hz": 60,
                            "v4l2_exposure": 799,
                            "gain": 1,
                        },
                    },
                    "calibration": {},
                }
                (root / k / "profile.json").write_text(json.dumps(profile))
            controls = {
                "gain": 1,
                "exposure": 799,
                "override_enable": 1,
                "bypass_mode": 0,
                "frame_rate": 60000000,
                "preferred_stride": 32,
                "override_capture_timeout_ms": 2500,
            }

            strides = dict.fromkeys(devices.values(), 40)

            def read(device):
                return CameraState(
                    device, "fake", device.name, 16, 16, "RG10",
                    strides[device], 16 * strides[device], 60, controls
                )

            def configure(device, **settings):
                strides[device] = settings["stride"]
                if device == devices["CamR"]:
                    raise CameraReadError("test write failure")

            def command(args, **kwargs):
                if args[0] == "fuser":
                    return SimpleNamespace(returncode=1, stderr=b"")
                self.assertEqual(args[-1], "--set-fmt-video=width=16,height=16,pixelformat=RG10,bytesperline=40")
                strides[Path(args[2])] = 40
                return SimpleNamespace(returncode=0, stderr=b"")

            stack.enter_context(patch("diagnostic.CalibrationPack.load"))
            stack.enter_context(
                patch("diagnostic.cameras.discover_imx296", return_value=devices)
            )
            stack.enter_context(
                patch("diagnostic.cameras.read_camera_state", side_effect=read)
            )
            stack.enter_context(
                patch(
                    "diagnostic.subprocess.run",
                    side_effect=command,
                )
            )
            stack.enter_context(
                patch(
                    "diagnostic.cameras.configure_structural_controls",
                    side_effect=configure,
                )
            )
            restore = stack.enter_context(
                patch("diagnostic.cameras.restore_structural_controls")
            )
            child = stack.enter_context(patch("diagnostic.subprocess.Popen"))
            with self.assertRaisesRegex(CameraReadError, "test write failure"):
                NativeDiagnostic(root, config, True, 10)
            self.assertEqual(
                [args.args[0] for args in restore.call_args_list],
                [devices["CamR"], devices["CamL"]],
            )
            child.assert_not_called()
            self.assertEqual(list(strides.values()), [40, 40])
            with lock.open("r+") as file:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
