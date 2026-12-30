"""Numerical stereo timing evidence for explicit All Pass-through diagnostics."""

import math
import time
from array import array
from collections import Counter
from dataclasses import asdict, dataclass, field

from .decision_features import DecisionMeasurer, stereo_owners
from .provisional import second_position

PROFILE = "stereo_decision_shadow_v1"
PROVISIONAL_PROFILE = "stereo_provisional_v2"
ROI_PROFILE = "stereo_full_roi_v1"
PIPELINE_PROFILE = "stereo_pipeline_v2"


def enabled(request):
    if {'mock_inference_batching','pipeline_cpu_partition','measurement_worker_nice'}.intersection(request):
        raise ValueError('Experimental batching, CPU placement and priority overrides are not supported by this build')
    options = {'measurement_workers', 'measurement_valve_lead_ms', 'mock_inference', 'measurement_worker_backend', 'diagnostic_clips', 'detection_threshold', 'tracking_continuity', 'camr_fallback_threshold', 'runtime_gc_freeze'}
    if options.intersection(request) and request.get('measurement_profile') != PIPELINE_PROFILE:
        raise ValueError('Pipeline options require the All Pass-through pipeline profile')
    if "measurement_profile" not in request:
        return False
    if (
        request["measurement_profile"] not in (PROFILE, PROVISIONAL_PROFILE, ROI_PROFILE, PIPELINE_PROFILE)
        or request.get("recipe") != "all_pass_through"
        or request.get("image_mode") != "none"
        or request.get("fastcam") is not None
        or "cutoff" in request
    ):
        raise ValueError(
            "Stereo shadow timing requires All Pass-through with image saving and FastCam disabled"
        )
    if request['measurement_profile'] == PIPELINE_PROFILE:
        if request.get('measurement_worker_backend', 'process') not in ('thread','process'):
            raise ValueError('Unknown numerical worker backend')
        if type(request.get('measurement_workers', 2)) is not int or request.get('measurement_workers', 2) not in (1, 2, 3):
            raise ValueError('Choose one, two or three measurement workers')
        lead = request.get('measurement_valve_lead_ms', 5)
        if type(lead) not in (int, float) or not math.isfinite(lead) or not 0 <= lead <= 50:
            raise ValueError('Diagnostic valve lead must be 0–50 ms')
        if type(request.get('mock_inference', False)) is not bool:
            raise ValueError('Mock inference must be a boolean')
        if type(request.get('diagnostic_clips', False)) is not bool:
            raise ValueError('Diagnostic clips must be a boolean')
        if type(request.get('tracking_continuity', True)) is not bool:
            raise ValueError('Tracking continuity must be a boolean')
        if type(request.get('runtime_gc_freeze', request.get('source')=='live')) is not bool:
            raise ValueError('Runtime GC freeze must be a boolean')
        threshold = request.get('detection_threshold', 18 if request.get('source') == 'live' else 22)
        if type(threshold) is not int or not 1 <= threshold <= 255:
            raise ValueError('Detection threshold must be an integer from 1 to 255')
        fallback = request.get('camr_fallback_threshold', 10 if request.get('source') == 'live' and threshold > 10 else None)
        if fallback is not None and (type(fallback) is not int or not 1 <= fallback < threshold):
            raise ValueError('CamR fallback threshold must be null or a positive integer below the main threshold')
    return request['measurement_profile'] not in (ROI_PROFILE, PIPELINE_PROFILE)


@dataclass
class Passage:
    attempts: int = 0
    failures: Counter = field(default_factory=Counter)
    sample: dict | None = None
    confirmed_ns: int | None = None
    confirmation_source_ns: int | None = None
    deadline: int | None = None
    ready: int | None = None
    fresh: bool = False


