"""Temporarily exclude the warmed startup heap from cyclic-GC scans.

Reference counting and automatic collection of newly allocated objects continue.
The machine-job admission lock permits only one runner in this interpreter.
Always thaw the startup heap after output/worker cleanup, including failed jobs.
"""

import gc
import time


class RuntimeGC:
    def __init__(self, emit):
        self.emit = emit
        self.frozen = False

    def prepare(self):
        if self.frozen:
            return
        # Do not thaw a permanent generation owned by another component.
        if gc.get_freeze_count():
            self.emit('runtime_gc', {'phase': 'skipped', 'reason': 'existing_frozen_heap'})
            return
        started = time.monotonic_ns()
        collected = gc.collect(2)
        gc.freeze()
        self.frozen = True
        self.emit('runtime_gc', {'phase': 'prepared', 'policy': 'freeze_startup_heap',
            'frozen_objects': gc.get_freeze_count(), 'collected_before_feed': collected,
            'elapsed_ms': (time.monotonic_ns() - started) / 1e6,
            'automatic_gc_enabled': gc.isenabled(), 'thresholds': gc.get_threshold()})

    def close(self):
        if not self.frozen:
            return
        started = time.monotonic_ns()
        gc.unfreeze()
        self.frozen = False
        collected = gc.collect(2)
        self.emit('runtime_gc', {'phase': 'restored', 'policy': 'freeze_startup_heap',
            'frozen_objects': gc.get_freeze_count(), 'collected_after_stop': collected,
            'elapsed_ms': (time.monotonic_ns() - started) / 1e6,
            'automatic_gc_enabled': gc.isenabled(), 'thresholds': gc.get_threshold()})
