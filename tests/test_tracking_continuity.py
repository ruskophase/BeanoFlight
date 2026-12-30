"""Continuity must recover observations without creating IDs or swapping beans."""

import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from beanoflight.detection import DetectorSettings, RawGreenDetector
from beanoflight.models import Detection, Observation
from beanoflight.tracking import TrackerSettings, TrackManager, _unambiguous_assignment


def observation(frame, x, y, area=3000):
    return Observation(frame, frame*16_666_667,
                       Detection((200+x, 100+y), (160, 30, 80, 60), area, .9, (50, 50, 50)), (x, y))


def manager():
    return TrackManager(top_y_mm=-37, bottom_y_mm=37,
                        settings=TrackerSettings(continuity_checks=True), run_id='continuity')


def test_narrow_component_continues_tentative_track_and_counts_real_positions():
    tracker = manager()
    first, = tracker.update([observation(0, 0, -31)], 0)
    small = observation(1, .1, -18, 1200)
    second, = tracker.update([], small.timestamp_ns, continuations=[small])
    third = observation(2, .2, -2, 1500)
    last, = tracker.update([], third.timestamp_ns, continuations=[third])
    assert first.bean_ref == second.bean_ref == last.bean_ref
    assert last.hits == 3 and last.history[-2:] == (small, third)
    missed, = tracker.update([], 50_000_001)
    assert missed.hits == 3 and len(missed.history) == 3


def test_continuation_cannot_create_public_or_pending_birth():
    tracker = manager()
    assert tracker.update([], 0, continuations=[observation(0, 0, -31, 1200)]) == ()
    assert tracker.active_count == tracker.pending_birth_count == tracker.suppressed_count == 0


def test_continuation_requires_guarded_matching():
    tracker = TrackManager(top_y_mm=-37, bottom_y_mm=37)
    with pytest.raises(ValueError, match='guarded'):
        tracker.update([], 0, continuations=[observation(0, 0, -31, 1200)])


def test_close_small_original_wins_over_similarly_sized_neighbour():
    tracker = manager()
    first, = tracker.update([observation(0, 0, -31)], 0)
    small = observation(1, .1, -18, 1200)
    neighbour = observation(1, 3, -18)
    updates = tracker.update([neighbour], small.timestamp_ns, continuations=[small])
    continued = next(t for t in updates if t.bean_ref == first.bean_ref)
    assert continued.history[-1] == small


def test_large_sideways_jump_cannot_steal_tentative_id():
    tracker = manager()
    first, = tracker.update([observation(0, 0, -31)], 0)
    wrong = observation(1, 10, -18)
    updates = tracker.update([wrong], wrong.timestamp_ns)
    assert next(t for t in updates if t.bean_ref == first.bean_ref).hits == 1


def test_incoming_bean_cannot_inherit_id_after_two_misses():
    # Same geometry as saved track 126: a later incoming bean is above and
    # sideways from the old bean. Large predicted covariance is not permission.
    tracker = manager()
    first, = tracker.update([observation(0, 0, -20)], 0)
    tracker.update([], 16_666_667)
    tracker.update([], 33_333_334)
    incoming = observation(3, 0, -31)
    updates = tracker.update([incoming], incoming.timestamp_ns)
    old = next(t for t in updates if t.bean_ref == first.bean_ref)
    assert old.hits == 1
    new = next(t for t in updates if t.history[-1] == incoming)
    assert new.bean_ref != old.bean_ref and new.hits == 1


def test_disputed_observations_do_not_become_duplicate_births():
    tracker = manager()
    tracker.update([observation(0, 0, -31)], 0)
    candidates = [observation(1, -.1, -18), observation(1, .1, -18)]
    updates = tracker.update(candidates, candidates[0].timestamp_ns)
    assert len(updates) == 1 and updates[0].hits == 1
    assert {r.reason for r in tracker.last_rejections} == {'ambiguous track association'}


def test_clear_match_does_not_suppress_birth_of_a_different_bean():
    tracker = manager()
    first, = tracker.update([observation(0, 0, -31)], 0)
    continued = observation(1, .1, -18)
    incoming = observation(1, 3, -15)
    updates = tracker.update([continued, incoming], continued.timestamp_ns)
    assert len(updates) == 2
    assert next(t for t in updates if t.bean_ref == first.bean_ref).history[-1] == continued
    assert next(t for t in updates if t.bean_ref != first.bean_ref).history == (incoming,)


def test_off_centre_small_fragment_does_not_pull_a_stable_track_sideways():
    tracker = manager()
    tracker.update([observation(0, 0, -31)], 0)
    second = observation(1, .1, -18)
    tracker.update([second], second.timestamp_ns)
    partial = observation(2, -2.6, -2, 1200)
    missed, = tracker.update([], partial.timestamp_ns, continuations=[partial])
    assert missed.hits == 2 and missed.history[-1] == second
    returned = observation(3, .3, 17)
    recovered, = tracker.update([returned], returned.timestamp_ns)
    assert recovered.hits == 3 and recovered.history[-1] == returned


def test_small_recovered_silhouette_has_appropriately_larger_position_uncertainty():
    tracker = manager()
    tracker.update([observation(0, 0, -31)], 0)
    second = observation(1, .1, -18)
    tracker.update([second], second.timestamp_ns)
    partial = observation(2, 1.5, -2, 1200)
    recovered, = tracker.update([], partial.timestamp_ns, continuations=[partial])
    assert recovered.hits == 3
    assert recovered.covariance[0][0] > tracker.settings.measurement_sigma_mm**2
    returned = observation(3, .3, 17)
    fourth, = tracker.update([returned], returned.timestamp_ns)
    assert fourth.hits == 4 and fourth.history[-1] == returned


