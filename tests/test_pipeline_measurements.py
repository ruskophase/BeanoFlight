from collections import Counter, defaultdict
from pathlib import Path
import struct
import mmap
import pickle
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from beanoflight.live_source import SharedRawRegion, SharedMemoryRawStereoSource, SharedRawSnapshot
from beanoflight.source import RawReplayFrame
from beanoflight.machine_jobs.deadline_workers import DeadlineWorkers, Task
from beanoflight.machine_jobs.shadow import enabled, PIPELINE_PROFILE


def test_deadline_queue_reorders_accepted_work_and_remains_bounded():
    blocked, release, done = threading.Event(), threading.Event(), threading.Event()
    order = []
    def worker(value):
        if value == 0:
            blocked.set()
            assert release.wait(2)
        return value
    def complete(task, result, error, started):
        assert error is None
        order.append(result)
        if len(order) == 3: done.set()
    pool = DeadlineWorkers([lambda:worker], complete, capacity=3)
    try:
        assert pool.submit(Task((0,0),0,0,10))
        assert blocked.wait(2)
        assert pool.submit(Task((1,0),1,1,20))
        assert pool.submit(Task((2,0),2,2,30))
        assert not pool.submit(Task((3,0),3,3,1))
        pool.reprioritize({2:15})
        release.set()
        assert done.wait(2)
        assert order == [0,2,1]
    finally:
        release.set();pool.close()


@pytest.mark.parametrize('immutable', [False, True])
def test_frame_detachment_retains_only_owned_buffers(immutable):
    data = np.arange(80, dtype=np.uint16).reshape(8,10)
    if immutable: data = np.frombuffer(data.tobytes(),np.uint16).reshape(8,10)
    frame = RawReplayFrame(1,Path('mock'),np.ones((4,5),np.uint8),(10,8),None,data,
                           right_frame_index=1,right_timestamp_ns=123,_right_mosaic=data)
    detached = frame.detached()
    assert np.shares_memory(data,detached.mosaic) is immutable
    if not immutable:data[:]=0
    frame.close()
    np.testing.assert_array_equal(detached.mosaic,np.arange(80).reshape(8,10))
    assert not detached.mosaic.flags.writeable
    detached.close()


def test_v2_capture_header_preserves_matching_timing_and_payload(tmp_path):
    path = tmp_path/'frame.shm'
    payload = np.arange(48,dtype='<u2').tobytes()
    base = struct.pack('<8s6I4Q',b'BFCAP01',2,128,8,6,16,len(payload),2,3,500,len(payload))
    path.write_bytes(base+struct.pack('<QQ',600,700)+bytes(48)+payload)
    region = SharedRawRegion(path)
    try:
        result = region.latest_after(None)
        assert (result.sequence,result.timestamp_ns,result.dequeued_monotonic_ns,result.published_monotonic_ns)==(3,500,600,700)
        assert result.payload==payload
        assert result.copy_completed_monotonic_ns>=result.copy_started_monotonic_ns>0
        assert region.latest_after(3) is None
    finally:region.close()


def test_capture_stages_use_refreshed_clock_mapping():
    source = object.__new__(SharedMemoryRawStereoSource)
    left = SharedRawSnapshot(1,100,bytes(),1200,1300,1400,1500)
    right = SharedRawSnapshot(1,101,bytes(),1201,1301,1500,1600)
    source._last_capture_timing = (left,right,1700,1900)
    source.record_capture_timing(lambda timestamp:timestamp+1000)
    report = source.capture_timing_report()
    assert report['CamL_capture_to_dequeue_ms']['mean']==pytest.approx(.0001)
    assert report['CamR_copy_to_pair_ms']['mean']==pytest.approx(.0001)
    assert report['pair_to_green_ready_ms']['mean']==pytest.approx(.0002)


def test_pipeline_options_never_enable_sorting_from_mock_logits():
    request = {'measurement_profile':PIPELINE_PROFILE,'recipe':'all_pass_through','image_mode':'none',
               'mock_inference':True,'measurement_valve_lead_ms':5,'measurement_workers':2}
    for count in (1,2,3):
        assert enabled(dict(request,measurement_workers=count)) is False
    for changes in ({'recipe':'live_cutoff'},{'recipe':'select_all'},{'image_mode':'stereo'},
                    {'measurement_workers':True},{'measurement_workers':4},
                    {'measurement_worker_backend':'unknown'},
                    {'measurement_valve_lead_ms':float('nan')},{'mock_inference':'yes'}):
        with pytest.raises(ValueError):enabled(dict(request,**changes))
    with pytest.raises(ValueError):enabled({'recipe':'all_pass_through','mock_inference':True})


