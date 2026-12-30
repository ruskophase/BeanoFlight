"""Bounded, opt-in evidence for camera-thread stalls; GC policy is unchanged."""

from collections import Counter, deque
from dataclasses import asdict
import gc
import os
import threading
import time


class RuntimeTiming:
    def __init__(self, emit, *, slow_ms=12.0, gc_ms=2.0, capacity=64, event_limit=256):
        self.emit = emit
        self.slow_ms, self.gc_ms = slow_ms, gc_ms
        self.capacity, self.event_limit = capacity, event_limit
        self.pending = deque()
        self.counts = Counter()
        self.started = None
        self.closed = False
        self.callback = self._gc_event
        self.sched_fd = None
        try:
            with open('/proc/sys/kernel/sched_schedstats') as state:
                enabled = state.read().strip() == '1'
            if enabled:
                self.sched_fd = os.open('/proc/thread-self/schedstat', os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            pass
        self.counts['scheduler_accounting_enabled'] = int(self.sched_fd is not None)
        gc.callbacks.append(self.callback)

    def runqueue_ns(self):
        if self.sched_fd is None:
            return None
        try:
            return int(os.pread(self.sched_fd, 128, 0).split()[1])
        except (OSError, ValueError, IndexError):
            return None

    def runqueue_delta_ms(self, before):
        after = self.runqueue_ns()
        return (after-before)/1e6 if before is not None and after is not None else None

    def _gc_event(self, phase, info):
        # Do not log or acquire the journal lock from inside a GC callback.
        if phase == 'start':
            self.started = (time.monotonic_ns(), time.thread_time_ns(),
                            threading.current_thread().name)
            return
        if self.started is None:
            return
        started, cpu, thread = self.started
        self.started = None
        completed = time.monotonic_ns()
        duration = (completed - started) / 1e6
        self.counts['gc_generation_' + str(info['generation'])] += 1
        self.counts['gc_longest_ms'] = max(self.counts['gc_longest_ms'], duration)
        if duration < self.gc_ms:
            return
        if len(self.pending) >= self.capacity:
            self.counts['gc_details_dropped'] += 1
            return
        self.pending.append({'started_monotonic_ns': started,
            'completed_monotonic_ns': completed, 'duration_ms': duration,
            'thread_cpu_ms': (time.thread_time_ns() - cpu) / 1e6,
            'thread': thread, 'generation': info['generation'],
            'collected': info['collected'], 'uncollectable': info['uncollectable']})

    def processed(self, analysis, started, completed, cpu_ms, state, runqueue_wait_ms=None):
        self.poll()
        self.counts['frames'] += 1
        wall_ms = (completed - started) / 1e6
        if wall_ms < self.slow_ms:
            return
        self.counts['slow_frames'] += 1
        if self.counts['slow_details'] >= self.event_limit:
            self.counts['slow_details_dropped'] += 1
            return
        self.counts['slow_details'] += 1
        self.emit('reader_processing_stall', {'frame_index': analysis.frame_index,
            'state': state, 'started_monotonic_ns': started,
            'completed_monotonic_ns': completed, 'wall_ms': wall_ms,
            'thread_cpu_ms': cpu_ms, 'detections': len(analysis.detections),
            'runqueue_wait_ms': runqueue_wait_ms,
            'stages_ms': asdict(analysis.timings)})

    def poll(self):
        while self.pending:
            self.emit('gc_pause', self.pending.popleft())

    def close(self):
        if self.closed:
            return
        self.closed = True
        gc.callbacks.remove(self.callback)
        if self.sched_fd is not None:
            os.close(self.sched_fd)
            self.sched_fd = None
        self.poll()
        self.emit('runtime_timing_summary', dict(self.counts))
