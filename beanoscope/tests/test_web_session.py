"""Camera-mode lifecycle, job admission and stale browser commands without hardware."""
import fcntl
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import Http, Instrument
from beanoflight.machine_jobs.camera_access import idle_camera_reservation, job_admission, manager_locks
from beanoflight.machine_jobs.store import Store as Jobs
from sources import CAMERAS, Simulation


class CameraStandIn(Simulation):
    kind = "diagnostic RAW"

    def __init__(self):
        super().__init__()
        self.profiles = {k: {"capture": {"height": 192, "width": 256}} for k in CAMERAS}
        self.child = Mock()
        self.child.poll.return_value = None
        self.closed = threading.Event()

    def close(self):
        self.closed.set()


class WebCameraTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.camera = CameraStandIn()
        self.factory = Mock(return_value=self.camera)
        self.scope = Instrument(Simulation(), self.root, self.factory)
        self.addCleanup(self.finish)

    def finish(self):
        with self.scope.lock:
            self.scope.end_live("Test ended")

    def start(self):
        with self.scope.lock:
            return self.scope.switch_mode({"mode": "live", "isolated": True, "duration": 60})

    def test_interlocks_and_idempotent_switch(self):
        with self.assertRaisesRegex(ValueError, "isolation"):
            self.scope.switch_mode({"mode": "live"})
        for duration in (True, 0, 601, 3.5):
            with self.assertRaisesRegex(ValueError, "seconds"):
                self.scope.switch_mode({"mode": "live", "isolated": True, "duration": duration})
        self.scope.worker = Mock()
        self.scope.worker.is_alive.return_value = True
        with self.assertRaisesRegex(ValueError, "sweep"):
            self.start()
        self.scope.worker = None
        self.factory.assert_not_called()
        self.scope.configure({"average": 5})
        self.scope.refid = "previous"
        self.assertEqual(self.start()["source"], "diagnostic RAW")
        self.start()
        self.factory.assert_called_once_with(60)
        self.assertIsNone(self.scope.refid)
        self.assertEqual(set(self.scope.live()["cameras"]), set(CAMERAS))
        self.finish()
        self.assertEqual(self.scope.settings()["source"], "simulation")
        self.assertEqual(self.scope.acq.s.average, 5)
        self.assertTrue(self.camera.closed.is_set())
        self.assertFalse(self.scope.acq.last)

    def test_failed_start_leaves_simulator_usable(self):
        self.factory.side_effect = ValueError("Camera busy")
        with self.assertRaisesRegex(ValueError, "Camera busy"):
            self.start()
        self.assertEqual(self.scope.live()["source"], "simulation")
        self.assertEqual(self.scope.generation, 0)

    def test_exit_and_deadline_release_without_browser(self):
        for code in (4, None):
            self.camera.closed.clear()
            self.start()
            with self.scope.lock:
                self.camera.child.poll.return_value = code
                if code is None:
                    self.scope.live_deadline = time.monotonic() - 1
            self.assertTrue(self.camera.closed.wait(3))
            with self.scope.lock:
                self.assertEqual(self.scope.acq.source.kind, "simulation")
                self.assertTrue(self.scope.mode_message)
            self.camera.child.poll.return_value = None

    def test_incompatible_services_and_competing_job_admission(self):
        jobs = Jobs(self.root / "journal.sqlite")
        with manager_locks(self.root):
            with self.assertRaises(ValueError):
                manager_locks(self.root)
            with job_admission(self.root):
                with self.assertRaises(ValueError):
                    idle_camera_reservation(self.root)
            with idle_camera_reservation(self.root):
                with self.assertRaises(ValueError):
                    with job_admission(self.root):
                        self.fail("Job admitted during camera session")
                with self.assertRaises(ValueError):
                    idle_camera_reservation(self.root)
            with job_admission(self.root):
                jobs.create("x", {})
            with self.assertRaisesRegex(ValueError, "sorting job is active"):
                idle_camera_reservation(self.root)
            jobs.status("x", {"state":"completed"})
            with idle_camera_reservation(self.root):
                pass
        with (self.root / "service.lock").open("r+") as legacy:
            fcntl.flock(legacy, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "exclusive diagnostic"):
                idle_camera_reservation(self.root)

    def test_http_rejects_commands_from_previous_mode(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Http)
        server.instrument = self.scope
        server.allowed_hosts = {"127.0.0.1"}
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        address = "http://127.0.0.1:" + str(server.server_port)
        def post(path, body, generation):
            headers={"Content-Type":"application/json", "X-Scope-Token": self.scope.session,
                     "X-Scope-Generation": str(generation)}
            with urlopen(Request(address+path, json.dumps(body).encode(), headers), timeout=3) as response:
                return json.load(response)
        result = post("/api/mode", {"mode":"live", "duration":60, "isolated":True}, 0)
        self.assertEqual(result["mode"]["source_generation"], 1)
        for path, body in (("/api/mode", {"mode":"simulation"}), ("/api/capture", {})):
            with self.assertRaises(HTTPError) as err:
                post(path, body, 0)
            self.assertEqual(err.exception.code, 409)
        self.assertEqual(post("/api/mode", {"mode":"simulation"}, 1)["source"], "simulation")
