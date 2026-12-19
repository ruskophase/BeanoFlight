"""Counterfactual diagnostics on archived synchronized RAW. No control interface."""

import math
import time
from collections import Counter

import numpy as np

from beanoflight.machine_jobs.provisional import second_position


class RecoveryProbe:
    def __init__(self, source, detector, engine, measurer):
        self.source = source
        self.detector = detector
        self.engine = engine
        self.measurer = measurer
        self.centres = []
        self.right = []
        self.last_prediction = {}
        self.future = {}
        self.counters = Counter()
        self.cost_ms = []
        self.first_prediction = {}
        self.original_disparity = {}

    def second_hit(self, frame, analysis, measured, now, guard_ns):
        # Normal associations always run first and remain authoritative.
        predictions = {p.bean_ref: p for p in analysis.predictions}
        for track in analysis.tracks:
            pred = predictions.get(track.bean_ref)
            if pred is None or track.history[-1].frame_index != frame.index:
                continue
            seq = track.bean_ref.sequence
            self.first_prediction.setdefault(seq, pred)
            self.last_prediction[seq] = pred
            if seq in self.future and self.future[seq] is None:
                self.future[seq] = (frame.index, track.history[-1].position_mm)
        for track in analysis.tracks:
            if (
                track.hits != 1
                or track.misses != 1
                or track.status.value != "tentative"
            ):
                continue
            seq = track.bean_ref.sequence
            if seq not in measured:
                continue
            started = time.perf_counter_ns()
            self.counters["second_hit_attempts"] += 1
            try:
                self._locate_second(frame, analysis, track, now, guard_ns)
            finally:
                self.cost_ms.append((time.perf_counter_ns() - started) / 1e6)

    def _locate_second(self, frame, analysis, track, now, guard_ns):
        candidate = second_position(
            self.source, self.engine, frame, analysis, track, self.counters
        )
        if candidate is None:
            return
        pred = self.engine.predictor.predict(candidate.snapshot)
        if pred is None:
            return
        ts, pos = candidate.observation.timestamp_ns, candidate.observation.position_mm
        ready = now()
        seq = track.bean_ref.sequence
        disparity = np.subtract(
            candidate.component.centroid_px, candidate.projected_right
        )
        disparity_change = math.dist(disparity, self.original_disparity[seq])
        self.future[seq] = None
        self.centres.append(
            {
                "track": seq,
                "frame": frame.index,
                "timestamp_ns": ts,
                "position": pos,
                "state": list(candidate.snapshot.state),
                "crossing": pred.crossing_timestamp_ns,
                "disparity_change_px": disparity_change,
                "area_ratio_to_first": candidate.area_ratio,
                "centroid_difference_mm": candidate.residual_mm,
                "gates": pred.selected_gate_indices,
                "slack_ms": (pred.crossing_timestamp_ns - guard_ns - ready) / 1e6,
                "age_ms": (ready - ts) / 1e6,
            }
        )

    def first_pair(self, seq, detection, component):
        if seq not in self.original_disparity:
            projected = (
                self.source.stereo_calibration.project_distorted_caml_to_distorted_camr(
                    detection.centroid_px
                )
            )
            self.original_disparity[seq] = np.subtract(component.centroid_px, projected)

    def missing_right(self, frame, detection, all_detections, seq):
        # Run only when the ordinary one-green and dual-green locators have both failed.
        old = self.source._stereo_refinement_threshold
        projected = (
            self.source.stereo_calibration.project_distorted_caml_to_distorted_camr(
                detection.centroid_px
            )
        )
        self.counters["missing_right_attempts"] += 1
        try:
            self.source._stereo_refinement_threshold = 12
            c = self.source._refine_right_centroid(frame, projected, 320)
            if c is None:
                self.counters["no_sensitive_right_candidate"] += 1
                return
            # Compare all possible competing projections, including ordinary detections without tracks.
            for other in all_detections:
                if other is detection:
                    continue
                xy = self.source.stereo_calibration.project_distorted_caml_to_distorted_camr(
                    other.centroid_px
                )
                if (
                    math.dist(xy, c.centroid_px)
                    <= self.source.pipeline_metadata["stereo_max_refinement_px"]
                ):
                    self.counters["ambiguous_sensitive_right_candidate"] += 1
                    return
        finally:
            self.source._stereo_refinement_threshold = old
        # Compute with the original measurement mask. Retain only the evidence for comparison.
        value, reason = self.measurer.measure(
            frame, detection, c, defer_full_search=False
        )
        if value is None:
            self.counters[reason] += 1
            return
        self.right.append(
            {
                "track": seq,
                "frame": frame.index,
                "left": value.caml_area_mm2,
                "right": value.camr_area_mm2,
                "area_ratio": value.camr_area_mm2 / value.caml_area_mm2,
                "disparity_px": math.dist(projected, c.centroid_px),
            }
        )

    def report(self, confirmed, decisions, fresh):
        gravity = self.engine.tracker_settings.gravity_mm_s2
        for row in self.centres:
            seq = row["track"]
            row["confirmed_by_baseline"] = seq in confirmed
            row["baseline_fresh"] = seq in fresh
            row["baseline_slack_ms"] = decisions[seq][0] if seq in decisions else None
            later = self.future[seq]
            if later:
                index, pos = later
                dt = (self.source.timestamp_ns(index) - row["timestamp_ns"]) / 1e9
                x, y, vx, vy = row["state"]
                row["next_observation_error_mm"] = math.dist(
                    pos, (x + vx * dt, y + vy * dt + gravity * dt**2 / 2)
                )
                last = self.last_prediction[seq]
                row["last_observed_crossing_difference_ms"] = (
                    row["crossing"] - last.crossing_timestamp_ns
                ) / 1e6
                row["agrees_with_last_observed_gate_set"] = (
                    row["gates"] == last.selected_gate_indices
                )
                first = self.first_prediction[seq]
                row["baseline_crossing_difference_ms"] = (
                    first.crossing_timestamp_ns - last.crossing_timestamp_ns
                ) / 1e6
                row["baseline_agrees_with_last_observed_gate_set"] = (
                    first.selected_gate_indices == last.selected_gate_indices
                )
            del row["state"]
        return {
            "counters": dict(self.counters),
            "second_hits": self.centres,
            "right_candidates": self.right,
            "second_hit_search_p95_ms": float(np.percentile(self.cost_ms, 95))
            if self.cost_ms
            else None,
        }
