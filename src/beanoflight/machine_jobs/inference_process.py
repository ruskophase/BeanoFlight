"""Resident mock inference isolated from the capture reader's Python runtime."""

from multiprocessing.connection import Connection
import os
import socket
import subprocess
import sys
from types import SimpleNamespace


class ProcessInference:
    """Serial timing-only proxy. No predicted categories cross the socket."""

    def __init__(self, engine_path):
        parent, child = socket.socketpair()
        self.connection = Connection(parent.detach())
        try:
            self.process = subprocess.Popen(
                [sys.executable, '-m', __name__, str(child.fileno()), str(engine_path)],
                pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1'))
        except Exception:
            self.connection.close()
            raise
        finally:
            child.close()
        try:
            self._receive(30, expected='ready')
        except Exception:
            self.close()
            raise

    def _receive(self, timeout=5, *, expected='result'):
        if not self.connection.poll(timeout):
            raise RuntimeError('Mock inference worker exceeded its response bound')
        try:
            kind, value = self.connection.recv()
        except EOFError as exc:
            raise RuntimeError('Mock inference worker exited unexpectedly') from exc
        if kind != expected:
            raise RuntimeError(f'Mock inference worker: {value}')
        return value

    def warm_up(self):
        # Startup acknowledges readiness only after warming the resident engine.
        pass

    def infer(self, left, right):
        self.connection.send((left,right))
        return SimpleNamespace(**self._receive())

    def close(self):
        if self.process.poll() is None:
            try:self.connection.send(None)
            except (BrokenPipeError,OSError):pass
        try:self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill();self.process.wait()
        self.connection.close()


def run_child(fd, engine_path):
    import cv2
    from beanoflight.tensorrt_inference import TensorRTStereoResNet18
    connection = Connection(fd)
    model = None
    try:
        cv2.setNumThreads(1)
        model = TensorRTStereoResNet18(engine_path)
        model.warm_up()
        connection.send(('ready',None))
        while True:
            images = connection.recv()
            if images is None:break
            result = model.infer(*images)
            connection.send(('result',{
                'preprocessing_ms':result.preprocessing_ms,
                'execution_ms':result.execution_ms,
                'total_ms':result.total_ms}))
    except Exception as exc:
        try:connection.send(('error',f'{type(exc).__name__}: {exc}'))
        except (BrokenPipeError,OSError):pass
    finally:
        if model is not None:model.close()
        connection.close()


if __name__ == '__main__':
    run_child(int(sys.argv[1]),sys.argv[2])