def test_three_workers_consume_bursts_without_exceeding_queue_bound():
    started=[threading.Event() for _ in range(3)]
    release=threading.Event();results=[]
    def factory(index):
        def worker(value):
            started[index].set()
            assert release.wait(2)
            return value
        return worker
    def complete(task,result,error,_started):
        assert error is None
        results.append(result)
    pool=DeadlineWorkers([lambda i=i:factory(i) for i in range(3)],complete,capacity=4)
    try:
        for i in range(3):assert pool.submit(Task((i,0),i,i))
        assert all(event.wait(1) for event in started)
        assert pool.submit(Task((3,0),3,3))
        assert not pool.submit(Task((4,0),4,4))
    finally:release.set();pool.close()
    assert sorted(results)==[0,1,2,3]


def make_monitor(monkeypatch, *, fail=False):
    import beanoflight.machine_jobs.pipeline_measurements as module
    release, entered = threading.Event(), threading.Event()
    class Worker:
        def __init__(self,*a):pass
        def __call__(self,item):
            started = time.monotonic_ns();entered.set()
            assert release.wait(2)
            if fail:raise ValueError('synthetic failure')
            return ({'frame_index':item.frame.index,'measurement_ms':1},None,None),None,{
                'started_monotonic_ns':started,'completed_monotonic_ns':time.monotonic_ns(),
                'stages_ms':{},'frame_index':item.frame.index},None
        def close(self):pass
    monkeypatch.setattr(module,'PairWorker',Worker)
    source = SimpleNamespace(_stereo_pairs={1:object(),2:object(),3:object(),4:object()})
    detector = SimpleNamespace(component_mask_evidence=lambda d:object())
    samples, events, metrics = defaultdict(list),[],Counter()
    def accept(seq,deadline,result,reason,at):
        assert reason is None
        result[0]['completed_monotonic_ns']=at
        samples[seq].append(result[0])
    monitor = module.PipelineMonitor(source,detector,None,samples,Counter(),metrics,accept,
                                    lambda *e:events.append(e),9,workers=2,profile=True,worker_backend='thread')
    return monitor,samples,events,release,entered


def observe(monitor,index,confirmed,*,seq=1,beans=None):
    detection = object()
    track = SimpleNamespace(bean_ref=SimpleNamespace(sequence=seq),
        status=SimpleNamespace(value='confirmed' if confirmed else 'tentative'),
        history=[SimpleNamespace(frame_index=index,detection=detection)])
    frame = SimpleNamespace(index=index)
    frame.detached=lambda:frame
    analysis = SimpleNamespace(tracks=[track],detections=[detection])
    predictions={seq:SimpleNamespace(crossing_timestamp_ns=time.monotonic_ns()+1000000000)} if confirmed else {}
    if beans is None:beans={seq:{}} if confirmed else {}
    monitor.observe(frame,analysis,predictions,beans,index,10,20,time.monotonic_ns(),lambda n:n)


def observe_empty(monitor, beans=None):
    monitor.observe(SimpleNamespace(index=0),SimpleNamespace(tracks=[],detections=[]),{},
                    beans or {},0,10,20,time.monotonic_ns(),lambda n:n)


def assert_retired(monitor, seq):
    for values in (monitor.early,monitor.frames,monitor.deadlines,monitor.observed,
                   monitor.third_ready,monitor.samples,monitor.attempts,monitor.confirmed,
                   monitor.active,monitor.ready_reported):
        assert seq not in values


