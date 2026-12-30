"""Process locks for machine-job admission and an idle-station camera diagnostic."""
from contextlib import ExitStack, closing, contextmanager
import fcntl
import sqlite3


def _locked(stack, path, mode, message, *, existing=False):
    handle = stack.enter_context(path.open("r+" if existing else "a+"))
    try:
        fcntl.flock(handle, mode | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ValueError(message) from exc


def manager_locks(root):
    with ExitStack() as stack:
        _locked(stack, root / "manager.lock", fcntl.LOCK_EX, "Another machine job service is running")
        # Older job managers and console-only diagnostics hold this lock exclusively.
        _locked(stack, root / "service.lock", fcntl.LOCK_SH, "Station is reserved for diagnostics")
        return stack.pop_all()


@contextmanager
def job_admission(root):
    with ExitStack() as stack:
        _locked(stack, root / "camera-session.lock", fcntl.LOCK_SH,
                "BeanoScope Live is using the cameras. End the camera session before starting a job.")
        yield


def idle_camera_reservation(root):
    with ExitStack() as stack:
        _locked(stack, root / "service.lock", fcntl.LOCK_SH,
                "An exclusive diagnostic or an older job service owns the station", existing=True)
        _locked(stack, root / "camera-session.lock", fcntl.LOCK_EX, "Another camera session or job is starting")
        # Job creation commits its starting row before releasing the admission lock.
        # The runner posts its terminal state after hardware cleanup.
        uri = (root / "journal.sqlite").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            active = db.execute("SELECT 1 FROM jobs WHERE state NOT IN ('completed','failed') LIMIT 1").fetchone()
            if active:
                raise ValueError("A sorting job is active. Wait for it to finish before starting Live.")
        return stack.pop_all()
