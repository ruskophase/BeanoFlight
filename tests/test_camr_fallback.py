from types import SimpleNamespace

import pytest

from beanoflight.detection import DetectorSettings
from beanoflight.machine_jobs.pipeline_measurements import PairWorker
from beanoflight.machine_jobs.shadow import enabled, PIPELINE_PROFILE
from beanoflight.machine_jobs.feature_process import source_state


def worker():
    value = object.__new__(PairWorker)
    value.source = SimpleNamespace(_stereo_refinement_threshold=18,
        _stereo_geometry_cache={'old': object()})
    value.measurer = SimpleNamespace(settings=DetectorSettings().updated(threshold=18))
    value.camr_fallback_threshold = 10
    return value


@pytest.mark.parametrize('reason', [None, 'shared_right_component',
    'invalid_or_clipped_right_silhouette', 'invalid_or_clipped_left_silhouette'])
def test_existing_measurements_and_rejections_are_not_reinterpreted(reason):
    value = worker();calls=[];prepared=object() if reason is None else None
    def prepare(*_):calls.append(value.source._stereo_refinement_threshold);return prepared,reason
    value._prepare=prepare
    assert value._prepare_with_fallback(None,None)==(prepared,reason,18,False)
    assert calls==[18]


@pytest.mark.parametrize('fail', [False, True])
def test_fallback_restores_threshold_masks_and_cache_even_after_error(fail):
    value=worker();calls=[];result=object()
    def prepare(*_):
        calls.append((value.source._stereo_refinement_threshold,value.measurer.settings.threshold))
        if len(calls)==1:return None,'stereo_crop_unavailable'
        assert not value.source._stereo_geometry_cache
        value.source._stereo_geometry_cache['fallback']=object()
        if fail:raise ValueError('bad crop')
        return result,None
    value._prepare=prepare
    if fail:
        with pytest.raises(ValueError,match='bad crop'):value._prepare_with_fallback(None,None)
    else:assert value._prepare_with_fallback(None,None)==(result,None,10,True)
    assert calls==[(18,18),(10,10)]
    assert value.source._stereo_refinement_threshold==value.measurer.settings.threshold==18
    assert not value.source._stereo_geometry_cache


def test_lower_threshold_rechecks_neighbour_ownership():
    value=worker();first=SimpleNamespace(centroid_px=(0,0));second=SimpleNamespace(centroid_px=(1,0))
    component=SimpleNamespace(component_origin_px=(0,0));calls=[]
    def locate(_frame,centre):
        calls.append((value.source._stereo_refinement_threshold,centre))
        return ((0,0),component) if value.source._stereo_refinement_threshold==10 else None
    value.source.locate_stereo_component=locate
    value.source.stereo_calibration=SimpleNamespace(project_distorted_caml_to_distorted_camr=lambda p:p)
    value.source.MAX_REFINED_COMPONENT_SIDE_PX=512
    value.source.pipeline_metadata={'stereo_max_refinement_px':64}
    item=SimpleNamespace(detections=(first,second),detection=first,timestamp_ns=1)
    assert value._prepare_with_fallback(SimpleNamespace(index=1),item)==(None,'shared_right_component',10,True)
    assert (10,second.centroid_px) in calls


def test_fallback_is_pipeline_only_and_survives_process_snapshot():
    source=SimpleNamespace(_measurement_camr_fallback_threshold=10,_measurement_profile_runtime=True,configure_statistics_processing=lambda:None)
    assert source_state(source)['_measurement_camr_fallback_threshold']==10
    assert source_state(source)['_measurement_profile_runtime'] is True
    request={'recipe':'all_pass_through','image_mode':'none','source':'live',
             'measurement_profile':PIPELINE_PROFILE,'detection_threshold':18}
    for threshold in [None,10,14]:assert enabled(dict(request,camr_fallback_threshold=threshold)) is False
    for threshold in [True,0,18,19,10.0]:
        with pytest.raises(ValueError):enabled(dict(request,camr_fallback_threshold=threshold))
    with pytest.raises(ValueError):enabled({'recipe':'all_pass_through','camr_fallback_threshold':10})