class ShadowMeasurements:
    def __init__(
        self,
        source,
        detector,
        calibration,
        worker,
        guard_ms,
        metrics,
        emit,
        *,
        engine=None,
    ):
        self.source = source
        self.measurer = DecisionMeasurer(
            source, detector, calibration, right_worker=worker
        )
        self.guard_ns = round(guard_ms * 1e6)
        self.metrics = metrics
        self.emit = emit
        self.passages = {}
        self.arrival_age_ms = array("f")
        self.tracked_age_ms = array("f")
        self.engine = engine
        self.pending_positions = {}
        self.recovery_counts = Counter()

    def observe(
        self,
        frame,
        analysis,
        predictions,
        beans,
        source_ts,
        source_host,
        received,
        tracked,
        to_host,
    ):
        self.arrival_age_ms.append((received - source_host) / 1e6)
        self.tracked_age_ms.append((tracked - source_host) / 1e6)
        visible = {}
        for track in analysis.tracks:
            seq = track.bean_ref.sequence
            if beans.get(seq, {}).get("finalized"):
                continue
            if track.history and track.history[-1].frame_index == frame.index:
                visible[seq] = track.history[-1].detection
                self.passages.setdefault(seq, Passage())
            passage = self.passages.get(seq)
            if passage and seq in beans and passage.confirmed_ns is None:
                passage.confirmed_ns = tracked
                passage.confirmation_source_ns = source_ts

        def assess(seq):
            passage = self.passages.get(seq)
            if (
                not passage
                or passage.confirmed_ns is None
                or passage.sample is None
                or seq not in predictions
            ):
                return
            deadline = to_host(predictions[seq].crossing_timestamp_ns) - self.guard_ns
            ready = time.monotonic_ns()
            if passage.ready is None:
                passage.ready, passage.deadline = ready, deadline
                passage.sample["shadow_prediction_frame_index"] = frame.index
                passage.sample["shadow_prediction_capture_monotonic_ns"] = source_host
                if ready <= deadline:
                    self.metrics["shadow_confirmed_ready_on_time"] += 1
            if (
                not passage.fresh
                and seq in visible
                and ready <= deadline
                and 0 <= ready - source_host <= 30_000_000
            ):
                passage.fresh = True
                self.metrics["shadow_fresh_ready_on_time"] += 1

        for seq in predictions:
            assess(seq)
        candidates = [seq for seq in visible if self.passages[seq].sample is None]
        self.metrics["measurement_opportunities"] += len(candidates)
        matches, owners = (
            stereo_owners(
                self.source,
                frame,
                analysis.detections,
                [visible[s] for s in candidates],
                True,
            )
            if candidates
            else ({}, {})
        )
        candidates.sort(
            key=lambda seq: (
                predictions[seq].crossing_timestamp_ns
                if seq in predictions
                else float("inf")
            )
        )
        for seq in candidates:
            passage = self.passages[seq]
            detection = visible[seq]
            component = matches.get(id(detection))
            start = time.monotonic_ns()
            passage.attempts += 1
            self.metrics["measurement_attempts"] += 1
            if component is not None and owners[component.component_origin_px] > 1:
                value, reason = None, "shared_right_component"
            else:
                value, reason = self.measurer.measure(
                    frame, detection, component, defer_full_search=passage.attempts <= 2
                )
            completed = time.monotonic_ns()
            if value is None:
                passage.failures[reason] += 1
                self.metrics["failed_measurements"] += 1
                continue
            passage.sample = {
                **asdict(value),
                "projected_area_geomean_mm2": value.projected_area_geomean_mm2,
                "bean_sequence": seq,
                "frame_index": frame.index,
                "right_frame_index": frame.right_frame_index,
                "timestamp_ns": source_ts,
                "capture_monotonic_ns": source_host,
                "received_monotonic_ns": received,
                "tracking_complete_monotonic_ns": tracked,
                "completed_monotonic_ns": completed,
                "measurement_ms": (completed - start) / 1e6,
                "used_for_decision": False,
            }
            assess(seq)

        if self.engine is not None:
            self.profile_positions(frame, analysis, source_ts, to_host)

    def profile_positions(self, frame, analysis, source_ts, to_host):
        candidates = []
        for track in analysis.tracks:
            seq = track.bean_ref.sequence
            if seq in self.pending_positions:
                when, state = self.pending_positions[seq]
                last = track.history[-1]
                if last.frame_index == frame.index:
                    dt = (source_ts - when) / 1e9
                    x, y, vx, vy = state
                    gravity = self.engine.tracker_settings.gravity_mm_s2
                    residual = math.dist(
                        last.position_mm,
                        (x + vx * dt, y + vy * dt + gravity * dt * dt / 2),
                    )
                    self.emit(
                        "shadow_provisional_followup",
                        {
                            "bean_sequence": seq,
                            "frame_index": frame.index,
                            "timestamp_ns": source_ts,
                            "status": "ordinary_observation",
                            "motion_residual_mm": residual,
                            "association_verified": False,
                        },
                    )
                    self.metrics["provisional_with_later_observation"] += 1
                    del self.pending_positions[seq]
                elif track.status.value in {"exited", "cancelled"}:
                    self.close_position(seq, "track_ended", source_ts)
            if (
                track.status.value != "tentative"
                or track.hits != 1
                or track.misses != 1
            ):
                continue
            passage = self.passages.get(seq)
            if passage is None or passage.sample is None:
                continue
            self.recovery_counts["attempted"] += 1
            candidate = second_position(
                self.source, self.engine, frame, analysis, track, self.recovery_counts
            )
            if candidate:
                candidates.append((seq, passage.sample, candidate))

        # Two provisional tracks must not both claim one isolated silhouette.
        owners = Counter(c.component.component_origin_px for _, _, c in candidates)
        for seq, sample, candidate in candidates:
            if owners[candidate.component.component_origin_px] != 1:
                self.recovery_counts["shared_provisional_component"] += 1
                continue
            self.pending_positions[seq] = (source_ts, candidate.snapshot.state)
            prediction = self.engine.predictor.predict(candidate.snapshot)
            ready = time.monotonic_ns()
            deadline = (
                to_host(prediction.crossing_timestamp_ns) - self.guard_ns
                if prediction
                else None
            )
            self.emit(
                "shadow_provisional_pair",
                {
                    "method": "isolated_second_position_v1",
                    "bean_sequence": seq,
                    "identity_status": "provisional",
                    "feature_evidence": "image_derived",
                    "feature_frame_index": sample["frame_index"],
                    "feature_timestamp_ns": sample["timestamp_ns"],
                    "feature_right_frame_index": sample["right_frame_index"],
                    "features": {
                        k: sample[k]
                        for k in (
                            "caml_lab_l_mean",
                            "camr_lab_l_mean",
                            "caml_area_mm2",
                            "camr_area_mm2",
                        )
                    },
                    "right_to_left_area_ratio": sample["camr_area_mm2"]
                    / sample["caml_area_mm2"],
                    "frame_index": frame.index,
                    "right_frame_index": frame.right_frame_index,
                    "timestamp_ns": source_ts,
                    "left_position_mm": candidate.observation.position_mm,
                    "right_centroid_px": candidate.component.centroid_px,
                    "motion_residual_mm": candidate.residual_mm,
                    "ready_monotonic_ns": ready,
                    "nominal_deadline_monotonic_ns": deadline,
                    "ready_by_nominal_deadline": ready <= deadline
                    if deadline is not None
                    else None,
                    "used_for_decision": False,
                },
            )
            self.metrics["provisional_stereo_tracks"] += 1

    def close_position(self, seq, status, source_ts):
        self.emit(
            "shadow_provisional_followup",
            {
                "bean_sequence": seq,
                "status": status,
                "timestamp_ns": source_ts,
                "association_verified": False,
            },
        )
        del self.pending_positions[seq]

    def finish(self, seq):
        passage = self.passages.pop(seq, Passage())
        sample = passage.sample
        timely = None
        if sample:
            timely = (
                (sample["completed_monotonic_ns"] <= passage.deadline)
                if passage.deadline is not None
                else None
            )
            sample.update(
                nominal_decision_deadline_monotonic_ns=passage.deadline,
                available_before_deadline=timely,
            )
            self.metrics["measurements"] += 1
            self.metrics["beans_with_colour"] += 1
            self.metrics["measurement_processing_ms_total"] += sample["measurement_ms"]
            if timely:
                self.metrics["measurements_before_deadline"] += 1
                self.metrics["beans_with_timely_measurements"] += 1
            self.emit("measurement", sample)
        self.emit(
            "shadow_bean",
            {
                "bean_sequence": seq,
                "attempts": passage.attempts,
                "failures": dict(passage.failures),
                "confirmation_source_ns": passage.confirmation_source_ns,
                "confirmation_monotonic_ns": passage.confirmed_ns,
                "shadow_ready_monotonic_ns": passage.ready,
                "nominal_deadline_monotonic_ns": passage.deadline,
                "numeric_on_time": timely,
                "confirmed_ready_on_time": passage.ready <= passage.deadline
                if passage.ready is not None
                else None,
                "fresh_ready_on_time": passage.fresh,
                "has_pair": sample is not None,
            },
        )
        return ([sample] if sample else []), passage.attempts

    def report(self):
        import numpy as np

        for seq in tuple(self.pending_positions):
            self.close_position(seq, "observation_ended", None)

        def distribution(values):
            if not values:
                return {}
            return dict(
                zip(
                    ("min", "p50", "p95", "p99", "max"),
                    map(float, np.percentile(values, [0, 50, 95, 99, 100])),
                )
            )

        self.emit(
            "shadow_summary",
            {
                "profile": PROVISIONAL_PROFILE if self.engine is not None else PROFILE,
                "frames": len(self.arrival_age_ms),
                "source_to_frame_ready_ms": distribution(self.arrival_age_ms),
                "source_to_tracking_complete_ms": distribution(self.tracked_age_ms),
                "unconfirmed_tracks": len(self.passages),
                "provisional_stereo_tracks": self.metrics["provisional_stereo_tracks"],
                "provisional_with_later_observation": self.metrics[
                    "provisional_with_later_observation"
                ],
                "recovery_counts": dict(self.recovery_counts),
            },
        )
