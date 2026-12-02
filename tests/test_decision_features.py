"""Numeric and edge cases for the in-memory decision prototype. No hardware."""

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from beanoflight.detection import DetectorSettings
from beanoflight.machine_jobs.decision_features import (
    DecisionFeatures,
    measure_view,
    right_mask,
)
from beanoflight.statistics_features import (
    component_crop_mask,
    extract_view_features,
    foreground_mask,
)


class ImageProcessor:
    def __init__(self, image):
        self.image = image

    def extract_region(self, mosaic, left, top, width, height):
        return self.image[top : top + height, left : left + width]


def test_compact_calibrated_lightness_and_area_match_reference():
    rng = np.random.default_rng(472)
    image = rng.integers(0, 256, (120, 140, 3), dtype=np.uint8)
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.ellipse(mask, (79, 63), (24, 14), 15, 0, 360, 255, -1)
    ref = extract_view_features(image, mask, area_scale_mm2_per_px=0.25).values
    x, y, w, h = cv2.boundingRect(mask)
    result = measure_view(
        ImageProcessor(image),
        mask,
        (mask[y : y + h, x : x + w], (x, y)),
        (79, 63),
        lambda p: (p[0] / 2, p[1] / 2),
    )
    assert result == (ref["lab_l_mean"], ref["area_mm2"])
    assert DecisionFeatures(1, 2, 9, 4).projected_area_geomean_mm2 == 6


@pytest.mark.parametrize("origin", [(0, 3), (1, 0), (20, 3), (3, 20)])
def test_sensor_edge_is_never_a_complete_measurement(origin):
    image = np.zeros((30, 30, 3), np.uint8)
    mask = np.full((10, 10), 255, np.uint8)
    assert (
        measure_view(
            ImageProcessor(image), image[:, :, 0], (mask, origin), (8, 8), lambda p: p
        )
        is None
    )


@pytest.mark.parametrize("size", [(19, 12), (55, 4)])
def test_tile_selects_same_component_as_the_full_foreground(size):
    gray = np.zeros((160, 190), np.uint8)
    cv2.ellipse(gray, (96, 84), size, 6, 0, 360, 220, -1)
    cv2.circle(gray, (64, 60), 7, 180, -1)
    bg = np.zeros_like(gray)
    settings = DetectorSettings()
    component = SimpleNamespace(
        centroid_px=(192.0, 168.0), component_size_px=(18.0, 18.0)
    )
    actual, (x, y) = right_mask(
        lambda b: gray[b[1] : b[3], b[0] : b[2]], bg, component, settings
    )
    native = np.zeros((320, 380), np.uint8)
    native[y : y + actual.shape[0], x : x + actual.shape[1]] = actual
    expected = component_crop_mask(
        foreground_mask(gray, bg, settings),
        (192.0, 168.0),
        150,
        maximum_distance_px=24.0,
    )
    np.testing.assert_array_equal(native[93:243, 117:267], expected)


@pytest.mark.parametrize("parallel", [False, True])
def test_stereo_pair_requires_both_views_on_the_same_frame(monkeypatch, parallel):
    from concurrent.futures import ThreadPoolExecutor

    from beanoflight.machine_jobs import decision_features as features

    marker = object()
    frame = SimpleNamespace(mosaic=marker)
    measurer = object.__new__(features.DecisionMeasurer)
    measurer.left = marker
    measurer.left_mm = lambda p: p
    measurer.detector = SimpleNamespace(component_mask_evidence=lambda det: marker)
    detection = SimpleNamespace(centroid_px=(4, 4))
    monkeypatch.setattr(features, "measure_view", lambda *args: (24.0, 16.0))
    with ThreadPoolExecutor(1) as worker:
        measurer.right_worker = worker if parallel else None

        def right_only(actual_frame, component, defer_full_search):
            assert actual_frame is frame
            return (32.0, 25.0), None

        monkeypatch.setattr(measurer, "_measure_right", right_only)
        value, reason = measurer.measure(frame, detection, marker)
        assert reason is None and value == DecisionFeatures(24.0, 32.0, 16.0, 25.0)
        monkeypatch.setattr(
            measurer,
            "_measure_right",
            lambda *args: (None, "no_right_measurement_component"),
        )
        assert measurer.measure(frame, detection, marker) == (
            None,
            "no_right_measurement_component",
        )
        assert measurer.measure(frame, detection, None) == (None, "no_stereo_match")


def test_screening_keeps_every_possible_competing_owner():
    from beanoflight.machine_jobs.decision_features import stereo_owners

    bean = SimpleNamespace(centroid_px=(120.0, 120.0))
    competing = SimpleNamespace(centroid_px=(524.0, 460.0))
    distant = SimpleNamespace(centroid_px=(800.0, 700.0))
    component = SimpleNamespace(component_origin_px=(100, 100))
    visits = []

    def locate(frame, point):
        visits.append(point)
        return (point, component) if point != distant.centroid_px else None

    source = SimpleNamespace(
        MAX_REFINED_COMPONENT_SIDE_PX=360,
        stereo_calibration=SimpleNamespace(
            project_distorted_caml_to_distorted_camr=lambda p: p
        ),
        pipeline_metadata={"stereo_max_refinement_px": 64.0},
        locate_stereo_component=locate,
    )
    detections = [bean, competing, distant]
    full, ownership = stereo_owners(source, object(), detections, [bean], False)
    visits.clear()
    screened, screened_ownership = stereo_owners(
        source, object(), detections, [bean], True
    )
    assert screened == full and screened_ownership == ownership == {(100, 100): 2}
    assert visits == [bean.centroid_px, competing.centroid_px]
