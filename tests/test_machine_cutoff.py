"""Only synthetic predictions, isolated IPC addresses and a fake valve publisher."""
from dataclasses import replace
from types import SimpleNamespace
import json
import threading
import time
from uuid import uuid4

import pytest

from beanoflight.live_clock import ClockSnapshot
from beanoflight.machine_jobs.selection import decision_value, plan_for, validate, ValveDispatch
from beanoflight.machine_jobs.server import Manager
from beanoflight.machine_jobs.store import Store
from beanoflight.models import BeanRef, Gate, GateProbability, CrossingPrediction, TrackStatus
from beanoflight.registry_models import ActuationResult
from test_registry import track
from test_machine_jobs import config
from beanoflight.valve_channels import validate_wired_layout

VALVES={'lead_ms':4,'lag_ms':0,'nozzle_map_sha256':'a'*64}


def test_only_seven_nozzles_in_confirmed_left_to_right_order_are_accepted():
    def layout(channels):
        return SimpleNamespace(gates=[SimpleNamespace(valve_channel=c) for c in channels])
    validate_wired_layout(layout(range(7, 14)))
    for channels in ((9, 10, 11), tuple(range(13, 6, -1)), (7, 8, 9, 10, 11, 12, None)):
        with pytest.raises(ValueError, match='seven-nozzle map'):
            validate_wired_layout(layout(channels))


def test_commissioning_bridge_is_not_ready_for_a_sorting_job():
    from beanoflight.machine_jobs.controller import valve_status
    controller = SimpleNamespace(state=lambda: {'valves': {
        'connected': True, 'synchronized': True, 'sorting_enabled': False}})
    assert not valve_status(controller)['ready']


@pytest.mark.parametrize(('rule','feature','relation','unit','expect'),[
    ('light','lab_l','above','L*','pass'), ('dark','lab_l','below','L*','selected'),('small','area_mm2','below','mm²','selected'),
    ('large','area_mm2','above','mm²','pass')])
def test_absolute_rule_and_manifest(tmp_path,monkeypatch,rule,feature,relation,unit,expect):
    cfg=config(tmp_path)
    manager=Manager(cfg)
    cutoff=dict(rule=rule,feature=feature,relation=relation,unit=unit,value='31')
    measurement=dict(caml_lab_l_mean=20,camr_lab_l_mean=40,projected_area_geomean_mm2=30)
    assert decision_value(cutoff,measurement)==(30,expect)
    assert decision_value(dict(cutoff,value='30'),measurement)==(30,'pass')
    assert decision_value(cutoff,{'camr_lab_l_mean':20}) is None
    b=json.loads(open(cfg['settings_file']).read())
    b['valves']={**VALVES,'nozzle_map_sha256':manager.catalog()['configuration']['nozzle_map_sha256']}
    with open(cfg['settings_file'],'w') as f:json.dump(b,f)
    catalog=manager.catalog()
    assert 'live_cutoff_v1' in catalog['recipes']
    request=dict(recipe='live_cutoff_v1',cutoff=cutoff,source='live',machine_id=cfg['machine_id'],
                 configuration=catalog['configuration'],settings=b,settings_sha256=catalog['settings'][0]['id'],
                 image_mode='none',duration_seconds=1)
    starts=[]
    monkeypatch.setattr('beanoflight.machine_jobs.server.Runner',lambda *a:SimpleNamespace(thread=SimpleNamespace(start=lambda:starts.append(1))))
    for altered in ({'source':'replay'},{'cutoff':dict(cutoff,relation='equal')},{'cutoff':dict(cutoff,value='nan')}):
        with pytest.raises(ValueError):manager.start(str(uuid4()),dict(request,**altered))
    if rule == 'dark':
        all_request=dict(request,recipe='select_all_v1')
        with pytest.raises(ValueError,match='no measurement cutoff'):
            manager.start(str(uuid4()),all_request)
        del all_request['cutoff']
        with pytest.raises(ValueError):
            manager.start(str(uuid4()),dict(all_request,source='replay'))
        with pytest.raises(ValueError,match='pinned wired nozzle map'):
            validate(dict(all_request,settings={'valves':dict(VALVES,nozzle_map_sha256='changed')}))
        assert 'select_all_v1' in catalog['recipes']
        validate(all_request)
    if rule == 'light':
        for boundary in ('-0.1','100.01'):
            with pytest.raises(ValueError):
                manager.start(str(uuid4()),dict(request,cutoff=dict(cutoff,value=boundary)))
        for boundary,expected in [('0','selected'),('29.99','selected'),('100','pass')]:
            assert decision_value(dict(cutoff,value=boundary),measurement) == (30,expected)
        for invalid in [None, float('nan'), 100.5]:
            assert decision_value(cutoff,dict(measurement,caml_lab_l_mean=invalid)) is None
    key=str(uuid4());manager.start(key,request);manager.start(key,request)
    assert starts==[1]
    manager.lockfile.close()


