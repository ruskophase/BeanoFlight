"""Isolated second-position evidence for All Pass-through profiling."""

import math
from dataclasses import dataclass

import cv2
import numpy as np

from beanoflight.models import Detection, Observation, TrackSnapshot

# Native pixels at the 1456 x 1088 calibration used in the validation recordings.
SEARCH_X_PX, SEARCH_Y_PX = 55, 100


@dataclass(frozen=True)
class SecondPosition:
    observation: Observation
    snapshot: TrackSnapshot
    projected_right: tuple
    component: object
    area_ratio: float
    residual_mm: float


def second_position(source, engine, frame, analysis, track, counters):
    """Look only on the first missed exposure after a single measured hit."""
    old = track.history[-1]
    if tuple(frame.native_size_px) != (1456, 1088):
        counters["outside_validated_geometry"] += 1
        return
    elapsed_ns = source.timestamp_ns(frame.index) - old.timestamp_ns
    if (
        frame.index != old.frame_index + 1
        or not 0 < elapsed_ns <= 1.5e9 / source.metadata.fps
    ):
        counters["exposure_gap"] += 1
        return
    # Use the original tracker's predicted, already advanced prior in this frame.
    cal = engine.calibration
    px, py = old.detection.centroid_px
    old_plane = cal.mm_to_pixel(old.position_mm)
    new_plane = cal.mm_to_pixel(track.state[:2])
    cx, cy = px + new_plane[0] - old_plane[0], py + new_plane[1] - old_plane[1]
    # Direct subtraction approximates distortion only for the search window.
    # The subsequent update uses the ordinary calibrated coordinate transform.
    occupied = [d.centroid_px for d in analysis.detections]
    if any(
        abs(x - cx) <= SEARCH_X_PX + 70 and abs(y - cy) <= SEARCH_Y_PX + 70
        for x, y in occupied
    ):
        counters["ordinary_detection_nearby"] += 1
        return
    # Reject competition from another live trajectory including one with no current hit.
    for other in analysis.tracks:
        if (
            other.bean_ref != track.bean_ref
            and other.status.value not in ("exited", "cancelled")
            and abs(other.x_mm - track.x_mm) < 12
            and abs(other.y_mm - track.y_mm) < 20
        ):
            counters["nearby_track"] += 1
            return
    # Reuse the normal segmentation, including components rejected by its size/shape gates.
    labels = engine.detector.component_labels
    sx, sy = (a / b for a, b in zip(labels.shape[::-1], frame.native_size_px))
    stats, centres = engine.detector.component_geometry
    choices = []
    for label, ((x0, y0, width, height, pixels), centre) in enumerate(
        zip(stats[1:], centres[1:]), 1
    ):
        x, y = centre[0] / sx, centre[1] / sy
        if abs(x - cx) > SEARCH_X_PX or abs(y - cy) > SEARCH_Y_PX:
            continue
        area = int(pixels) / (sx * sy)
        if not 0.25 <= area / old.detection.area_px <= 2:
            continue
        w, h = width / sx, height / sy
        if min(w, h) < 28 or max(w, h) > 240:
            continue
        if (
            x0 == 0
            or y0 == 0
            or x0 + width == labels.shape[1]
            or y0 + height == labels.shape[0]
        ):
            continue
        choices.append((label, x, y, area, int(x0), int(y0), int(width), int(height)))
    if len(choices) != 1:
        counters["no_unique_left_candidate"] += 1
        return
    label, x, y, area, x0, y0, width, height = choices[0]
    tile = np.s_[y0 : y0 + height, x0 : x0 + width]
    mask = (labels[tile] == label).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    hull_area = cv2.contourArea(cv2.convexHull(np.vstack(contours)))
    solidity = (
        sum(cv2.contourArea(c) for c in contours) / hull_area if hull_area else 0.0
    )
    intensity = cv2.mean(frame.detection_gray[tile], mask=mask)[0]
    detection = Detection(
        (x, y),
        (int(x0 / sx), int(y0 / sy), int(width / sx), int(height / sy)),
        round(area),
        solidity,
        (intensity,) * 3,
    )
    geo = source.locate_stereo_component(frame, detection.centroid_px)
    if not geo or any(
        (g := source.locate_stereo_component(frame, d.centroid_px))
        and g[1].component_origin_px == geo[1].component_origin_px
        for d in analysis.detections
    ):
        counters["right_support_missing_or_shared"] += 1
        return
    if math.dist(geo[0], geo[1].centroid_px) > 45:
        counters["right_support_displaced"] += 1
        return
    pos = cal.pixel_to_mm(source.undistort_point(detection.centroid_px))
    ts = source.timestamp_ns(frame.index)
    obs = Observation(frame.index, ts, detection, pos)
    trial = engine.tracker.preview_update(track.bean_ref, obs)
    if trial is None:
        counters["inconsistent_motion"] += 1
        return
    return SecondPosition(
        obs,
        trial,
        geo[0],
        geo[1],
        area / old.detection.area_px,
        math.dist(pos, track.state[:2]),
    )
