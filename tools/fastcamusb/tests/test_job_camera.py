"""Use a staged standalone Pi app with a fake stream and desktop."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(os.getenv('FASTCAMUSB_TEST_APP'), 'requires staged FastCamUSB app')
class JobCameraTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.environ['FASTCAMUSB_TEST_APP'])
        self.addCleanup(sys.path.pop, 0)
        import job_camera as module
        self.module = module
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.camera = module.JobCameraController(Path(temp.name)/'settings.json')
        self.owner = 'beanosort-job:a'
        self.settings = dict(self.camera.settings, device='/dev/fake', disable_preview=True)
        self.window = Mock()
        self.window.state.return_value = 'open'
        self.closed_clients = self.patch('close_local_clients', return_value=[55])
        self.release = self.patch('release_native_readers')
        self.new_window = self.patch('JobWindow', return_value=self.window)
        self.start = self.enter(patch.object(self.camera, '_start'))
        self.stop = self.enter(patch.object(self.camera, '_stop_camera'))
        self.previous = {'state':'disarmed'}
        self.enter(patch.object(module.CameraController, 'status', side_effect=lambda: dict(self.previous)))

    def enter(self, mock_patch):
        result = mock_patch.start()
        self.addCleanup(mock_patch.stop)
        return result

    def patch(self, name, **kw):
        return self.enter(patch.object(self.module, name, **kw))

    def open(self):
        return self.camera.command('job_open', job_id=self.owner, settings=self.settings)

    def test_preview_off_still_opens_one_window_and_closes_it_only_for_owner(self):
        self.assertEqual(self.open()['job_session']['desktop'], 'open')
        self.assertEqual(self.open()['job_session']['handoff']['closed_clients'], [55])
        self.new_window.assert_called_once()
        self.release.assert_called_once_with('/dev/fake')
        self.closed_clients.assert_called_once()
        with self.assertRaises(self.module.ControlError):self.camera.command('arm')
        self.camera.command('job_close', job_id='beanosort-job:old')
        self.window.close.assert_not_called()
        self.camera.command('job_close', job_id=self.owner)
        self.assertEqual(self.camera.status()['job_session']['desktop'], 'closed')
        self.window.close.assert_called_once()
        self.assertEqual(self.stop.call_count, 2)

    def test_existing_writer_must_finish_before_starting_the_next_session(self):
        writer = self.camera.recorder = Mock(running=True, finalized=False, error=None, path='/previous.avi')
        with self.assertRaisesRegex(self.module.ControlError,'finalize'):
            self.open()
        self.start.assert_not_called()
        def finish(**kw):
            writer.running=False
            writer.finalized=True
        writer.thread.join.side_effect=finish
        result=self.open()
        self.assertEqual(result['job_session']['handoff']['previous_recording'],'/previous.avi')
        self.start.assert_called_once()

    def test_foreign_device_holder_fails_before_new_session(self):
        self.release.side_effect=self.module.ControlError('other camera reader')
        with self.assertRaisesRegex(self.module.ControlError,'other camera reader'):self.open()
        self.new_window.assert_not_called()
        self.assertIsNone(self.camera.job_id)
