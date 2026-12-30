"""Serialize feed RPCs off the stereo reader. Only the runner applies replies."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class FeedReply:
    transition: str
    generation: int
    outcome: str
    finished_ns: int
    motor_acknowledgements: dict[str, int]
    error: str | None = None


class LiveFeed:
    def __init__(self, controller, allowed, inhibit, emit, profile):
        self.controller = controller
        self.allowed = allowed
        self.inhibit = inhibit
        self.emit = emit
        self.profile = profile
        self.vibrate = True
        self.worker = ThreadPoolExecutor(1, thread_name_prefix='feed-control')
        self.pending = deque()

    def _issue(self, transition, generation):
        motor_acks = {}

        def acknowledged(endpoint):
            motor_acks[endpoint] = time.monotonic_ns()

        try:
            if transition in {'start', 'resume'}:
                completed = self.controller.feed(True, enable_allowed=lambda: self.allowed(generation),
                                                 on_ack=acknowledged, vibrate=self.vibrate)
                outcome = 'acknowledged' if completed else 'superseded'
            else:
                self.controller.feed(False, on_ack=acknowledged)
                outcome = 'acknowledged'
            return FeedReply(transition, generation, outcome, time.monotonic_ns(), motor_acks)
        except Exception as exc:
            self.inhibit()  # A queued enable must not run after a failed RPC.
            return FeedReply(transition, generation, 'failed', time.monotonic_ns(), motor_acks, str(exc))

    def request(self, transition, generation, index, sequence):
        request = dict(transition=transition, requested_monotonic_ns=time.monotonic_ns(),
                       next_reader_index=index, last_right_sequence=sequence)
        self.emit('feed_requested', request)
        self.pending.append((request, self.worker.submit(self._issue, transition, generation)))
        return request['requested_monotonic_ns']

    def replies(self, index, sequence):
        while self.pending and self.pending[0][1].done():
            request, future = self.pending.popleft()
            reply = future.result()
            data = dict(request, outcome=reply.outcome, finished_monotonic_ns=reply.finished_ns,
                        motor_acknowledgements_ns=reply.motor_acknowledgements,
                        next_reader_index_at_poll=index, last_right_sequence_at_poll=sequence)
            if reply.outcome == 'acknowledged':
                data['acknowledged_monotonic_ns'] = reply.finished_ns
            if reply.error is not None:
                data['error'] = reply.error
            self.emit('feed_timing' if self.profile and reply.transition != 'drain' else 'feed_result', data)
            yield reply

    def join(self):
        self.worker.shutdown(wait=True)