def test_retirement_waits_for_late_confirmed_results_and_never_revives_history(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    beans={1:{}}
    try:
        observe(monitor,1,False)
        assert entered.wait(2)
        observe(monitor,2,True)
        observe(monitor,3,True)
        with pytest.raises(RuntimeError,match='pending measurements'):
            monitor.retire(1)
        assert monitor.attempts[1]==2 and 1 in monitor.confirmed
        observe_empty(monitor,beans)
        release.set();monitor.collect(True)
        assert sorted(row['frame_index'] for row in samples[1])==[1,2]
        assert len([e for e in events if e[0]=='pipeline_ready'])==1
        assert monitor.attempts[1]==2
        # The runner journals these rows before retiring their working state.
        journalled=list(samples[1]);beans[1]['finalized']=True
        monitor.retire(1)
        assert_retired(monitor,1)
        observe_empty(monitor,beans)
        observe(monitor,4,True,beans=beans)
        assert_retired(monitor,1)
        assert len(journalled)==2 and monitor.metrics['measurement_attempts']==2
        assert monitor.metrics['pipeline_retired_tracks']==1
        assert monitor.metrics['pipeline_retained_tracks']==0
    finally:release.set();monitor.close()


def test_cancelled_tentative_track_keeps_early_and_late_evidence_once(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    try:
        observe(monitor,1,False);release.set();monitor.collect(True)
        assert len(monitor.early[1])==1
        release.clear();entered.clear()
        observe(monitor,2,False)
        assert entered.wait(2)
        observe_empty(monitor)
        assert monitor.has_pending(1)
        release.set();monitor.collect(True)
        assert_retired(monitor,1)
        monitor.finish();observe_empty(monitor)
        rows=[row for kind,row in events if kind=='unconfirmed_measurement']
        assert sorted(row['frame_index'] for row in rows)==[1,2]
        assert not any(kind=='pipeline_ready' for kind,_ in events)
        assert monitor.metrics['pipeline_retired_tracks']==1
    finally:release.set();monitor.close()


def test_failed_cancelled_track_retires_without_another_frame(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch,fail=True)
    try:
        observe(monitor,1,False)
        assert entered.wait(2)
        observe_empty(monitor)
        release.set()
        with pytest.raises(RuntimeError,match='synthetic failure'):monitor.collect(True)
    finally:release.set();monitor.close()
    assert_retired(monitor,1)
    assert monitor.metrics['pending_measurements']==0


def test_retention_stays_bounded_while_historical_bean_rows_grow(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    beans={}
    release.set()
    try:
        for seq in range(1,501):
            observe(monitor,3*seq,False,seq=seq,beans=beans)
            monitor.collect(True)
            beans[seq]={}
            observe(monitor,3*seq+1,True,seq=seq,beans=beans)
            monitor.collect(True)
            observe(monitor,3*seq+2,True,seq=seq,beans=beans)
            assert len(samples[seq])==2 and monitor.attempts[seq]==2
            beans[seq]['finalized']=True
            monitor.retire(seq)
            assert_retired(monitor,seq)
        observe_empty(monitor,beans)
        monitor.finish()
        assert monitor.metrics['pipeline_retained_tracks_peak']==1
        assert monitor.metrics['pipeline_retained_tracks']==0
        assert monitor.metrics['pipeline_retired_tracks']==500
        assert monitor.metrics['measurement_attempts']==1000
        assert len([e for e in events if e[0]=='pipeline_ready'])==500
        assert not monitor.confirmed and not monitor.attempts and not monitor.samples
    finally:release.set();monitor.close()


def test_close_preserves_runner_results_until_their_final_record(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    observe(monitor,1,True);release.set();monitor.collect(True)
    monitor.close()
    assert len(samples[1])==1 and monitor.attempts[1]==1
    assert not monitor.observed and not monitor.confirmed
    assert monitor.metrics['pipeline_retained_tracks']==0


def test_completion_arrives_without_another_camera_frame_and_requires_third_observation(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    try:
        observe(monitor,1,False)
        assert entered.wait(2)
        observe(monitor,2,True)
        release.set()
        monitor.collect(True)
        assert sorted(row['frame_index'] for row in samples[1])==[1,2]
        assert not monitor.has_pending(1)
        assert not any(kind=='pipeline_ready' for kind,_ in events)
        observe(monitor,3,True)
        observe(monitor,4,True)
        ready=[row for kind,row in events if kind=='pipeline_ready']
        assert len(ready)==1 and ready[0]['available_before_deadline']
        assert len(samples[1])==2 and not monitor.pending
    finally:release.set();monitor.close()


def test_worker_failure_unblocks_drain(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch,fail=True)
    try:
        observe(monitor,1,False)
        release.set()
        with pytest.raises(RuntimeError,match='worker failed'):monitor.collect(True)
        assert not samples[1]
    finally:release.set();monitor.close()


def test_early_results_require_confirmation(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    try:
        observe(monitor,1,False);release.set();monitor.collect(True)
        assert not samples[1]
        monitor.finish()
        assert len([e for e in events if e[0]=='unconfirmed_measurement'])==1
        assert not samples[1]
    finally:release.set();monitor.close()


def test_failed_snapshot_does_not_leave_a_drain_waiting_forever(monkeypatch):
    monitor,samples,events,release,entered = make_monitor(monkeypatch)
    def failed(_detection):raise ValueError('snapshot unavailable')
    monitor.detector.component_mask_evidence=failed
    try:
        with pytest.raises(ValueError,match='snapshot unavailable'):observe(monitor,1,False)
        with pytest.raises(RuntimeError,match='snapshot unavailable'):monitor.collect(True)
    finally:release.set();monitor.close()
    assert not monitor.pending


def test_shared_slot_transfers_raw_without_serializing_frame_arrays():
    from beanoflight.machine_jobs.feature_process import pack_frame,unpack_frame
    from beanoflight.machine_jobs.pipeline_measurements import FrameInput
    left=np.arange(80*100,dtype=np.uint16).reshape(80,100)
    frame=RawReplayFrame(12,Path('mock'),np.full((40,50),7,np.uint8),(100,80),None,left,
                         right_frame_index=13,right_timestamp_ns=123,_right_mosaic=left+1)
    item=FrameInput(frame,None,(),None,None,123,{})
    with mmap.mmap(-1,40000) as buffer:
        message=pack_frame(item,buffer)
        encoded=pickle.dumps(message)
        assert len(encoded)<2000
        received=unpack_frame(pickle.loads(encoded),buffer)
        left[:]=0
        np.testing.assert_array_equal(received.frame.mosaic,np.arange(8000).reshape(80,100))
        np.testing.assert_array_equal(received.frame.right_mosaic,np.arange(8000).reshape(80,100)+1)
        assert received.frame.right_frame_index==13
        assert not received.frame.mosaic.flags.writeable
        received.frame.close()
    with mmap.mmap(-1,8) as buffer:
        with pytest.raises(ValueError,match='exceeds'):pack_frame(item,buffer)


def test_numerical_source_state_excludes_device_and_runtime_handles():
    from beanoflight.machine_jobs.feature_process import source_state
    source=SimpleNamespace(configure_statistics_processing=lambda:None,_width=10,
                           _right_width=10,_right_rows=object(),_right_device=object(),
                           _regions=object(),controller=object(),_active=object())
    assert source_state(source)=={'_width':10,'_right_width':10}


def test_process_startup_failure_closes_child_and_shared_slot(monkeypatch):
    import beanoflight.machine_jobs.feature_process as module
    spawned=[]
    actual_popen=subprocess.Popen
    def exits(*args,**kwargs):
        child=actual_popen([sys.executable,'-c','pass'],**kwargs)
        spawned.append(child)
        return child
    monkeypatch.setattr(module.subprocess,'Popen',exits)
    source=SimpleNamespace(configure_statistics_processing=lambda:None,_width=10,_height=10,
                           _expected_bytes=200,_right_expected_bytes=200)
    with pytest.raises((RuntimeError,OSError)):
        module.ProcessPairWorker(source,None)
    assert len(spawned)==1 and spawned[0].poll() is not None


def test_inference_child_returns_timings_and_discards_categories(monkeypatch):
    import socket
    from multiprocessing.connection import Connection
    from beanoflight.machine_jobs.inference_process import run_child
    import beanoflight.tensorrt_inference as inference
    warmed,closed=threading.Event(),threading.Event()
    class Model:
        def __init__(self,path):assert path=='mock.engine'
        def warm_up(self):warmed.set()
        def infer(self,*images):
            assert warmed.is_set()
            return SimpleNamespace(logits=((999,0),),preprocessing_ms=1,execution_ms=2,total_ms=3)
        def close(self):closed.set()
    monkeypatch.setattr(inference,'TensorRTStereoResNet18',Model)
    parent,child=socket.socketpair()
    channel=Connection(parent.detach())
    worker=threading.Thread(target=run_child,args=(child.detach(),'mock.engine'))
    worker.start()
    try:
        assert channel.poll(2) and channel.recv()==('ready',None)
        channel.send(((),()))
        assert channel.poll(2)
        kind, result=channel.recv()
        assert kind=='result' and result=={'preprocessing_ms':1,'execution_ms':2,'total_ms':3}
        channel.send(None)
        worker.join(2)
        assert not worker.is_alive() and closed.is_set()
    finally:
        channel.close();worker.join(2)
