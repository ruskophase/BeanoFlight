import json
from pathlib import Path

import numpy as np
import pytest

from beanoflight.machine_jobs.diagnostic_clips import DiagnosticClips
from beanoflight.machine_jobs.shadow import enabled,PIPELINE_PROFILE
from beanoflight.source import RawReplayFrame


def frame(index, *, owned=True):
    raw=np.full((20,30),index,np.uint16)
    if owned:raw=np.frombuffer(raw.tobytes(),np.uint16).reshape(20,30)
    return RawReplayFrame(index,Path(f'CamL/{index}.raw'),np.full((10,15),index,np.uint8),
                         (30,20),None,raw,right_frame_index=index,right_timestamp_ns=index*16666667,
                         right_path=Path(f'CamR/{index}.raw'),_right_mosaic=raw)


def observe(recorder,index,seq=1,observed=True):
    value=frame(index)
    recorder.observe(value,index*16666667,np.full((10,15),int(observed),np.int32),[],
                     [{'bean_sequence':seq,'observed_on_this_frame':observed}])
    value.close()


def test_failure_keeps_past_and_future_frames_without_writing_during_capture(tmp_path):
    recorder=DiagnosticClips(1,'repeatable')
    for index in range(5):observe(recorder,index,observed=index in (1,2))
    recorder.event('bean',{'bean_sequence':1,'sample_count':1})
    observe(recorder,5,observed=False)
    assert list(tmp_path.iterdir())==[]
    result=recorder.save_after_stop(tmp_path)
    assert result['clips_saved']==1 and result['frame_pairs_saved']==5
    manifest=json.loads((tmp_path/'manifest.json').read_text())
    assert manifest['clips'][0]['kind']=='incomplete'
    assert manifest['clips'][0]['complete']
    assert manifest['clips'][0]['requested_frame_indices']==[0,1,2,3,4]
    for row in manifest['frames']:
        with np.load(tmp_path/row['path'],allow_pickle=False) as evidence:
            assert np.all(evidence['caml_raw']==row['frame_index'])
            assert np.all(evidence['camr_raw']==row['frame_index'])
    assert not recorder.records and recorder.resident_bytes==0


def test_retention_budget_drops_evidence_without_disrupting_frame_processing(tmp_path):
    recorder=DiagnosticClips(1,'repeatable',max_bytes=20000,ring_frames=2)
    for index in range(20):
        observe(recorder,index)
        recorder.event('pipeline_ready',{'bean_sequence':1,'available_before_deadline':False,
            'ready_monotonic_ns':20,'nominal_decision_deadline_monotonic_ns':10})
        assert recorder.resident_bytes<=recorder.max_bytes
    result=recorder.save_after_stop(tmp_path)
    assert result['peak_retained_bytes']<=20000
    assert result['skipped']


def test_event_overload_is_explicit_and_does_not_block():
    recorder=DiagnosticClips(1,'seed')
    for _ in range(150):recorder.event('bean',{'bean_sequence':1,'sample_count':0})
    assert recorder.events.qsize()==128
    assert recorder.skipped['event_queue_full']==22


def test_successful_tracks_do_not_trigger_failure_clips(tmp_path):
    recorder=DiagnosticClips(1,'seed')
    for index in range(4):observe(recorder,index)
    recorder.event('bean',{'bean_sequence':1,'sample_count':2})
    recorder.event('pipeline_ready',{'available_before_deadline':True})
    result=recorder.save_after_stop(tmp_path)
    assert result['clips_saved']==result['frame_pairs_saved']==0


def test_capture_gap_and_late_completion_keep_event_identity(tmp_path):
    recorder=DiagnosticClips(1,'seed')
    for index in range(4):observe(recorder,index)
    recorder.event('reader_sequence_gap',{'previous':{'index':2},'current':{'index':3},
                                         'skipped_right_exposures':2})
    recorder.event('pipeline_ready',{'bean_sequence':1,'available_before_deadline':False,
        'ready_monotonic_ns':2000000,'nominal_decision_deadline_monotonic_ns':1000000})
    for index in (4,5):observe(recorder,index,observed=False)
    recorder.save_after_stop(tmp_path)
    clips=json.loads((tmp_path/'manifest.json').read_text())['clips']
    assert {c['kind'] for c in clips}=={'late','capture_gap'}
    assert next(c for c in clips if c['kind']=='late')['details']['late_ms']==1
    assert next(c for c in clips if c['kind']=='capture_gap')['details']['skipped_right_exposures']==2


def test_writable_raw_is_detached_and_future_tail_is_marked_incomplete(tmp_path):
    recorder=DiagnosticClips(1,'seed')
    value=frame(0,owned=False)
    recorder.observe(value,0,np.zeros((10,15),np.int32),[],
                     [{'bean_sequence':1,'observed_on_this_frame':True}])
    value.mosaic[:]=200
    recorder.event('bean',{'bean_sequence':1,'sample_count':0})
    recorder.save_after_stop(tmp_path)
    manifest=json.loads((tmp_path/'manifest.json').read_text())
    assert not manifest['clips'][0]['complete']
    with np.load(tmp_path/'00000000.npz',allow_pickle=False) as data:
        assert not data['caml_raw'].any()


def test_clip_option_requires_explicit_diagnostic_profile():
    request={'recipe':'all_pass_through','image_mode':'none','measurement_profile':PIPELINE_PROFILE,
             'diagnostic_clips':True}
    assert enabled(request) is False
    for changes in ({'diagnostic_clips':'true'},{'recipe':'select_all'},
                    {'measurement_profile':'stereo_full_roi_v1'}):
        with pytest.raises(ValueError):enabled(dict(request,**changes))


def test_random_sample_offsets_are_pinned_to_job_identity():
    first=DiagnosticClips(60,'fixed-job');second=DiagnosticClips(60,'fixed-job')
    assert first.sample_offsets_initial==second.sample_offsets_initial
    assert len(first.sample_offsets_initial)==3


def test_camr_recovery_keeps_measured_pair_and_bounded_context(tmp_path):
    recorder=DiagnosticClips(1,'seed')
    for index in range(4):observe(recorder,index)
    recorder.event('measurement',{'bean_sequence':1,'frame_index':2,
        'stereo_low_contrast_recovery':True,'stereo_foreground_threshold':10})
    recorder.event('measurement',{'bean_sequence':1,'frame_index':3,
        'stereo_low_contrast_recovery':False})
    for index in (4,5):observe(recorder,index,observed=False)
    assert list(tmp_path.iterdir())==[]
    recorder.save_after_stop(tmp_path)
    clips=json.loads((tmp_path/'manifest.json').read_text())['clips']
    assert len(clips)==1 and clips[0]['kind']=='camr_recovery'
    assert clips[0]['complete'] and clips[0]['saved_frame_indices']==[1,2,3,4]
    assert clips[0]['details']['foreground_threshold']==10
