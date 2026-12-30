"""Pi-side scheduled camera handoff and desktop lifetime for BeanoSort."""
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace

from capture_core import ROOT, find_camera
from controller import CameraController, ControlError, DEFAULTS, validate_settings


def close_local_clients():
    """Retire previous copies of the Pi app connected to its default listener."""
    closed = []
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != os.getuid() or not (proc/'exe').samefile(sys.executable):
                continue
            handle = os.pidfd_open(int(proc.name))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        try:
            args = (proc/'cmdline').read_bytes().decode(errors='surrogateescape').rstrip('\0').split('\0')
            if len(args)<2 or Path(args[1]).name != 'fastcam.py' or not (proc/'cwd'/args[1]).samefile(ROOT/'fastcam.py'):
                continue
            target = 'http://127.0.0.1:8765'
            for i,arg in enumerate(args[2:],2):
                if arg == '--connect': target = args[i+1] if len(args)>i+1 else ''
                elif arg.startswith('--connect='): target = arg.partition('=')[2]
            if target.rstrip('/') not in ('http://127.0.0.1:8765','http://localhost:8765'):
                continue
            signal.pidfd_send_signal(handle, signal.SIGTERM)
            if not select.select([handle], [], [], 4)[0]:
                raise ControlError(f'Previous FastCamUSB client {proc.name} did not close.')
            closed.append(int(proc.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
        finally:
            os.close(handle)
    return closed


def release_native_readers(device):
    """Only terminate an owned FastCam native reader holding this particular camera."""
    result = subprocess.run(['fuser', str(device)], capture_output=True, text=True, timeout=3)
    if result.returncode == 1 and not result.stderr.strip():
        return
    if result.returncode != 0:
        raise ControlError('Cannot identify FastCamUSB device owners: ' + result.stderr.strip())
    for pid in map(int, result.stdout.split()):
        proc = Path('/proc', str(pid))
        try:
            handle = os.pidfd_open(pid)
        except ProcessLookupError:
            continue
        try:
            if proc.stat().st_uid != os.getuid() or not (proc/'exe').samefile(ROOT/'capture'):
                raise ControlError(f'{device} is held by {(proc/"comm").read_text().strip()} (PID {pid}). Close its camera session.')
            signal.pidfd_send_signal(handle, signal.SIGTERM)
            if not select.select([handle], [], [], 2)[0]:
                raise ControlError(f'FastCamUSB reader {pid} did not release {device}.')
        except (FileNotFoundError, ProcessLookupError):
            continue
        finally:
            os.close(handle)


class JobWindow:
    def __init__(self):
        self.ready = False
        self.reader, writer = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            self.process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(writer)],
                                            cwd=ROOT, pass_fds=(writer,))
        except BaseException:
            os.close(self.reader)
            raise
        finally:
            os.close(writer)

    def state(self):
        if self.process.poll() is not None:
            return 'closed'
        if not self.ready:
            try:
                self.ready = os.read(self.reader, 1) == b'1'
            except BlockingIOError:
                pass
        return 'open' if self.ready else 'opening'

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        os.close(self.reader)


class JobCameraController(CameraController):
    def __init__(self, settings_path=None):
        super().__init__(settings_path)
        self.job_id = None
        self.window = None
        self.handoff = None
        self.open_lock = threading.Lock()

    def status(self):
        with self.lock:
            status = super().status()
            status['job_session'] = {'id': self.job_id,
                                     'desktop': self.window.state() if self.window else 'closed',
                                     'handoff': self.handoff}
            return status

    def _release_window(self):
        if self.window:
            self.window.close()
            self.window = None
        self.job_id = None

    def configure(self, patch):
        with self.lock:
            if self.job_id and patch.keys() - {'preview_fps','disable_preview','disable_preview_during_recording'}:
                raise ControlError('BeanoSort owns the scheduled camera settings.')
            return super().configure(patch)

    def _open_job(self, job_id, settings, previous_clients):
        if self.job_id == job_id:
            if settings != self.settings:
                raise ControlError('This job already opened with different camera settings.')
            return self.status()
        previous = super().status()
        prior_writer = self.recorder if self._recording() else None
        self._stop_camera()
        self._release_window()
        if prior_writer:
            prior_writer.thread.join(timeout=15)
            if prior_writer.running or not prior_writer.finalized or prior_writer.error:
                raise ControlError('Previous recording did not finalize cleanly. Check ' + str(prior_writer.path))
        release_native_readers(settings['device'] or find_camera())
        self.handoff = {'previous_state': previous['state'],
                        'closed_clients': previous_clients,
                        'previous_recording': str(prior_writer.path) if prior_writer else None}
        super().configure(settings)
        self.job_id = job_id
        try:
            self._start()
            self.window = JobWindow()
            return self.status()
        except BaseException:
            self._stop_camera()
            self._release_window()
            raise

    def command(self, action, **options):
        owner = options.pop('job_id', None)
        if action in ('job_open','job_close') and (not isinstance(owner,str) or
                not owner.startswith('beanosort-job:') or len(owner)>150):
            raise ControlError('A BeanoSort job identity is required.', 400)
        if action == 'job_open':
            settings = options.get('settings')
            if not isinstance(settings,dict) or set(settings)!=DEFAULTS.keys():
                raise ControlError('A complete scheduled camera configuration is required.', 400)
            settings = validate_settings(settings)
            with self.open_lock:
                # A standalone headless client sends STOP while exiting. Let its
                # HTTP request finish before opening the replacement session.
                previous_clients = close_local_clients() if self.job_id != owner else []
                with self.lock:
                    if self.closed:raise ControlError('Camera service is shutting down.', 503)
                    return self._open_job(owner, settings, previous_clients)
        if action == 'job_close':
            with self.open_lock, self.lock:
                if self.job_id == owner:
                    self._stop_camera()
                    self._release_window()
                return self.status()
        with self.lock:
            if owner is not None and self.job_id != owner:
                raise ControlError('This camera job is no longer active.')
            if self.job_id and owner != self.job_id and action in ('start','start_camera','record','arm'):
                raise ControlError('BeanoSort owns the scheduled camera session.')
            result = super().command(action, **options)
            if action == 'stop_camera' and self.job_id:
                self._release_window()
                return self.status()
            return result

    def close(self):
        with self.lock:
            try:
                super().close()
            finally:
                self._release_window()


def desktop_main(fd):
    # The GTK idle callback runs after the original window's show_all(). The GUI
    # remains a client of the listener and its preview controls work as usual.
    from gi.repository import GLib
    from fastcam import run_preview
    def shown():
        os.write(fd, b'1')
        os.close(fd)
        return False
    GLib.idle_add(shown)
    return run_preview(SimpleNamespace(no_start=True))


if __name__ == '__main__':
    raise SystemExit(desktop_main(int(sys.argv[1])))
