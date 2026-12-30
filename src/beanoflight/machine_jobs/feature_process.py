"""Owned numerical worker processes; no camera, controller or valve handles."""

from multiprocessing.connection import Connection
from dataclasses import replace
import mmap
import os
import socket
import subprocess
import sys
import time

import numpy as np


def source_state(source):
    source.configure_statistics_processing()
    names = {'path','profile','profile_path','pipeline_metadata','metadata','crop_processing_profile',
             '_width','_height','_stride','_bit_shift','_expected_bytes','_camera_matrix','_distortion',
             '_crop_processor','_statistics_crop_processor','_stereo_calibration',
             '_stereo_refinement_threshold','_stereo_max_refinement_px','_stereo_search_margin_px',
             '_stereo_close_kernel','_stereo_open_kernel','_measurement_detector_settings',
             '_measurement_camr_fallback_threshold','_measurement_profile_runtime'}
    names.update('_right_'+name for name in (
        'profile','profile_path','width','height','stride','bit_shift','expected_bytes',
        'detection_lut','stored_detection_lut','crop_processor','statistics_crop_processor',
        'background','fallback_background','background_blurred','fallback_background_blurred'))
    return {key:vars(source)[key] for key in names if key in vars(source)}


def pack_frame(item, buffer):
    """Copy into this worker's reusable slot without pickling full RAW arrays.

    The worker owns the slot until its result arrives. NumPy copies release the
    GIL; the camera reader never waits for a serialized full-frame message.
    """
    frame = item.frame
    layouts = []
    offset = 0
    for value in (frame.mosaic, frame.right_mosaic, frame.detection_gray):
        offset = (offset+63)//64*64
        if offset+value.nbytes > len(buffer):
            raise ValueError('Frame exceeds the numerical worker shared-memory slot')
        target = np.ndarray(value.shape, dtype=value.dtype, buffer=buffer, offset=offset)
        np.copyto(target,value)
        layouts.append((value.shape,value.dtype.str,offset))
        offset += value.nbytes
    metadata = replace(frame, detection_gray=None, _mapping=None, _mosaic=None,
                       _payload=None, _right_mapping=None, _right_mosaic=None,
                       _right_payload=None, _right_detection_gray=None)
    return replace(item,frame=metadata),layouts


def unpack_frame(message, buffer):
    item,layouts = message
    arrays = []
    for shape,dtype,offset in layouts:
        value = np.ndarray(shape,dtype=np.dtype(dtype),buffer=buffer,offset=offset)
        value.setflags(write=False)
        arrays.append(value)
    left,right,gray = arrays
    return replace(item,frame=replace(item.frame,_mosaic=left,_right_mosaic=right,
                                     detection_gray=gray))


class ProcessPairWorker:
    def __init__(self, source, calibration, classifier=None):
        self.classifier = classifier
        parent, child = socket.socketpair()
        self.connection = Connection(parent.detach())
        capacity = source._expected_bytes+source._right_expected_bytes+source._width*source._height+192
        memory_fd = os.memfd_create('beano-numerical-frame',os.MFD_CLOEXEC)
        os.ftruncate(memory_fd,capacity)
        self.buffer = mmap.mmap(memory_fd,capacity)
        environment = dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
        try:
            self.process = subprocess.Popen(
                [sys.executable,'-m',__name__,str(child.fileno()),str(memory_fd),str(capacity)],
                pass_fds=(child.fileno(),memory_fd),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=environment)
        except Exception:
            self.connection.close()
            self.buffer.close()
            raise
        finally:
            child.close()
            os.close(memory_fd)
        try:
            self.connection.send((source_state(source), calibration, classifier is not None))
            kind, value = self._receive(20)
            if kind != 'ready':raise RuntimeError(f'Numerical worker did not initialize: {value}')
        except Exception:
            self.close()
            raise

    def _receive(self, timeout=5):
        if not self.connection.poll(timeout):
            raise RuntimeError('Numerical worker exceeded its response bound')
        try:
            return self.connection.recv()
        except EOFError as exc:
            raise RuntimeError(f'Numerical worker exited unexpectedly ({self.process.poll()})') from exc

    def __call__(self, item):
        sent = time.monotonic_ns()
        message = pack_frame(item,self.buffer)
        copied = time.monotonic_ns()
        self.connection.send(message)
        while True:
            kind, value = self._receive()
            if kind == 'images':
                if self.classifier is None:
                    raise RuntimeError('Unexpected inference request from numerical worker')
                try:
                    inference = self.classifier.submit(*value).result(timeout=3)
                    self.connection.send(('inference',inference))
                except Exception as exc:
                    self.connection.send(('error',str(exc)))
                    raise
            elif kind == 'result':
                value[2]['process_roundtrip_ms'] = (time.monotonic_ns()-sent)/1e6
                value[2]['stages_ms']['shared_frame_copy'] = (copied-sent)/1e6
                return value
            else:
                raise RuntimeError(f'Numerical worker: {value}')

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
        self.buffer.close()


