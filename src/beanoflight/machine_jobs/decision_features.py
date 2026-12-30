"""Calibrated decision-only stereo measurements. Works directly on in-memory RAW."""

import math
from collections import Counter
from dataclasses import dataclass

import cv2
import numpy as np

from beanoflight.detection import DetectorSettings
from beanoflight.statistics_features import foreground_mask, local_area_scale

_EROSION = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))


@dataclass(frozen=True)
class DecisionFeatures:
    caml_lab_l_mean: float
    camr_lab_l_mean: float
    caml_area_mm2: float
    camr_area_mm2: float

    @property
    def projected_area_geomean_mm2(self):
        return math.sqrt(self.caml_area_mm2 * self.camr_area_mm2)


def measure_view(processor, mosaic, evidence, centre, to_mm):
    """Use the reference silhouette/erosion and OpenCV Lab mean on a tight calibrated ROI."""
    mask, (ox, oy) = evidence
    x, y, width, height = cv2.boundingRect(mask)
    if not width or not height:
        return None
    left, top = ox + x, oy + y
    h, w = mosaic.shape
    if min(left, top, w - left - width, h - top - height) < 1:
        return None
    silhouette = np.ascontiguousarray(mask[y : y + height, x : x + width])
    area = cv2.countNonZero(silhouette)
    if area < 25:
        return None
    roi = processor.extract_region(mosaic, left, top, width, height)
    colour = cv2.erode(silhouette, _EROSION)
    if cv2.countNonZero(colour) < max(25, round(area * 0.55)):
        colour = silhouette
    pixels = roi[colour > 0]
    lab = cv2.cvtColor(pixels.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB)
    lightness = float(np.mean(lab[:, 0, 0].astype(np.float32) * (100.0 / 255.0)))
    return lightness, area * local_area_scale(centre, to_mm)


def right_mask(read_tile, background, component, settings, *, full_retry=True):
    """Select the reference 3x3-close component near the 5x5-close stereo localizer."""
    cx, cy = component.centroid_px
    height, width = background.shape
    radius = math.ceil(max(component.component_size_px) / 2 + 40)
    left = max(0, math.floor((cx - radius) / 2))
    top = max(0, math.floor((cy - radius) / 2))
    right = min(width, math.ceil((cx + radius) / 2))
    bottom = min(height, math.ceil((cy + radius) / 2))
    regions = [(left, top, right, bottom)]
    if full_retry:
        regions.append((0, 0, width, height))
    for x0, y0, x1, y1 in regions:
        tile = np.s_[y0:y1, x0:x1]
        mask = foreground_mask(read_tile((x0, y0, x1, y1)), background[tile], settings)
        count, labels, stats, centres = cv2.connectedComponentsWithStats(
            mask, connectivity=8
        )
        choices = []
        for label in range(1, count):
            if stats[label, cv2.CC_STAT_AREA] * 4 < 100:
                continue
            x, y = centres[label]
            distance = math.hypot(2 * (x0 + x) - cx, 2 * (y0 + y) - cy)
            if distance <= 24:
                choices.append((distance, label))
        if not choices:
            continue
        _, label = min(choices)
        x, y, w, h, _ = stats[label]
        # A component near an artificial tile edge could be truncated or affected
        # by the blur/morphology border. Recalculate in the full image in that case.
        if (
            (x0 and x < 8)
            or (y0 and y < 8)
            or (x1 < width and x1 - x0 - x - w < 8)
            or (y1 < height and y1 - y0 - y - h < 8)
        ):
            continue
        compact = (labels[y : y + h, x : x + w] == label).astype(np.uint8) * 255
        native = cv2.resize(compact, (2 * w, 2 * h), interpolation=cv2.INTER_NEAREST)
        return native, (2 * (x0 + x), 2 * (y0 + y))
    return None


def stereo_owners(source, frame, detections, needed, screen):
    """Include every detection able to claim the same right-component origin."""
    matches = {}

    def locate(detection):
        match = source.locate_stereo_component(frame, detection.centroid_px)
        if match:
            matches[id(detection)] = match[1]

    if screen:
        for detection in needed:
            locate(detection)
        known = {id(d) for d in needed}
        origins = [c.component_origin_px for c in matches.values()]
        side = source.MAX_REFINED_COMPONENT_SIDE_PX
        distance = source.pipeline_metadata["stereo_max_refinement_px"]
        for detection in detections:
            if id(detection) in known or not origins:
                continue
            px, py = source.stereo_calibration.project_distorted_caml_to_distorted_camr(
                detection.centroid_px
            )
            # A matching right centroid must lie inside its component's largest
            # allowed box and within the configured refinement radius of this projection.
            if any(
                math.hypot(max(x - px, 0, px - x - side), max(y - py, 0, py - y - side))
                <= distance
                for x, y in origins
            ):
                locate(detection)
    else:
        for detection in detections:
            locate(detection)
    return matches, Counter(c.component_origin_px for c in matches.values())


class DecisionMeasurer:
    """Reuse tracking silhouettes and stereo localization before releasing the frame."""

    def __init__(self, source, detector, calibration, *, right_worker=None):
        self.source = source
        self.mask_settings = DetectorSettings().updated(close_kernel=3)
        self.background = source.right_background_gray()
        self.fallback = source.right_background_gray(dual_green=True)
        self.detector = detector
        self.right_worker = right_worker
        self.left, self.right = source.configure_statistics_processing()
        self.left_mm = lambda p: calibration.pixel_to_mm(source.undistort_point(p))
        self.right_mm = lambda p: calibration.pixel_to_mm(
            source.stereo_calibration.project_distorted_camr_to_undistorted_caml(p)
        )

    def measure(self, frame, detection, component, *, defer_full_search=False):
        if component is None:
            return None, "no_stereo_match"
        left = self.detector.component_mask_evidence(detection)
        if left is None:
            return None, "no_left_component"
        pending = (
            self.right_worker.submit(
                self._measure_right, frame, component, defer_full_search
            )
            if self.right_worker
            else None
        )
        try:
            lf = measure_view(
                self.left, frame.mosaic, left, detection.centroid_px, self.left_mm
            )
        finally:
            # Both views must release their RAW references before the caller releases the frame.
            if pending is not None:
                rf, reason = pending.result()
        if lf is None:
            return None, "left_silhouette_incomplete"
        if pending is None:
            rf, reason = self._measure_right(frame, component, defer_full_search)
        if rf is None:
            return None, reason
        return DecisionFeatures(lf[0], rf[0], lf[1], rf[1]), None

    def _measure_right(self, frame, component, defer_full_search):
        right = right_mask(
            lambda b: self.source.right_detection_tile(frame, b),
            self.background,
            component,
            self.mask_settings,
            full_retry=not defer_full_search,
        )
        if right is None and defer_full_search:
            return None, "right_component_unresolved_in_local_region"
        if right is None:
            right = right_mask(
                lambda b: self.source.right_detection_tile(frame, b, dual_green=True),
                self.fallback,
                component,
                self.mask_settings,
            )
        if right is None:
            return None, "no_right_measurement_component"
        rf = measure_view(
            self.right, frame.right_mosaic, right, component.centroid_px, self.right_mm
        )
        if rf is None:
            return None, "right_silhouette_incomplete"
        return rf, None
