"""Small bounded worker pool whose queued tasks can follow updated deadlines."""

from dataclasses import dataclass
import threading
import time


@dataclass(eq=False)
class Task:
    key: tuple[int, int]
    payload: object
    submitted_ns: int
    deadline_ns: int | None = None


class DeadlineWorkers:
    def __init__(self, factories, complete, *, capacity=8):
        self.condition = threading.Condition()
        self.capacity, self.complete = capacity, complete
        self.queued, self.running = [], set()
        self.stopping = False
        self.error = None
        self.threads = [threading.Thread(target=self._run, args=(factory,),
                                        name=f'roi-pair-{i}', daemon=True)
                        for i, factory in enumerate(factories)]
        for thread in self.threads:
            thread.start()

    def submit(self, task):
        with self.condition:
            if self.stopping or len(self.queued) + len(self.running) >= self.capacity:
                return False
            self.queued.append(task)
            self.condition.notify()
            return True

    def reprioritize(self, deadlines):
        with self.condition:
            for task in self.queued:
                task.deadline_ns = deadlines.get(task.key[0], task.deadline_ns)

    def _run(self, factory):
        worker = None
        try:
            worker = factory()
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.queued or self.stopping)
                    if not self.queued:
                        return
                    task = min(self.queued, key=lambda item: (
                        item.deadline_ns if item.deadline_ns is not None else float('inf'),
                        item.submitted_ns, item.key))
                    self.queued.remove(task)
                    self.running.add(task.key)
                result = error = None
                started = time.monotonic_ns()
                try:
                    result = worker(task.payload)
                except Exception as exc:
                    error = exc
                # Completion happens on this worker, without a camera-loop poll.
                try:
                    self.complete(task, result, error, started)
                finally:
                    with self.condition:
                        self.running.discard(task.key)
                        self.condition.notify_all()
        except Exception as exc:
            with self.condition:
                self.error = exc
                self.condition.notify_all()
        finally:
            if worker is not None and hasattr(worker, 'close'):
                worker.close()

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify_all()
        for thread in self.threads:
            thread.join()