def prediction_at(now,ref):
    gates=tuple(GateProbability(Gate(i,-2+i,2+i,line_y_mm=2,nozzle_id=i,valve_channel=channel),probability,now+100_000_000)
                for i,channel,probability in ((11,9,.55),(12,10,.4),(13,11,.05)))
    return CrossingPrediction(ref,2,now+100_000_000,.1,0,.1,.1,gates,(),VALVES['nozzle_map_sha256'])


def test_calibrated_plan_dedicated_worker_and_report(tmp_path):
    ref=BeanRef('fixture-job',1);captured=[];published=[]
    class Publisher:
        def __init__(self,endpoint):pass
        def submit(self,plan):
            from beanoflight.actuation_transport import ActuationPlanReceipt
            published.append(plan)
            return ActuationPlanReceipt(True,'fake board admission',time.monotonic_ns())
        def close(self):pass
    dispatch=ValveDispatch(tmp_path,lambda:True,lambda k,v:captured.append((k,v)),commands='ipc://'+str(tmp_path/'c'),
                           events='ipc://'+str(tmp_path/'e'),publisher_factory=Publisher,endpoint='inproc://fake')
    try:
        now=time.monotonic_ns();pred=prediction_at(now,ref)
        clock=ClockSnapshot(now,now,1_000_000_000,1,0,0)
        def plans(pred,neighbours=(),current=now):
            return plan_for(pred,neighbours,now,clock,VALVES,current,now+1_000_000_000)
        assert plans(pred,[replace(pred,bean_ref=BeanRef('fixture-job',2))])[1]=='neighbour_in_jet_window'
        assert plans(pred,current=now+94_000_000)[1]=='late'
        with pytest.raises(RuntimeError):plans(replace(pred,nozzle_map_sha256='other'))
        decision,plan=plans(pred)[0]
        assert plan.gate_indices==(-1,0) and len(plan.pulses)==2
        assert dispatch.submit(track(ref,1,now,2),pred,decision,plan)
        dispatch.future.result(2)
        assert len(published)==1 and any(k=='valve_receipt' and row['status']=='admitted' for k,row in captured)
        assert not any(k=='gate_cycle' for k,_ in captured)
        dispatch.registry.record_actuation(ref,ActuationResult(decision.decision_id,'synthetic board',
            plan.open_source_ns,plan.close_source_ns,True,'fixture'))
        limit=time.monotonic()+1
        while not any(k=='gate_cycle' for k,_ in captured) and time.monotonic()<limit:time.sleep(.005)
        assert captured[-1][0]=='gate_cycle' and captured[-1][1]['success']
    finally:dispatch.close()


@pytest.mark.parametrize('recipe', ['live_cutoff_v1', 'select_all_v1'])
def test_interruption_never_implies_an_unfired_valve_or_a_capture(tmp_path, recipe):
    store=Store(tmp_path/'journal.db');key=str(uuid4())
    store.create(key,{'recipe':recipe})
    for seq in (1,2,3):
        store.append(key,'tracked',{'bean_sequence':seq,'ordinal':seq})
    store.append(key,'selection_decision',{'bean_sequence':1,'decision':'selected'})
    store.append(key,'valve_receipt',{'bean_sequence':1,'status':'admitted'})
    store.append(key,'selection_decision',{'bean_sequence':2,'decision':'selected'})
    store.append(key,'gate_cycle',{'bean_sequence':2,'success':True})
    store.recover();store.recover()
    rows=[e['data'] for e in store.events(key,0) if e['kind']=='bean']
    assert [(r['decision'],r['action']) for r in rows]==[('selected','unknown'),('selected','attempted'),('unknown','unknown')]


@pytest.mark.parametrize('rule,feature,relation,unit,cut',[
    ('light','lab_l','above','L*','29.9'), ('dark','lab_l','below','L*','35'),('small','area_mm2','below','mm²','35'),('large','area_mm2','above','mm²','25'),
    ('all',None,None,None,None), ('all-outside',None,None,None,None)])
