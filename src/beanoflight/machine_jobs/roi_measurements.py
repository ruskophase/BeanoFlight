"""Bounded, detached stereo regions with the full calibrated feature kernel."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import time

import cv2
import numpy as np

from beanoflight.detection import DetectorSettings
from beanoflight.statistics_features import extract_view_features, calibrated_area_scale, paired_features
from .decision_features import right_mask, stereo_owners


@dataclass(frozen=True)
class Region:
    materialize: object
    mask: np.ndarray
    origin: tuple[int, int]
    centre: tuple[float, float]


def prepare_region(processor, mosaic, evidence, centre):
    """Keep the complete silhouette and a four-pixel focus neighbourhood."""
    if evidence is None:
        return None
    mask, (ox, oy) = evidence
    # OpenCV component statistics can supply NumPy integers. Coordinates also
    # enter the durable JSON journal, which requires ordinary Python numbers.
    ox, oy = int(ox), int(oy)
    x, y, width, height = cv2.boundingRect(mask)
    h, w = mosaic.shape
    left, top = ox + x, oy + y
    if not width or not height or min(left, top, w-left-width, h-top-height) < 1:
        return None
    x0, y0 = max(0, left-4), max(0, top-4)
    x1, y1 = min(w, left+width+4), min(h, top+height+4)
    if max(x1-x0, y1-y0) > 512:
        return None
    silhouette = np.zeros((y1-y0, x1-x0), np.uint8)
    silhouette[top-y0:top-y0+height, left-x0:left-x0+width] = mask[y:y+height, x:x+width]
    return Region(processor.prepare_region(mosaic, x0, y0, x1-x0, y1-y0),
                  silhouette, (x0, y0), centre)


class FullROIMeasurer:
    """Prepare on the reader thread; consume only copied RAWs on the worker."""

    def __init__(self, source, detector, calibration):
        self.source, self.detector = source, detector
        self.left, self.right = source.configure_statistics_processing()
        self.settings = getattr(source, '_measurement_detector_settings', DetectorSettings().updated(close_kernel=3))
        self.background = source.right_background_gray()
        self.fallback = source.right_background_gray(dual_green=True)
        self.left_mm = lambda p: calibration.pixel_to_mm(source.undistort_point(p))
        self.right_mm = lambda p: calibration.pixel_to_mm(source.stereo_calibration.project_distorted_camr_to_undistorted_caml(p))
        stereo = source.stereo_calibration
        self.left_area_scale = partial(calibrated_area_scale, camera_matrix=source._camera_matrix,
            distortion=source._distortion, pixel_to_mm_matrix=calibration.pixel_to_mm_matrix)
        self.right_area_scale = partial(calibrated_area_scale, camera_matrix=stereo.camr_camera_matrix,
            distortion=stereo.camr_distortion,
            pixel_to_mm_matrix=calibration.pixel_to_mm_matrix @ stereo.camr_to_caml_undistorted)
        self.right_worker = ThreadPoolExecutor(1, thread_name_prefix='roi-right')

    def close(self):
        self.right_worker.shutdown(wait=True)

    def prepare(self, frame, detection, index, timestamp):
        start = time.monotonic_ns()
        geometry = self.source.locate_stereo_component(frame, detection.centroid_px)
        if geometry is None:
            return None, 'stereo_crop_unavailable'
        projected, component = geometry
        left = prepare_region(self.left, frame.mosaic,
                              self.detector.component_mask_evidence(detection), detection.centroid_px)
        if left is None:
            return None, 'invalid_or_clipped_left_silhouette'
        evidence = right_mask(lambda tile: self.source.right_detection_tile(frame, tile),
                              self.background, component, self.settings)
        if evidence is None:
            evidence = right_mask(lambda tile: self.source.right_detection_tile(frame, tile, dual_green=True),
                                  self.fallback, component, self.settings)
        right = prepare_region(self.right, frame.right_mosaic, evidence, component.centroid_px)
        if right is None:
            return None, 'invalid_or_clipped_right_silhouette'
        distance = float(np.linalg.norm(np.subtract(component.centroid_px, projected)))
        row = {'frame_index': index, 'timestamp_ns': timestamp,
               'right_frame_index': frame.right_frame_index,
               'synchronization_delta_ns': frame.right_timestamp_ns-timestamp,
               'source_crop_size_px': max(*left.mask.shape, *right.mask.shape),
               'caml_centroid_x_px': detection.centroid_px[0], 'caml_centroid_y_px': detection.centroid_px[1],
               'camr_centroid_x_px': component.centroid_px[0], 'camr_centroid_y_px': component.centroid_px[1],
               'caml_roi': [*left.origin, left.mask.shape[1], left.mask.shape[0]],
               'camr_roi': [*right.origin, right.mask.shape[1], right.mask.shape[0]]}
        return (left, right, distance, row, (time.monotonic_ns()-start)/1e6), None

    def measure(self, prepared):
        left, right, distance, row, preparation_ms = prepared
        start = time.monotonic_ns()
        stages = {'detached_region_preparation': preparation_ms}
        def view(region, area_scale, name):
            at = time.monotonic_ns()
            image = region.materialize()
            stages['calibrated_crop_'+name] = (time.monotonic_ns()-at)/1e6
            at = time.monotonic_ns()
            scale = area_scale(region.centre)
            stages['metric_scale_'+name] = (time.monotonic_ns()-at)/1e6
            at = time.monotonic_ns()
            features = extract_view_features(image, region.mask, area_scale_mm2_per_px=scale)
            stages['features_'+name] = (time.monotonic_ns()-at)/1e6
            return image, features.values
        pending = self.right_worker.submit(view, right, self.right_area_scale, 'right')
        result, reason = None, None
        try:
            li, lf = view(left, self.left_area_scale, 'left')
            ri, rf = pending.result()
            row.update({'caml_'+k:v for k,v in lf.items()})
            row.update({'camr_'+k:v for k,v in rf.items()})
            row.update(paired_features(lf, rf, distance))
            row['measurement_ms'] = preparation_ms+(time.monotonic_ns()-start)/1e6
            result = (row, li, ri)
        except ValueError:
            reason = 'invalid_or_clipped_silhouette'
        finally:
            # Await the other view even when the first view rejects its mask.
            try:
                pending.result()
            except ValueError:
                pass
        timing = {'started_monotonic_ns': start, 'completed_monotonic_ns': time.monotonic_ns(),
                  'stages_ms': stages, 'reason': reason, 'frame_index': row['frame_index']}
        return result, reason, timing


class ROIMonitor:
    """Retain at most two distinct observations per track in a bounded queue."""

    def __init__(self, source, detector, calibration, samples, attempts, metrics,
                 accept, emit, guard_ms, *, profile=False, capacity=8):
        self.source = source
        self.measurer = FullROIMeasurer(source, detector, calibration)
        self.worker = ThreadPoolExecutor(1, thread_name_prefix='roi-measure')
        self.samples, self.attempts, self.metrics = samples, attempts, metrics
        self.accept, self.emit = accept, emit
        self.guard_ns = round(guard_ms*1e6)
        self.profile, self.capacity = profile, capacity
        self.pending = []
        self.early = defaultdict(list)
        self.frames = defaultdict(set)
        self.beans, self.deadlines, self.active = {}, {}, set()

    def has_pending(self, seq):
        return any(item[0] == seq for item in self.pending)

    def collect(self, wait=False):
        remaining = []
        for seq, future, submission in self.pending:
            if not wait and not future.done():
                remaining.append((seq, future, submission))
                continue
            result, reason, timing = future.result()
            at = time.monotonic_ns()
            if self.profile:
                self.emit('measurement_profile', dict(timing, **submission, bean_sequence=seq,
                    collected_monotonic_ns=at,
                    nominal_decision_deadline_monotonic_ns=self.deadlines.get(seq)))
            if result is None:
                self.accept(seq, self.deadlines.get(seq), None, reason, at)
            else:
                # Numerical-only profile: release calibrated images immediately.
                result = (result[0], None, None)
                if seq in self.beans:
                    self.accept(seq, self.deadlines.get(seq), result, None, at)
                else:
                    self.early[seq].append((result, at))
        self.pending = remaining
        for seq in list(self.early):
            if seq in self.beans:
                for result, _at in self.early.pop(seq):
                    # Confirmation and a forecast must also be available.
                    self.accept(seq, self.deadlines.get(seq), result, None, time.monotonic_ns())
            elif seq not in self.active and not self.has_pending(seq):
                for result, at in self.early.pop(seq):
                    self.emit('unconfirmed_measurement', dict(result[0], bean_sequence=seq,
                              completed_monotonic_ns=at))
                self.frames.pop(seq, None)
        self.metrics['pending_measurements'] = len(self.pending)

    def observe(self, frame, analysis, predictions, beans, timestamp, capture_ns,
                ready_ns, tracked_ns, to_host):
        self.beans = beans
        self.active = {t.bean_ref.sequence for t in analysis.tracks
                       if t.status.value in {'tentative', 'confirmed'}}
        for seq, prediction in predictions.items():
            self.deadlines[seq] = to_host(prediction.crossing_timestamp_ns)-self.guard_ns
        self.collect()
        counts = Counter(seq for seq, _, _ in self.pending)
        candidates = []
        for track in analysis.tracks:
            seq = track.bean_ref.sequence
            if (seq not in self.active or beans.get(seq, {}).get('finalized') or not track.history
                    or track.history[-1].frame_index != frame.index):
                continue
            if len(self.samples[seq])+len(self.early[seq])+counts[seq] >= 2:
                continue
            if frame.index in self.frames[seq]:
                continue
            candidates.append(track)
        self.metrics['measurement_opportunities'] += len(candidates)
        candidates.sort(key=lambda t: (self.deadlines.get(t.bean_ref.sequence, float('inf')),
                                      len(self.samples[t.bean_ref.sequence]), t.bean_ref.sequence))
        if not candidates:
            return
        available = max(0, self.capacity-len(self.pending))
        selected = candidates[:available]
        self.metrics['opportunities_skipped_busy'] += len(candidates)-len(selected)
        if not selected:
            return
        detections = [t.history[-1].detection for t in selected]
        matches, owners = stereo_owners(self.source, frame, analysis.detections, detections, True)
        for track in selected:
            seq = track.bean_ref.sequence
            detection = track.history[-1].detection
            component = matches.get(id(detection))
            self.attempts[seq] += 1
            self.metrics['measurement_attempts'] += 1
            self.frames[seq].add(frame.index)
            if component is not None and owners[component.component_origin_px] > 1:
                prepared, reason = None, 'shared_right_component'
            else:
                prepared, reason = self.measurer.prepare(frame, detection, frame.index, timestamp)
            if prepared is None:
                self.accept(seq, self.deadlines.get(seq), None, reason, time.monotonic_ns())
                continue
            submission = {'capture_monotonic_ns': capture_ns, 'frame_ready_monotonic_ns': ready_ns,
                          'tracked_monotonic_ns': tracked_ns, 'submitted_monotonic_ns': time.monotonic_ns()}
            self.pending.append((seq, self.worker.submit(self.measurer.measure, prepared), submission))
            self.metrics['roi_queue_peak'] = max(self.metrics['roi_queue_peak'], len(self.pending))
        self.metrics['pending_measurements'] = len(self.pending)

    def close(self):
        self.worker.shutdown(wait=True)
        self.measurer.close()