class _RemoteInference:
    def __init__(self, connection):self.connection=connection
    def submit(self, left, right):
        self.connection.send(('images',(left,right)))
        return self
    def result(self):
        kind, value = self.connection.recv()
        if kind != 'inference':raise RuntimeError(f'Mock inference failed: {value}')
        return value


def run_child(fd,memory_fd,capacity):
    import cv2
    from beanoflight.source import MMapRawVideoSource
    from beanoflight.statistics_features import warm_up_lab_conversion
    from .pipeline_measurements import PairWorker
    connection = Connection(fd)
    buffer = mmap.mmap(memory_fd,capacity,access=mmap.ACCESS_READ)
    os.close(memory_fd)
    worker = None
    runtime = None
    runtime_events = []
    try:
        state,calibration,inference = connection.recv()
        cv2.setNumThreads(1)
        warm_up_lab_conversion()
        source = object.__new__(MMapRawVideoSource)
        vars(source).update(state)
        worker = PairWorker(source,calibration,_RemoteInference(connection) if inference else None)
        if state.get('_measurement_profile_runtime', False):
            from .runtime_timing import RuntimeTiming
            runtime = RuntimeTiming(lambda kind, row: runtime_events.append((kind, row)))
        connection.send(('ready',None))
        while True:
            message = connection.recv()
            if message is None:break
            try:
                runqueue = runtime.runqueue_ns() if runtime else None
                cpu = time.process_time_ns() if runtime else 0
                thread_cpu = time.thread_time_ns() if runtime else 0
                result = worker(unpack_frame(message,buffer))
                if runtime:
                    result[2]['worker_process_cpu_ms'] = (time.process_time_ns()-cpu)/1e6
                    result[2]['worker_thread_cpu_ms'] = (time.thread_time_ns()-thread_cpu)/1e6
                    result[2]['worker_runqueue_wait_ms'] = runtime.runqueue_delta_ms(runqueue)
                    result[2]['worker_pid'] = os.getpid()
                    result[2]['worker_cpu_affinity'] = sorted(os.sched_getaffinity(0))
                    result[2]['worker_nice'] = os.getpriority(os.PRIO_PROCESS,0)
                    runtime.poll()
                    result[2]['worker_gc_pauses'] = [row for kind,row in runtime_events if kind=='gc_pause']
                    result[2]['worker_gc_counts'] = dict(runtime.counts)
                    runtime_events.clear()
                connection.send(('result',result))
            except Exception as exc:connection.send(('error',f'{type(exc).__name__}: {exc}'))
    except Exception as exc:
        try:connection.send(('error',f'{type(exc).__name__}: {exc}'))
        except (BrokenPipeError,OSError):pass
    finally:
        if worker is not None:worker.close()
        if runtime is not None:runtime.close()
        connection.close()
        buffer.close()


if __name__ == '__main__':
    run_child(*(int(value) for value in sys.argv[1:]))