def test_runner_issues_once_for_one_tracked_passage(tmp_path,monkeypatch,rule,feature,relation,unit,cut):
    import queue
    from pathlib import Path
    from beanoflight.machine_jobs import runner,selection
    from beanoflight.machine_jobs.provenance import configuration
    from beanoflight.machine_jobs.store import fingerprint
    import beanoflight.live_source as live
    import beanoflight.analysis as analysis
    import beanoflight.machine_jobs.measurements as measurement
    import beanoflight.calibration as calibration
    import beanoflight.nozzle_map as nozzle
    cfg=config(tmp_path);cfg['controller_url']='fake';key=str(uuid4())
    pack=Path(cfg['calibration_pack']);(pack/'geometry').mkdir();(pack/'geometry/homography.json').write_text('{}')
    config_id=configuration(cfg)
    valves=dict(VALVES,nozzle_map_sha256=config_id['nozzle_map_sha256'])
    class Controller(runner.Controller):
        def __init__(self,*args):super().__init__(*args);self.client_id='test'
        def acquire(self):self.owned=True
        def state(self):return {'valves':{'connected':True,'synchronized':True}}
        def configure(self,bundle,external_trigger=None):pass
        def verify_configuration(self,bundle):pass
        feed=runner.Controller.feed
        def close(self):self.owned=False
        def api(self,*args,**kwargs):pass
    class Producer:
        clock_source_timestamp_ns=clock_monotonic_ns=1
        def __init__(self,*a,**kw):pass
        def clock_snapshot(self):
            now=time.monotonic_ns();return ClockSnapshot(now,now,10**9,1,0,0)
        def start(self):pass
        def check_running(self):pass
        def drain_events(self):pass
        def close(self):pass
    class Source:
        metadata=SimpleNamespace(width=1456,height=1088,frame_count=20)
        pipeline_metadata={}
        def __init__(self,*a,**kw):pass
        def prime(self):pass
        def acquire_background(self,n):pass
        def frame(self,index):time.sleep(.005);return index
        def timestamp_ns(self,index):return time.monotonic_ns()
        def release_frame(self,frame):pass
        def stereo_statistics(self):return {}
        def close(self):pass
    class Engine:
        def __init__(self,*a,**kw):self.tracker=SimpleNamespace(run_id=key);self.tracker_settings=SimpleNamespace(confirmation_hits=2)
        def process(self,frame,index,stamp):
            ref=BeanRef(key,1)
            observed=track(ref,index,stamp,2,status=TrackStatus.TENTATIVE if index<2 else TrackStatus.CONFIRMED)
            pred=replace(prediction_at(stamp,ref),nozzle_map_sha256=valves['nozzle_map_sha256'])
            if rule == 'all-outside':
                pred=replace(pred,gates=tuple(replace(g,probability=.01) for g in pred.gates))
            return SimpleNamespace(tracks=[observed],predictions=[] if index<2 else [pred])
    class Measurer:
        def __init__(self,*a):pass
        def measure(self,f,centroid,index,stamp):
            if rule.startswith('all'):
                return None, 'stereo unavailable'
            return (dict(frame_index=index,timestamp_ns=stamp,caml_lab_l_mean=28,camr_lab_l_mean=32,
                         projected_area_geomean_mm2=30,measurement_ms=.1),None,None),None
        def close(self):pass
    submitted=[]
    class Dispatch:
        def __init__(self,root,allowed,emit,**kw):self.results=queue.SimpleQueue();self.allowed=allowed;self.emit=emit
        def busy(self):return False
        def submit(self,t,pred,decision,plan):
            assert self.allowed()
            submitted.append(plan)
            for kind,data in [('valve_receipt',{'status':'admitted'}),('gate_cycle',{'success':True})]:
                data.update(bean_sequence=t.bean_ref.sequence)
                self.results.put((kind,data));self.emit(kind,data)
            return True
        def close(self):pass
    monkeypatch.setattr(runner,'Controller',Controller);monkeypatch.setattr(selection,'ValveDispatch',Dispatch)
    monkeypatch.setattr(live,'FastCapLiveProducer',Producer);monkeypatch.setattr(live,'SharedMemoryRawStereoSource',Source)
    monkeypatch.setattr(analysis,'AnalysisEngine',Engine);monkeypatch.setattr(measurement,'Measurements',Measurer)
    monkeypatch.setattr(calibration.MetricPlaneCalibration,'from_pinkplane',lambda *a,**kw:object())
    monkeypatch.setattr(nozzle,'resolve_gate_layout',lambda *a:SimpleNamespace(to_dict=lambda:{},
                        gates=[SimpleNamespace(valve_channel=i) for i in range(7,14)]))
    bundle={'cameras':{'frame_rate_hz':60},'valves':valves,'conveyor':{'speed_steps_per_second':90},'vibration_motor':{'duty_percent':28}}
    request=dict(source='live',recipe='live_cutoff_v1',cutoff=dict(rule=rule,feature=feature,relation=relation,unit=unit,value=cut),
                 settings=bundle,settings_sha256=fingerprint(bundle),configuration=config_id,duration_seconds=10,image_mode='none')
    if rule.startswith('all'):
        request['recipe']='select_all_v1'
        del request['cutoff']
    store=Store(tmp_path/'run.db');store.create(key,request)
    job=runner.Runner(store,key,request,cfg);job.run()
    assert job.state=='completed',job.error
    if rule == 'all-outside':
        assert not submitted
        assert job.status()['withheld_reasons'] == {'outside_or_uncertain': 1}
    else:
        assert len(submitted)==1 and len(submitted[0].pulses)==2
    rows=[e['data'] for e in store.events(key,0,100) if e['kind']=='bean']
    assert len(rows)==1 and rows[0]['decision']=='selected' and rows[0]['action']==('not_issued' if rule=='all-outside' else 'attempted')
    assert job.metrics['successful_gate_cycles']==int(rule != 'all-outside')
    decisions=[e['data'] for e in store.events(key,0,100) if e['kind']=='selection_decision']
    assert len(decisions)==1
    if rule.startswith('all'):
        assert decisions[0]['frame_index']==2 and decisions[0]['basis']=='confirmed_track'
        assert rows[0]['decision_measurements_used']==0 and rows[0]['measurement_status']=='missing'
        if submitted:assert submitted[0].decision_id == f'select-all:{key}:1'
    else:assert decisions[0]['frame_index']<2
