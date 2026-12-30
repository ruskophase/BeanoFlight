"""Exercise the persistent reader processes, pipes and per-point association without hardware."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from physical_sweep import plan
from sources import CAMERAS
from stream_sweep import StereoStream, quiet_counters

# This stand-in emits the same two independent channels as v4l2-ctl: a RAW byte
# stream and separate driver metadata. Point numbers are never in the metadata.
DRIVER = """
import json, os, sys, time
from pathlib import Path
folder = Path(os.environ['BENCH_TEST_FOLDER'])
key = sys.argv[sys.argv.index('-d')+1]
out = open(next(arg.split('=',1)[1] for arg in sys.argv if arg.startswith('--stream-to=')), 'wb', buffering=0)
print('VIDIOC_STREAMON returned 0', flush=True)
seq = prev = 0
while True:
    if (folder/'command').exists():
        cmd = json.loads((folder/'command').read_text())
        if cmd['point'] != prev:
            prev = cmd['point']
            fault = cmd.get('fault') if prev == 2 and key == 'CamR' else ''
            seq += int(fault == 'sequence')
            for i in range(cmd['cycles'] + int(fault == 'extra') - int(fault == 'missing')):
                tick = prev*1000000 + i*cmd['period_us'] + (8 if fault == 'stereo' else 0)
                print(f'cap dqbuf: 0 seq: {seq} bytesused: 64 ts: {tick//1000000}.{tick%1000000:06d} (ts-monotonic, ts-src-eof)', flush=True)
                out.write(bytes([prev*10+i])*64)
                seq += 1
    time.sleep(.002)
"""


class PersistentTests(unittest.TestCase):
    def capture(self, fault=None):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            folder = Path(tmp)
            exe = folder / "v4l2-ctl"
            exe.write_text("#!" + sys.executable + "\n" + DRIVER)
            exe.chmod(0o700)
            stack.enter_context(
                patch.dict(
                    os.environ,
                    PATH=tmp + ":" + os.environ["PATH"],
                    BENCH_TEST_FOLDER=tmp,
                )
            )
            states = {
                key: SimpleNamespace(device=Path(key), size_image=64) for key in CAMERAS
            }
            stack.enter_context(
                patch(
                    "stream_sweep.read_camera_state",
                    side_effect=lambda path: states[path.name],
                )
            )
            counters = {
                "timestamp_us": 1,
                "paired": 0,
                "led_left": 0,
                "led_right": 0,
                "high_speed": 0,
            }

            def api(path, body=None):
                if path == "timing/counters":
                    counters["timestamp_us"] += 1
                    return counters.copy()
                self.assertEqual(path, "optics/burst")
                self.assertEqual(body["lamp_us"], 0)
                pending = folder / "pending"
                pending.write_text(json.dumps(body | {"fault": fault}))
                pending.replace(folder / "command")
                counters["paired"] += body["cycles"]
                return {"scheduled_point": body["point"]}

            lease = SimpleNamespace(api=api, check=lambda: None, session=1)
            stream = StereoStream(folder, states, lease, 3, 2)
            stream.open(stack)
            pids = [cam.proc.pid for cam in stream.cameras.values()]
            settings = SimpleNamespace(rows=1, cols=1)
            source = Mock()
            source.frame.side_effect = lambda key, payload, settings: (
                np.full((1, 1, 3), payload[0]),
                np.zeros((1, 1)),
                None,
                None,
            )
            for p in (1, 2):
                values, clip, records, _ = stream.point(
                    source,
                    {"point": p, "cycles": 3, "period_us": 2000, "lamp_us": 0},
                    settings,
                )
                np.testing.assert_array_equal(
                    records[:, 0, 0], np.arange(3) + (p - 1) * 3
                )
                np.testing.assert_array_equal(
                    values[:, 1, 0, 0, 0], [10 * p + 1, 10 * p + 2]
                )
                self.assertFalse(clip.any())
            stream.finish(2000)
            self.assertEqual([cam.proc.pid for cam in stream.cameras.values()], pids)

    def test_raw_payload_and_sequence_continuity(self):
        self.capture()

    def test_faults_never_shift_measurements_to_the_next_point(self):
        for fault, error in (
            ("sequence", "sequence gap"),
            ("extra", "Extra RAW"),
            ("missing", "Missing RAW"),
            ("stereo", "timestamps differ"),
        ):
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, error):
                self.capture(fault)

    def test_idle_counter_activity_and_mode_validation(self):
        before = {
            "timestamp_us": 1,
            "paired": 3,
            "led_left": 0,
            "led_right": 0,
            "high_speed": 0,
        }
        for delta in (
            {"timestamp_us": 0},
            {"timestamp_us": 2, "paired": 4},
            {"timestamp_us": 2, "led_left": 1},
        ):
            with self.assertRaisesRegex(ValueError, "Unexpected S3"):
                quiet_counters(before, before | delta)
        with self.assertRaisesRegex(ValueError, "camera mode"):
            plan({"camera_mode": "unsupported"})


if __name__ == "__main__":
    unittest.main()