def test_unique_mutual_assignment_abstains_on_ties_and_handles_many_candidates():
    assert _unambiguous_assignment(np.array([[.1, .12], [.12, .1]]), .05) == ()
    costs = np.full((3, 100), np.inf)
    costs[0, 90], costs[1, 50], costs[2, 70] = .1, .2, .3
    assert _unambiguous_assignment(costs, .05) == ((0, 90), (1, 50), (2, 70))
    assert _unambiguous_assignment(np.empty((0, 3)), .05) == ()
    assert _unambiguous_assignment(np.empty((3, 0)), .05) == ()


def detection_frame(gray):
    return SimpleNamespace(detection_gray=gray, native_size_px=(400, 300))


def detector():
    return RawGreenDetector(DetectorSettings(blur_kernel=1, close_kernel=1, open_kernel=1),
                            collect_continuations=True)


def test_small_solid_mask_is_retained_for_numerical_workers_without_new_birth():
    gray = np.zeros((150, 200), np.uint8)
    cv2.ellipse(gray, (100, 70), (9, 16), 0, 0, 360, 150, -1)
    d = detector()
    result = d.detect(detection_frame(gray), np.zeros_like(gray))
    assert result.detections == () and len(result.continuations) == 1
    candidate, = result.continuations
    mask, origin = d.component_mask_evidence(candidate)
    assert np.count_nonzero(mask) == candidate.area_px
    assert origin[0] < candidate.centroid_px[0] and origin[1] < candidate.centroid_px[1]


def test_clipped_and_fragmented_masks_are_not_relaxed_continuations():
    gray = np.zeros((150, 200), np.uint8)
    cv2.rectangle(gray, (0, 20), (18, 50), 150, -1)
    cv2.rectangle(gray, (80, 40), (98, 80), 150, -1)
    cv2.rectangle(gray, (85, 45), (98, 75), 0, -1)
    d = detector()
    result = d.detect(detection_frame(gray), np.zeros_like(gray))
    assert result.detections == result.continuations == ()


def test_diagnostic_options_reject_wrong_types_and_production_recipes():
    from beanoflight.machine_jobs.shadow import enabled
    request = dict(recipe='all_pass_through', image_mode='none', measurement_profile='stereo_pipeline_v2')
    for bad in [True, 0, 256, 18.5, '18']:
        with pytest.raises(ValueError, match='Detection threshold'):
            enabled(dict(request, detection_threshold=bad))
    with pytest.raises(ValueError, match='continuity'):
        enabled(dict(request, tracking_continuity='yes'))
    with pytest.raises(ValueError, match='Pipeline options'):
        enabled(dict(recipe='all_pass_through', detection_threshold=18))


_CAPTURED_CASES = json.loads((Path(__file__).parent / 'fixtures/tracking_continuity_cases.json').read_text())['cases']


@pytest.mark.parametrize('case', _CAPTURED_CASES, ids=[c['name'] for c in _CAPTURED_CASES])
def test_reviewed_physical_bean_retains_three_real_positions_without_id_switch(case):
    tracker = TrackManager(top_y_mm=case['top_y_mm'], bottom_y_mm=case['bottom_y_mm'],
                           settings=TrackerSettings(continuity_checks=True), run_id=case['name'])
    histories = {}
    for frame in case['frames']:
        def observations(key):
            return [Observation(frame['index'], frame['timestamp_ns'], Detection(**v['detection']),
                                tuple(v['position_mm'])) for v in frame[key]]
        updates = tracker.update(observations('births'), frame['timestamp_ns'],
                                 continuations=observations('continuations'))
        histories.update({t.bean_ref: t.history for t in updates})
    anchors = {f:(x,y) for f,x,y in case['anchors']}

    def distance(observation):
        return np.linalg.norm(np.subtract(observation.detection.centroid_px, anchors[observation.frame_index]))

    best = max(histories.values(), key=lambda history: sum(
        o.frame_index in anchors and distance(o) < 50 for o in history))
    anchored = [o for o in best if o.frame_index in anchors]
    assert len(anchored) >= 3
    assert all(distance(o) < 50 for o in anchored), 'The ID jumped to a neighbouring bean'


def test_three_pixel_right_closing_keeps_captured_adjacent_beans_separate():
    from beanoflight.source import MMapRawVideoSource
    # Actual CamR green-plane evidence: lighter-feed run, reader frame 974.
    fixture = Path(__file__).parent / 'fixtures/camr_adjacent_beans_20261229.npz'
    with np.load(fixture, allow_pickle=False) as arrays:
        green = arrays['green']
        background = arrays['background_blurred']
        points = arrays['projected_px']
    source = object.__new__(MMapRawVideoSource)
    source._stereo_refinement_threshold = 18
    source._stereo_max_refinement_px = 64
    source._stereo_open_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    origins = {}
    for kernel in (5, 3):
        source._stereo_close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel, kernel))
        components = [source._foreground_component(green, background,
            native_left=0, native_top=0, native_right=green.shape[1]*2,
            native_bottom=green.shape[0]*2, projected_px=tuple(p)) for p in points]
        assert all(c is not None for c in components)
        origins[kernel] = [c.component_origin_px for c in components]
    assert origins[5][0] == origins[5][1]
    assert origins[3][0] != origins[3][1]
