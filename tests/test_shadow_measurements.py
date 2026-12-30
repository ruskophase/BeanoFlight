from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from beanoflight.machine_jobs import shadow
from beanoflight.machine_jobs.decision_features import DecisionFeatures
from beanoflight.machine_jobs.shadow import PROFILE, enabled


def test_shadow_is_opt_in_and_requires_numeric_pass_through():
    r = {"recipe": "all_pass_through", "image_mode": "none"}
    assert not enabled(r)
    assert enabled(dict(r, measurement_profile=PROFILE))
    for change in (
        {"recipe": "live_cutoff_v1"},
        {"image_mode": "raw"},
        {"image_mode": "stereo"},
        {"fastcam": {}},
        {"cutoff": {}},
        {"measurement_profile": "other"},
    ):
        with pytest.raises(ValueError):
            enabled({**r, "measurement_profile": PROFILE, **change})


def test_provisional_profile_is_restricted_to_nonselective_numeric_jobs():
    request = {"recipe": "all_pass_through", "image_mode": "none", "measurement_profile": shadow.PROVISIONAL_PROFILE}
    assert enabled(request)
    for change in (
        {"recipe": "live_cutoff_v1"},
        {"image_mode": "stereo"},
        {"fastcam": {}},
        {"cutoff": {}},
    ):
        with pytest.raises(ValueError):
            enabled(request | change)


@pytest.mark.parametrize("crossing_ms,expected_ready", [(60, True), (45, False)])
def test_first_pair_survives_until_confirmation(
    monkeypatch, crossing_ms, expected_ready
):
    measure = Mock()
    measure.measure.return_value = (DecisionFeatures(20, 21, 16, 25), None)
    monkeypatch.setattr(shadow, "DecisionMeasurer", lambda *args, **kwargs: measure)
    monkeypatch.setattr(shadow, "stereo_owners", lambda *args: ({}, {}))
    ticks = iter([20_000_000, 23_000_000, 46_000_000])
    monkeypatch.setattr(
        shadow, "time", SimpleNamespace(monotonic_ns=lambda: next(ticks))
    )
    events = {}
    metrics = Counter()
    monitor = shadow.ShadowMeasurements(
        None, None, None, None, 4, metrics, events.__setitem__
    )
    hit = SimpleNamespace(frame_index=1, detection=object())
    track = SimpleNamespace(bean_ref=SimpleNamespace(sequence=7), history=[hit])
    analysis = SimpleNamespace(tracks=[track], detections=[hit.detection])
    frame = SimpleNamespace(index=1, right_frame_index=31)
    to_host = int
    monitor.observe(frame, analysis, {}, {}, 0, 0, 18_000_000, 19_000_000, to_host)
    assert not events
    frame.index = hit.frame_index = 2
    prediction = SimpleNamespace(crossing_timestamp_ns=crossing_ms * 1_000_000)
    monitor.observe(
        frame,
        analysis,
        {7: prediction},
        {7: {}},
        20_000_000,
        20_000_000,
        43_000_000,
        45_000_000,
        to_host,
    )
    samples, attempts = monitor.finish(7)
    assert attempts == len(samples) == 1
    measure.measure.assert_called_once()
    assert samples[0]["frame_index"] == 1
    assert samples[0]["projected_area_geomean_mm2"] == 20
    assert samples[0]["used_for_decision"] is False
    assert events["shadow_bean"]["numeric_on_time"] is True
    assert events["shadow_bean"]["confirmed_ready_on_time"] is expected_ready
    assert events["shadow_bean"]["fresh_ready_on_time"] is expected_ready
