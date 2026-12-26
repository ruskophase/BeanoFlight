"""Sparse camera-reader timing for opt-in numerical profiling."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class ReaderFrame:
    index: int
    right_sequence: int
    source_timestamp_ns: int
    capture_monotonic_ns: int
    read_started_ns: int
    ready_ns: int
    tracked_ns: int
    finished_ns: int
    status_write_ns: int


class ReaderTiming:
    def __init__(self, emit):
        self.emit = emit
        self.previous = None

    def record(self, frame, state):
        previous = self.previous
        self.previous = frame
        if previous is None:
            self.emit("reader_first_frame", {"state": state, "current": asdict(frame)})
        elif frame.right_sequence != previous.right_sequence + 1:
            delta = frame.right_sequence - previous.right_sequence
            self.emit(
                "reader_sequence_gap",
                {
                    "state": state,
                    "skipped_right_exposures": delta - 1 if delta > 0 else None,
                    "previous": asdict(previous),
                    "current": asdict(frame),
                },
            )
