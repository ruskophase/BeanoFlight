from collections import Counter, defaultdict
from concurrent.futures import Future
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from beanoflight.source import RawCropProcessor
from beanoflight.statistics_features import component_crop_mask
from beanoflight.machine_jobs.roi_measurements import ROIMonitor, prepare_region
from beanoflight.machine_jobs.shadow import enabled, ROI_PROFILE


@pytest.mark.parametrize('scale', [1, 2, 3])
@pytest.mark.parametrize('size', [31, 32, 63, 64])
def test_label_tile_expansion_matches_full_native_mask(scale, size):
    selected = np.zeros((100, 140), np.uint8)
    cv2.ellipse(selected,(63,45),(14,9),24,0,360,255,-1)
    foreground=selected.copy()
    cv2.rectangle(foreground,(100,15),(110,30),255,-1)
    native=cv2.resize(selected,(140*scale,100*scale),interpolation=cv2.INTER_NEAREST)
    for shift in (.0, .49, .51, 1.0):
        centre=(63*scale+shift,45*scale+shift)
        left,top=round(centre[0])-size//2,round(centre[1])-size//2
        actual=component_crop_mask(foreground,centre,size,native_scale=scale,maximum_distance_px=12.)
        np.testing.assert_array_equal(actual,native[top:top+size,left:left+size])


def test_detached_raw_region_survives_reused_camera_buffer():
    processor=object.__new__(RawCropProcessor)
    processor._process=lambda raw,**kwargs:raw.copy()
    raw=np.arange(80*100,dtype=np.uint16).reshape(80,100)
    expected=processor.extract_region(raw,21,17,30,22)
    materialize=processor.prepare_region(raw,21,17,30,22)
    raw[:]=0
    np.testing.assert_array_equal(materialize(),expected)


def test_opencv_component_coordinates_can_be_written_to_numerical_journal():
    processor=SimpleNamespace(prepare_region=lambda *args:lambda:None)
    region=prepare_region(processor,np.zeros((100,100),np.uint16),
                          (np.ones((20,30),np.uint8),(np.int32(12),np.int32(15))),
                          (27.,25.))
    assert region is not None
    assert json.loads(json.dumps({'roi':[*region.origin,region.mask.shape[1],region.mask.shape[0]]})) == {
        'roi':[8,11,38,28]}


def test_full_roi_profile_cannot_enable_valves_or_image_recording():
    request={'measurement_profile':ROI_PROFILE,'recipe':'all_pass_through','image_mode':'none'}
    assert enabled(request) is False
    for changes in ({'recipe':'live_cutoff'},{'image_mode':'stereo'},{'image_mode':'raw'}, {'fastcam':{}}, {'cutoff':{}}):
        with pytest.raises(ValueError):enabled(dict(request,**changes))


class ManualWorker:
    def __init__(self):self.work=[]
    def submit(self,fn,arg):
        f=Future();self.work.append((f,fn,arg));return f
    def finish(self):
        f,fn,arg=self.work.pop(0);f.set_result(fn(arg))
    def shutdown(self,**kwargs):pass


def monitor(monkeypatch,capacity=2):
    import beanoflight.machine_jobs.roi_measurements as module
    class Measurer:
        def __init__(self,*a):pass
        def prepare(self,frame,det,index,timestamp):return index,None
        def measure(self,index):
            row={'frame_index':index}
            return (row,object(),object()),None,{'frame_index':index,'started_monotonic_ns':1,'completed_monotonic_ns':2,'stages_ms':{}}
        def close(self):pass
    monkeypatch.setattr(module,'FullROIMeasurer',Measurer)
    component=SimpleNamespace(component_origin_px=(1,1))
    monkeypatch.setattr(module,'stereo_owners',lambda s,f,all_d,needed,screen:({id(d):component for d in needed},Counter({(1,1):1})))
    samples=defaultdict(list);events=[];metrics=Counter()
    def accept(seq,deadline,result,reason,at):
        assert reason is None
        assert result[1:] == (None,None)
        samples[seq].append(result[0])
    m=ROIMonitor(None,None,None,samples,Counter(),metrics,accept,lambda *a:events.append(a),8,capacity=capacity)
    m.worker.shutdown();m.worker=ManualWorker()
    return m,samples,events


def observe(m,index,beans,status='tentative',seq=1):
    detection=object()
    track=SimpleNamespace(bean_ref=SimpleNamespace(sequence=seq),status=SimpleNamespace(value=status),
                          history=[SimpleNamespace(frame_index=index,detection=detection)])
    analysis=SimpleNamespace(tracks=[track],detections=[detection])
    m.observe(SimpleNamespace(index=index),analysis,{},beans,index*10,10,20,30,lambda n:n)


def test_two_distinct_observations_retained_before_confirmation(monkeypatch):
    m,samples,events=monitor(monkeypatch)
    try:
        observe(m,1,{})
        observe(m,1,{})
        assert len(m.pending)==1
        observe(m,2,{})
        assert len(m.pending)==2
        m.worker.finish();m.collect()
        assert not samples[1] and len(m.early[1])==1
        observe(m,3,{1:{}},status='confirmed')
        assert len(samples[1])==1 and len(m.pending)==1
        m.worker.finish();m.collect()
        observe(m,4,{1:{}},status='confirmed')
        assert [r['frame_index'] for r in samples[1]]==[1,2]
        assert not m.pending
    finally:m.close()


def test_queue_capacity_applies_across_tracks(monkeypatch):
    m,samples,events=monitor(monkeypatch,capacity=1)
    try:
        observe(m,1,{},seq=1);observe(m,2,{},seq=2)
        assert len(m.pending)==1 and m.metrics['opportunities_skipped_busy']==1
        m.worker.finish();m.collect()
        assert not samples[1]
        assert any(kind=='unconfirmed_measurement' for kind,_ in events)
    finally:m.close()
