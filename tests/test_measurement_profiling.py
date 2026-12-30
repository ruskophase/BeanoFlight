from types import SimpleNamespace

import cv2
import numpy as np

from beanoflight.machine_jobs.measurements import Measurements


def fixture():
    gray = np.zeros((320, 320), np.uint8)
    cv2.ellipse(gray, (160, 160), (24, 14), 20, 0, 360, 150, -1)
    image = np.full((320, 320, 3), (70, 110, 160), np.uint8)
    pair = SimpleNamespace(caml_centroid_px=(320., 320.), camr_centroid_px=(320., 320.),
                           right_frame_index=3, synchronization_delta_ns=0,
                           refinement_distance_px=0.)
    prepared = SimpleNamespace(pair=pair, source_size_px=320,
                               caml_materializer=lambda: image.copy(),
                               camr_materializer=lambda: image.copy())
    source = SimpleNamespace(right_background_gray=lambda **kw: np.zeros_like(gray),
        right_detection_gray=lambda frame, **kw: frame.detection_gray,
        prepare_stereo_crop=lambda *args, **kwargs: prepared,
        undistort_point=lambda p: p,
        stereo_calibration=SimpleNamespace(project_distorted_camr_to_undistorted_caml=lambda p: p))
    calibration = SimpleNamespace(pixel_to_mm=lambda p: (p[0] * .1, p[1] * .1))
    return source, calibration, SimpleNamespace(detection_gray=gray)


def test_profiling_keeps_measurements_and_crops_identical():
    source, calibration, frame = fixture()
    m = Measurements(source, np.zeros_like(frame.detection_gray), calibration)
    try:
        plain, reason = m.measure(frame, (320., 320.), 3, 100)
        assert reason is None and m.last_timing is None
        m.profile = True
        measured, reason = m.measure(frame, (320., 320.), 4, 200)
        assert reason is None
        ignored = {'measurement_ms', 'timestamp_ns', 'frame_index'}
        assert {k:v for k,v in plain[0].items() if k not in ignored} == {
            k:v for k,v in measured[0].items() if k not in ignored}
        np.testing.assert_array_equal(plain[1], measured[1])
        np.testing.assert_array_equal(plain[2], measured[2])
        timing = m.last_timing
        assert timing['started_monotonic_ns'] < timing['completed_monotonic_ns']
        assert timing['reason'] is None
        assert {'stereo_preparation', 'foreground_left', 'component_right',
                'calibrated_crop_left', 'features_left', 'features_right',
                'paired_geometry'} <= timing['stages_ms'].keys()
        assert all(v >= 0 for v in timing['stages_ms'].values())
    finally:
        m.close()


def test_failed_preparation_is_profiled_without_stale_success():
    source, calibration, frame = fixture()
    m = Measurements(source, np.zeros_like(frame.detection_gray), calibration)
    m.profile = True
    try:
        m.measure(frame, (320., 320.), 3, 100)
        source.prepare_stereo_crop = lambda *args, **kwargs: None
        assert m.measure(frame, (320., 320.), 4, 200) == (None, 'stereo_crop_unavailable')
        assert m.last_timing['frame_index'] == 4
        assert m.last_timing['reason'] == 'stereo_crop_unavailable'
        assert set(m.last_timing['stages_ms']) == {'stereo_preparation'}
    finally:
        m.close()
