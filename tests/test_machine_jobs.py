"""Machine journal and control boundary tests; never access physical devices."""
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import time
from uuid import uuid4
import pytest
from beanoflight.machine_jobs.store import Store,fingerprint
from beanoflight.machine_jobs.server import Manager,make_handler
from beanoflight.machine_jobs.runner import Journal,Runner


def test_store_start_identity_command_deduplication_and_restart(tmp_path):
    s=Store(tmp_path/'j.db');key=str(uuid4());request={'a':1}
    assert s.create(key,request);assert not s.create(key,request)
    with pytest.raises(ValueError):s.create(key,{'a':2})
    with pytest.raises(ValueError):s.create(str(uuid4()),request)
    calls=[]
    for _ in range(2):s.command(key,'pause-1','pause',lambda:calls.append('pause'))
    assert calls==['pause']
    with pytest.raises(ValueError):s.command(key,'pause-1','resume',lambda:None)
    j=Journal(s,key)
    for n in range(150):j.put('measurement',{'n':n})
    j.flush();j.close();assert len(s.events(key,0,100))==100
    assert s.events(key,100,100)[0]['data']['n']==100
    s.recover();job=s.job(key)
    assert job['state']=='failed' and job['final_sequence']==151
    assert s.events(key,150)[0]['kind']=='failed'


def config(tmp_path):
    pack=tmp_path/'pack';pack.mkdir();(pack/'calibration.json').write_text('{}')
    nozzle=tmp_path/'map.json';nozzle.write_text('{}')
    settings=tmp_path/'settings.json';settings.write_text(json.dumps({'name':'Test','cameras':{'frame_rate_hz':59.5}}))
    return {'data_root':str(tmp_path/'jobs'),'machine_id':'machine-1','settings_file':str(settings),
            'calibration_pack':str(pack),'nozzle_map':str(nozzle),'recordings':{}}


def test_api_auth_and_manifest_pin_never_start_unvalidated_hardware(tmp_path,monkeypatch):
    from http.server import ThreadingHTTPServer
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    m=Manager(config(tmp_path));catalog=m.catalog();calls=[]
    class FakeRunner:
        def __init__(self,*args):self.thread=SimpleNamespace(start=lambda:calls.append(args))
    monkeypatch.setattr('beanoflight.machine_jobs.server.Runner',FakeRunner)
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(m,'secret'*10));thread=threading.Thread(target=server.serve_forever);thread.start()
    url='http://127.0.0.1:'+str(server.server_port)
    try:
        with pytest.raises(HTTPError) as error:urlopen(url+'/v1/catalog')
        assert error.value.code==401
        def call(path,data=None):
            with urlopen(Request(url+path,None if data is None else json.dumps(data).encode(),{'Authorization':'Bearer '+'secret'*10}),timeout=2) as r:return json.load(r)
        assert call('/v1/catalog')['images_over_network'] is True
        body={'machine_id':'machine-1','recipe':'all_pass_through','image_mode':'none','source':'live',
            'duration_seconds':1,'settings':catalog['settings'][0]['values'],'settings_sha256':catalog['settings'][0]['id'],
            'configuration':catalog['configuration']}
        key=str(uuid4());call('/v1/jobs/'+key,body);call('/v1/jobs/'+key,body)
        assert len(calls)==1
        body['recipe']='white-beans'
        with pytest.raises(HTTPError):call('/v1/jobs/'+str(uuid4()),body)
        with pytest.raises(HTTPError):call('/images/photo.png')
    finally:server.shutdown();thread.join();server.server_close();m.lockfile.close()


def test_controller_pause_only_changes_feed_and_does_not_repeat_configuration(monkeypatch):
    from beanoflight.machine_jobs.controller import Controller
    c=Controller('http://unused','job');calls=[];monkeypatch.setattr(c,'api',lambda p,**d:calls.append((p,d)))
    b={'conveyor':{'speed_steps_per_second':20,'direction':'reverse','acceleration_steps_per_second_squared':10},
       'vibration_motor':{'frequency_hz':4000,'duty_percent':38,'direction':'clockwise'},
       'cameras':{'frame_rate_hz':59.5,'trigger_low_us':50,'strobe_lead_us':250,'strobe_lag_us':10}}
    c.configure(b);before=len(calls);c.feed(True);c.feed(False);c.feed(True)
    assert [p for p,_ in calls[before:]]==['conveyor/enabled','vibration/enabled']*3
    assert all('valve' not in p for p,_ in calls)


@pytest.mark.parametrize('lamp', [{}, {'strobe_lead_us':250,'strobe_lag_us':10}])
def test_fastcam_bundle_pins_camera_timing_and_preserves_source_settings(tmp_path,monkeypatch,lamp):
    from beanoflight.machine_jobs.fastcam import PRESET_180
    from beanoflight.machine_jobs.controller import Controller
    cfg=config(tmp_path)
    path=Path(cfg['settings_file'])
    base=json.loads(path.read_text())
    base['cameras'].update(lamp)
    base.update(controller_board='esp32-s3-rev-b',
                conveyor={'speed_steps_per_second':20,'direction':'forward','acceleration_steps_per_second_squared':10},
                vibration_motor={'duty_percent':38,'frequency_hz':4000,'direction':'clockwise'},
                valves={'lead_ms':4})
    path.write_text(json.dumps(base))
    manager=Manager(cfg)
    try:
        original,variant=manager.catalog()['settings']
        assert original['values']==base and original['id']==fingerprint(base)
        assert original['fastcam_180_settings_id']==variant['fastcam_180_settings_id']==variant['id']
        selected=variant['values']
        assert variant['id']==fingerprint(selected) and selected['derived_from_settings_sha256']==original['id']
        expected={'frame_rate_hz':60,'trigger_low_us':50,'strobe_lead_us':200,'strobe_lag_us':1,**lamp}
        assert selected['cameras']==expected and all(selected[k]==base[k] for k in ('conveyor','vibration_motor','valves'))
        controller=Controller('unused','test');calls=[]
        monkeypatch.setattr(controller,'api',lambda path,**body:calls.append((path,body)))
        controller.configure(selected,PRESET_180['trigger'])
        assert [p for p,_ in calls][-5:]==['triggers/config','strobe/config','high-speed/config','strobe/enabled','triggers/enabled']
        assert calls[-5][1]['frequency_hz']==60 and calls[-3][1]['alternate_offset_us']==0
        assert calls[-4][1]=={'lead_us':expected['strobe_lead_us'],'lag_us':expected['strobe_lag_us']}
    finally:manager.lockfile.close()


def test_journal_failure_is_explicit_and_not_silently_dropped(tmp_path,monkeypatch):
    s=Store(tmp_path/'j.db');key=str(uuid4());s.create(key,{})
    def fail(*a):raise OSError('disk full')
    monkeypatch.setattr(s,'append',fail);j=Journal(s,key);j.put('measurement',{'x':1})
    with pytest.raises(RuntimeError,match='journal failed'):j.flush()
    with pytest.raises(RuntimeError,match='journal failed'):j.put('measurement',{'x':2})
    j.close()


def test_status_commit_does_not_block_reader_and_preserves_snapshot_order():
    entered=threading.Event();release=threading.Event();written=[]
    class SlowStore:
        def append(self,job,kind,data):written.append((kind,data))
        def status(self,job,data):
            entered.set()
            assert release.wait(2)
            written.append(('status',data))
    journal=Journal(SlowStore(),'job')
    snapshot={'state':'running','metrics':{'measurements':1}}
    try:
        journal.put('measurement',{'ordinal':1})
        journal.status(snapshot)
        assert entered.wait(1)
        # Returning here while the database is blocked is the reader guarantee.
        snapshot['metrics']['measurements']=99
        journal.put('measurement',{'ordinal':2})
        journal.status({'state':'draining'})
        release.set();journal.flush()
        assert written==[
            ('measurement',{'ordinal':1}),
            ('status',{'state':'running','metrics':{'measurements':1}}),
            ('measurement',{'ordinal':2}),('status',{'state':'draining'})]
    finally:
        release.set();journal.close()


def test_queued_status_cannot_overwrite_final_job_state(tmp_path):
    store=Store(tmp_path/'journal.db');store.create('job',{})
    journal=Journal(store,'job')
    journal.status({'state':'running'});journal.status({'state':'draining'})
    journal.flush();journal.close()
    store.status('job',{'state':'completed','final_sequence':1})
    assert store.job('job')['state']=='completed'


def test_status_write_failure_reaches_reader_and_flush():
    class BrokenStore:
        def status(self,*args):raise OSError('status disk failure')
    journal=Journal(BrokenStore(),'job')
    try:
        journal.status({'state':'running'})
        with pytest.raises(RuntimeError,match='journal failed'):journal.flush()
        with pytest.raises(RuntimeError,match='journal failed'):journal.put('measurement',{})
    finally:journal.close()


def test_restart_recovers_measured_active_beans(tmp_path):
    s=Store(tmp_path/'j.db');s.create('job',{})
    s.append('job','tracked',{'bean_sequence':42,'ordinal':0})
    for value in [10.,12.]:s.append('job','measurement',{'bean_sequence':42,'caml_lab_l_mean':value})
    s.recover();rows=s.events('job');bean=next(r['data'] for r in rows if r['kind']=='bean')
    assert bean['features']['caml_lab_l_mean']==11.
    assert bean['sample_count']==2 and bean['terminal_status']=='service_interrupted'
    assert s.job('job')['state']=='failed'


def fake_live_job(tmp_path, monkeypatch, start_paused=False, prime_failure=False, with_fastcam=False,
                  drain_reply='immediate', on_rpc=None):
    from beanoflight.machine_jobs.controller import Controller
    from beanoflight.machine_jobs.provenance import configuration
    import beanoflight.live_source as live
    import beanoflight.analysis as analysis
    import beanoflight.calibration as calibration
    import beanoflight.nozzle_map as nozzle
    import beanoflight.machine_jobs.measurements as measurement
    import beanoflight.machine_jobs.runner as module
    c=config(tmp_path);c['controller_url']='http://fake'
    c['maximum_pause_seconds']=10
    profiling=not with_fastcam and not prime_failure and drain_reply=='immediate'
    stop_pending,allow_reply=threading.Event(),threading.Event()
    warmed=[]
    import beanoflight.statistics_features as features
    warm=features.warm_up_lab_conversion
    def warmup():
        warm()
        warmed.append(True)
    monkeypatch.setattr(features,'warm_up_lab_conversion',warmup)
    class Device:
        feed_settings=Controller.feed_settings
        set_conveyor=Controller.set_conveyor
        set_vibration=Controller.set_vibration
        speaker_fault=None
        stopped_control_fault=Controller.stopped_control_fault
        tray_feedback=None
        lidar_feedback=None
        def state(self):return {}
        instance=None
        def __init__(self,*a):Device.instance=self;self.owned=False;self.error=None;self.calls=[];self.client_id='fake-job'
        def acquire(self):
            assert warmed==[True]
            self.owned=True;self.calls.append('acquire')
        def configure(self,b,external_trigger=None):
            self.calls.append('configure')
            if external_trigger is not None:self.api('high-speed/config',**external_trigger)
        def verify_configuration(self,b):self.calls.append('verified')
        def feed(self,on,**options):
            if on:assert Source.instance.primed,'Live source must be primed before feeding starts'
            self.calls.append(('feed',on))
            if not on and r.state=='draining' and drain_reply!='immediate':
                stop_pending.set()
                assert allow_reply.wait(3)
                if drain_reply=='failure':raise RuntimeError('fake controller refused feed stop')
            return Controller.feed(self,on,**options)
        def api(self,path,**data):
            if on_rpc:on_rpc(path,data)
            if not path.endswith('/enabled'):self.calls.append(path)
        def close(self):self.owned=False;self.calls.append('release')
    class Producer:
        instance=None
        def __init__(self,*a,**k):Producer.instance=self;self.closed=False;self.clock_source_timestamp_ns=1;self.clock_monotonic_ns=1
        def start(self):pass
        def check_running(self):pass
        def clock_snapshot(self):return SimpleNamespace(source_to_monotonic_ns=lambda n:time.monotonic_ns())
        def drain_events(self):pass
        def close(self):self.closed=True
    class Source:
        instance=None
        def __init__(self,*a,**k):
            self.metadata=SimpleNamespace(width=1456,height=1088,frame_count=10000);self.pipeline_metadata={}
            Source.instance=self;self.background_ready=False;self.primed=False;self.prime_calls=0;self.indices=[];self.closed=False
        def acquire_background(self,*a):self.background_ready=True;return None
        def prime(self):
            assert self.background_ready,'Empty background must be acquired before priming'
            self.prime_calls+=1
            if prime_failure:raise live.SourceError('Synthetic first stereo pair unavailable')
            self.primed=True
        def frame(self,i):
            if i==0 and not self.primed:raise live.SourceError('live source must be primed before frame zero')
            assert i==len(self.indices)
            self.indices.append(i);time.sleep(.01)
            return SimpleNamespace(right_frame_index=i if i<2 else i+3)
        def timestamp_ns(self,i):return 1000000000+i*16666667
        def release_frame(self,f):pass
        def stereo_statistics(self):return {}
        def close(self):self.closed=True
    class Engine:
        def __init__(self,*a,**k):self.tracker=SimpleNamespace(run_id='test');self.detector=a[1]
        def process(self,*a):return SimpleNamespace(tracks=[],predictions=[])
    monkeypatch.setattr(module,'Controller',Device);monkeypatch.setattr(live,'FastCapLiveProducer',Producer)
    monkeypatch.setattr(live,'SharedMemoryRawStereoSource',Source);monkeypatch.setattr(analysis,'AnalysisEngine',Engine)
    monkeypatch.setattr(calibration.MetricPlaneCalibration,'from_pinkplane',lambda *a,**k:object())
    monkeypatch.setattr(nozzle,'resolve_gate_layout',lambda *a:SimpleNamespace(to_dict=lambda:{}))
    monkeypatch.setattr(measurement,'Measurements',lambda *a:SimpleNamespace(close=lambda:None))
    monkeypatch.setattr('beanoflight.machine_jobs.shadow.ShadowMeasurements',
                        lambda *a,**k:SimpleNamespace(observe=lambda *a:None,report=lambda:None))
    class Capture:
        instance=None
        def __init__(self,*args):Capture.instance=self;self.prepared=False;self.origin=None;self.finished=False
        def prepare(self):assert Source.instance.primed;self.prepared=True
        def begin(self,origin):
            assert self.prepared
            if self.origin is None:self.origin=origin
        def request_stop(self):pass
        def snapshot(self):return {'state':'test-only'}
        def finish(self):self.finished=True
    monkeypatch.setattr(module,'ScheduledCapture',Capture)
    # The runner records the homography hash, even with fake devices.
    pack=Path(c['calibration_pack']);(pack/'geometry').mkdir();(pack/'geometry/homography.json').write_text('{}')
    b={'cameras':{'frame_rate_hz':60},'conveyor':{'speed_steps_per_second':90,'direction':'reverse','acceleration_steps_per_second_squared':10},
       'vibration_motor':{'duty_percent':28,'frequency_hz':4000,'direction':'clockwise'}}
    if profiling:b['valves']={'lead_ms':4}
    req={'source':'live','image_mode':'none','duration_seconds':.3,'settings':b,'settings_sha256':fingerprint(b),'configuration':configuration(c),'start_paused':start_paused}
    if with_fastcam:req['fastcam']={'settings':{'external_trigger':True},'trigger':{'mode':'multiple'}}
    if profiling:req.update(recipe='all_pass_through',measurement_profile='stereo_provisional_v2')
    s=Store(tmp_path/'journal.db');key=str(uuid4());s.create(key,req);r=Runner(s,key,req,c)
    return SimpleNamespace(r=r, s=s, key=key, Device=Device, Source=Source, Producer=Producer, Capture=Capture,
                           stop_pending=stop_pending, allow_reply=allow_reply, profiling=profiling)


@pytest.mark.parametrize('fault_state', ['latched', 'before_heartbeat', 'no_fault', 'lost_lease',
                                         'expired', 'other_owner_expired'])
def test_job_reports_feeder_guard_if_capture_exits_first(tmp_path, monkeypatch, fault_state):
    from beanoflight.source import SourceError

    job = fake_live_job(tmp_path, monkeypatch)
    job.r.request['settings']['vibration_motor']['rms_control'] = {'target_g': 2.2}
    feedback = {'fault': 'Tray vibration measured 49.1 Hz, outside the 50–150 Hz operating range',
                'latest': {'rms_g': 0.76, 'feedback_eligible': False}}
    calls = []
    def api(device, path, **data):
        calls.append(path)
    def state(device):
        assert 'stop' in calls
        if fault_state == 'lost_lease':
            raise OSError('Controller unreachable')
        if fault_state in {'expired', 'other_owner_expired'}:
            expiry = {'client_id': device.client_id if fault_state == 'expired' else 'another-job',
                      'heartbeat_age_s': 3.1, 'timeout_s': 3, 'expired_at': '2026-11-27T11:46:56Z'}
            return {'lease': {'client_id': None, 'last_expiry': expiry}, 'tray_feedback': feedback}
        return {'lease': {'client_id': device.client_id},
                'tray_feedback': feedback if fault_state == 'before_heartbeat' else None}
    def failed_frame(source, index):
        if fault_state == 'latched':
            job.Device.instance.tray_feedback = feedback
        raise SourceError('external trigger stopped')
    monkeypatch.setattr(job.Device, 'api', api)
    monkeypatch.setattr(job.Device, 'state', state)
    monkeypatch.setattr(job.Source, 'frame', failed_frame)
    job.r.run()
    status = job.s.job(job.key)
    assert status['state'] == 'failed'
    assert 'external trigger stopped' in status['error']
    faults = [e['data'] for e in job.s.events(job.key) if e['kind'] == 'tray_feedback_fault']
    if fault_state in {'latched', 'before_heartbeat'}:
        assert status['error'].startswith('Tray feedback fault: ' + feedback['fault'])
        assert faults == [feedback]
        assert status['manual_motors']['latest_rms'] == feedback['latest']
    elif fault_state == 'expired':
        assert status['error'].startswith('Machine control heartbeat expired after 3.1 s (3 s timeout)')
        events = [e['data'] for e in job.s.events(job.key) if e['kind'] == 'control_lease_expired']
        assert len(events) == 1 and events[0]['client_id'] == job.Device.instance.client_id
        assert not faults
    else:
        assert status['error'] == 'SourceError: external trigger stopped'
        assert faults == []


@pytest.mark.parametrize('start_paused,prime_failure,with_fastcam,drain_reply',[
    (paused,failed,camera,'immediate') for paused in (False,True) for failed in (False,True) for camera in (False,True)
]+[(False,False,False,reply) for reply in ('delayed','failure','emergency')])
def test_live_lifecycle_with_fake_devices_pause_keeps_cameras_and_duration_excludes_pause(tmp_path,monkeypatch,start_paused,prime_failure,with_fastcam,drain_reply):
    job=fake_live_job(tmp_path,monkeypatch,start_paused,prime_failure,with_fastcam,drain_reply)
    r,s,key=job.r,job.s,job.key
    Device,Source,Producer,Capture=job.Device,job.Source,job.Producer,job.Capture
    stop_pending,allow_reply,profiling=job.stop_pending,job.allow_reply,job.profiling
    r.thread.start()
    if prime_failure:
        r.thread.join(5)
        assert not r.thread.is_alive() and r.state=='failed'
        assert 'Synthetic first stereo pair unavailable' in r.error
        assert ('feed',True) not in Device.instance.calls
        assert Source.instance.prime_calls==1 and Source.instance.indices==[] and Source.instance.closed
        assert Producer.instance.closed and Device.instance.calls[-1]=='release'
        assert r.active==0 and s.job(key)['final_sequence'] is not None
        assert Capture.instance is None  # USB camera never starts after failed source priming.
        return
    def wait(state):
        limit=time.monotonic()+5
        while r.state!=state and time.monotonic()<limit:time.sleep(.01)
        assert r.state==state,r.error
    if start_paused:
        wait('paused');assert ('feed',True) not in Device.instance.calls
        r.command('resume')
    wait('running');r.command('pause');wait('paused');before=r.active
    time.sleep(.2);assert abs(r.active-before)<.025 and not Producer.instance.closed
    r.command('resume');wait('running')
    if drain_reply!='immediate':
        assert stop_pending.wait(2)
        try:
            r.command('end')
            before_frames=len(Source.instance.indices)
            limit=time.monotonic()+1
            while len(Source.instance.indices)<before_frames+3 and time.monotonic()<limit:time.sleep(.01)
            assert len(Source.instance.indices)>=before_frames+3
            if drain_reply=='emergency':
                r.command('stop')
                assert 'stop' in Device.instance.calls
        finally:allow_reply.set()
    r.thread.join(6)
    drain=[event['data'] for event in s.events(key) if event['kind']=='drain']
    phases=[event['phase'] for event in drain]
    if drain_reply in ('failure','emergency'):
        assert r.state=='failed' and Device.instance.calls[-1]=='release'
        assert 'completed' not in phases and 'stop' in Device.instance.calls
        if drain_reply=='failure':assert 'feed_stop_failed' in phases and 'refused feed stop' in r.error
        return
    assert phases==['feed_stop_requested','feed_stop_acknowledged','completed']
    evidence=s.events(key)
    transitions=[e['data'] for e in evidence if e['kind']=='feed_timing']
    gaps=[e['data'] for e in evidence if e['kind']=='reader_sequence_gap']
    if profiling:
        assert [d['transition'] for d in transitions]==['resume' if start_paused else 'start','pause','resume']
        assert all(d['acknowledged_monotonic_ns']>=d['requested_monotonic_ns'] for d in transitions)
        assert len([e for e in evidence if e['kind']=='reader_first_frame'])==1
        assert len(gaps)==1 and gaps[0]['skipped_right_exposures']==3
        previous,current=gaps[0]['previous'],gaps[0]['current']
        assert previous['index']==1 and current['index']==2
        assert previous['finished_ns']<=current['read_started_ns']<=current['ready_ns']<=current['tracked_ns']<=current['finished_ns']
    else:
        assert not transitions and not gaps
    assert drain[-1]['monotonic_ns']-drain[1]['acknowledged_monotonic_ns']>=2_000_000_000
    assert r.state=='completed',r.error
    assert .3<=r.active<.4 and r.status()['elapsed_seconds']>.5
    calls=[item for item in Device.instance.calls if item!='high-speed/config']
    assert calls[:4]==['acquire','configure','verified',('feed',True)]
    assert ('feed',False) in Device.instance.calls and Device.instance.calls[-1]=='release'
    assert Producer.instance.closed and s.job(key)['final_sequence'] is not None
    assert Source.instance.prime_calls==1 and Source.instance.indices[0]==0 and Source.instance.closed
    assert not list((tmp_path/'jobs'/key).rglob('*.png'))
    if with_fastcam:assert Capture.instance.prepared and Capture.instance.origin is not None and Capture.instance.finished


def wait_until(predicate):
    deadline=time.monotonic()+3
    while not predicate() and time.monotonic()<deadline:time.sleep(.005)
    assert predicate()


def test_reader_advances_through_all_feed_acks(tmp_path,monkeypatch):
    gates=[(threading.Event(),threading.Event()) for _ in range(3)]
    transitions=[]
    def rpc(path,data):
        if path=='vibration/enabled' and len(transitions)<len(gates):
            entered,release=gates[len(transitions)]
            transitions.append(data['enabled'])
            entered.set()
            assert release.wait(3)
    job=fake_live_job(tmp_path,monkeypatch,on_rpc=rpc)
    r=job.r
    r.thread.start()
    try:
        for i,action in enumerate(('start','pause','resume')):
            if i:r.command(action)
            entered,release=gates[i]
            assert entered.wait(3)
            count=len(job.Source.instance.indices)
            wait_until(lambda:len(job.Source.instance.indices)>=count+3)
            assert r.state==('starting','running','paused')[i] and not r.pause_ready
            if i:assert r.valve_inhibit.is_set()
            release.set()
            wait_until(lambda:r.state==('running','paused','running')[i])
        assert transitions==[True,False,True] and not r.valve_inhibit.is_set()
        r.command('end')
    finally:
        for _,release in gates:release.set()
        r.thread.join(6)
    assert r.state=='completed',r.error
    timings=[e['data'] for e in job.s.events(job.key) if e['kind']=='feed_timing']
    assert [d['transition'] for d in timings]==['start','pause','resume']
    for d in timings:
        assert d['next_reader_index_at_poll']-d['next_reader_index']>=3
        assert set(d['motor_acknowledgements_ns'])=={'conveyor/enabled','vibration/enabled'}


@pytest.mark.parametrize('action',['pause','end','stop','failure'])
def test_interrupted_enable_cannot_restart_motor_or_release_early(tmp_path,monkeypatch,action):
    entered,release=threading.Event(),threading.Event()
    calls=[]
    def rpc(path,data):
        calls.append((path,data.get('enabled')))
        if (path,data.get('enabled'))==('conveyor/enabled',True):
            entered.set()
            assert release.wait(3)
            if action=='failure':raise RuntimeError('injected acknowledgement timeout')
    job=fake_live_job(tmp_path,monkeypatch,start_paused=True,on_rpc=rpc)
    r=job.r
    r.thread.start()
    try:
        wait_until(lambda:r.state=='paused')
        r.command('resume')
        assert entered.wait(3)
        if action=='failure':
            r.command('pause');r.command('resume')  # An enable behind a failed RPC.
            wait_until(lambda:r.commands.empty())
        else:
            r.command(action)
            if action in {'stop','end'}:r.command('resume')
        if action=='stop':assert ('stop',None) in calls and r.controller.owned
        release.set()
        if action=='pause':
            wait_until(lambda:('vibration/enabled',False) in calls)
            r.command('end')
    finally:
        release.set();r.thread.join(6)
    assert not r.thread.is_alive() and job.Device.instance.calls[-1]=='release'
    assert ('vibration/enabled',True) not in calls
    assert calls.count(('conveyor/enabled',True))==1
    events=job.s.events(job.key)
    assert not any(e['kind']=='state' and e['data']['state']=='running' for e in events)
    reply=next(e['data'] for e in events if e['kind']=='feed_timing' and e['data']['transition']=='resume')
    assert 'acknowledged_monotonic_ns' not in reply
    if action=='failure':
        assert reply['outcome']=='failed' and 'timeout' in r.error
    else:
        assert reply['outcome']=='superseded' and set(reply['motor_acknowledgements_ns'])=={'conveyor/enabled'}
    if action in {'stop','failure'}:
        assert r.state=='failed' and calls[-1]==('stop',None)
    else:
        assert r.state=='completed' and calls[-2:]==[('conveyor/enabled',False),('vibration/enabled',False)]


@pytest.mark.parametrize('action',['pause','end','stop'])
def test_command_before_startup_blocks_initial_enable(tmp_path,monkeypatch,action):
    calls=[]
    job=fake_live_job(tmp_path,monkeypatch,on_rpc=lambda p,d:calls.append((p,d.get('enabled'))))
    r=job.r
    r.command(action)
    r.thread.start()
    if action=='pause':
        wait_until(lambda:r.state=='paused')
        r.command('end')
    r.thread.join(6)
    assert r.state==('failed' if action=='stop' else 'completed')
    assert not any(enabled for _,enabled in calls)


def test_emergency_stop_reasserted_after_inflight_vibration_enable(tmp_path,monkeypatch):
    entered,release=threading.Event(),threading.Event()
    applied=[]
    def rpc(path,data):
        if (path,data.get('enabled'))==('vibration/enabled',True):
            entered.set()
            assert release.wait(3)
        applied.append((path,data.get('enabled')))
    job=fake_live_job(tmp_path,monkeypatch,on_rpc=rpc)
    r=job.r
    r.thread.start()
    try:
        assert entered.wait(3)
        r.command('stop')
        assert applied[-1]==('stop',None)
    finally:
        release.set();r.thread.join(6)
    assert r.state=='failed' and job.Device.instance.calls[-1]=='release'
    assert applied.index(('stop',None))<applied.index(('vibration/enabled',True))<len(applied)-1
    assert applied[-1]==('stop',None)
    assert not any(e['kind']=='state' and e['data']['state']=='running' for e in job.s.events(job.key))


def test_pause_then_resume_during_enable_finishes_off_before_new_enable(tmp_path,monkeypatch):
    entered,release=threading.Event(),threading.Event()
    calls=[]
    def rpc(path,data):
        calls.append((path,data.get('enabled')))
        if len(calls)==1:
            entered.set()
            assert release.wait(3)
    job=fake_live_job(tmp_path,monkeypatch,on_rpc=rpc)
    r=job.r
    r.thread.start()
    try:
        assert entered.wait(3)
        r.command('pause');r.command('resume')
        assert r.valve_inhibit.is_set()
        release.set()
        wait_until(lambda:r.state=='running')
        assert not r.valve_inhibit.is_set()
        r.command('end')
    finally:
        release.set();r.thread.join(6)
    assert r.state=='completed',r.error
    assert calls==[('conveyor/enabled',True),
                   ('conveyor/enabled',False),('vibration/enabled',False),
                   ('conveyor/enabled',True),('vibration/enabled',True),
                   ('conveyor/enabled',False),('vibration/enabled',False)]


def test_tray_candidate_pinned_and_verified_before_camera_setup(monkeypatch):
    from beanoflight.machine_jobs.controller import Controller
    candidate = json.loads((Path(__file__).parents[1] /
        'beanosort/src/beanosort/static/sorter_candidate_settings.json').read_text())
    rms = candidate['vibration_motor']['rms_control']
    assert (rms['target_g'], candidate['conveyor']['speed_steps_per_second'],
            candidate['vibration_motor']['duty_percent']) == (2.15, 60, 22.0)
    assert candidate['conveyor']['lidar_settings'] == dict(enabled=True,threshold_mm=85,kp=5,ki=1)
    controller = Controller('unused','test')
    calls = []
    monkeypatch.setattr(controller,'api',lambda path, **data: calls.append((path,data)))
    monkeypatch.setattr(controller,'state',lambda: {})
    with pytest.raises(RuntimeError, match='pinned tray'):
        controller.configure(candidate)
    assert [p for p,_ in calls] == ['conveyor/config','vibration/config']
    assert calls[-1][1]['rms_control'] == rms
    monkeypatch.setattr(controller,'state',lambda: {'tray_feedback': {'settings': rms}})
    controller.configure(candidate)
    assert calls[-1][0] == 'triggers/enabled'


def test_live_acquire_journals_applied_lidar_settings_before_enabling_feed(monkeypatch):
    from beanoflight.machine_jobs.controller import Controller
    from unittest.mock import Mock
    client = Controller('unused', 'live')
    client.capture_lidar = True
    client.on_lidar_change = Mock()
    settings = dict(job=True, captured_at='2026-11-30T12:00:00+00:00',
                    settings=dict(enabled=False, threshold_mm=147))
    state = dict(connection={'firmware':'0.9.3-feeder3-s3'}, conveyor_lidar=settings,
                 lease={'timeout_s':10})
    client.api = Mock(return_value=state)
    monkeypatch.setattr(client, '_heartbeat', lambda:None)
    client.acquire()
    assert client.api.call_args_list[0].kwargs['capture_lidar'] is True
    client.on_lidar_change.assert_called_once_with('conveyor_lidar_settings', settings)
    assert client.lidar_feedback['settings'] == {'enabled':False, 'threshold_mm':147}
    recipe = {'conveyor': {'speed_steps_per_second': 20, 'direction':'forward'}}
    assert client.feed_settings(recipe) == recipe
    client.lidar_feedback = {**settings, 'starting_sps':60, 'settings':{'enabled':True, 'kp':10, 'ki':1}}
    assert client.feed_settings(recipe)['conveyor'] == {'speed_steps_per_second':60, 'direction':'forward'}
    assert recipe['conveyor']['speed_steps_per_second'] == 20
    client.close()
    del state['conveyor_lidar']
    with pytest.raises(RuntimeError, match='did not snapshot'):
        client.acquire()
    client.close()


def test_speaker_job_pause_resume_and_fault(monkeypatch):
    from beanoflight.machine_jobs.controller import Controller
    from beanoflight.machine_jobs.store import fingerprint
    from pathlib import Path
    import json
    import pytest
    static = Path(__file__).resolve().parents[2] / 'ESP_Web_controller/app/static'
    bundle = json.loads((static / 'candidate-settings-s3-speaker-v9.json').read_text())
    old = json.loads((static / 'candidate-settings-s3-speaker-v8.json').read_text())
    assert bundle['derived_from_settings_sha256'] == fingerprint(old)
    assert bundle['cameras'] == old['cameras'] and bundle['conveyor'] == old['conveyor']
    assert 'vibration_motor' not in bundle
    ctl = Controller('fixture', 'test-job')
    ctl.speaker_settings = bundle['vibration_speaker']
    calls = []
    def api(endpoint, **data):
        calls.append((endpoint, data))
        return data
    monkeypatch.setattr(ctl, 'api', api)
    assert ctl.feed(True)
    first = ctl.speaker_run
    ctl.observe_speaker(first, {'run_id': first, 'enabled': True, 'rms_g': 1.81})
    assert ctl.feed(False) and ctl.speaker_run is None
    assert ctl.feed(True) and ctl.speaker_run != first
    assert [path for path, _ in calls] == [
        'conveyor/enabled', 'job-speaker/start', 'conveyor/enabled', 'job-speaker/stop',
        'conveyor/enabled', 'job-speaker/start']
    assert calls[1][1]['settings'] == calls[5][1]['settings'] == ctl.speaker_settings
    with pytest.raises(RuntimeError, match='sensor_fault'):
        ctl.observe_speaker(ctl.speaker_run, {'run_id': ctl.speaker_run, 'enabled': False, 'reason': 'sensor_fault'})
    assert ctl.stopped_control_fault()[0] == 'speaker_fault'


def test_peak_job_preserves_applied_profile_and_checks_bounds(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    cfg['live_feeder'] = 'speaker-v1'
    path = Path(cfg['settings_file'])
    base = json.loads(path.read_text())
    preset = dict(method='speaker-peak-v2', frequency_hz=37, duty_percent=10, interval_s=5)
    base['vibration_speaker'] = preset
    path.write_text(json.dumps(base))
    manager = Manager(cfg)
    try:
        catalog = manager.catalog()
        profile = dict(preset, duty_percent=7.65, interval_s=3)
        request = dict(machine_id=cfg['machine_id'], source='live', recipe='all_pass_through',
                       duration_seconds=30, image_mode='none', settings=base, settings_sha256=fingerprint(base),
                       configuration=catalog['configuration'], speaker_settings=profile)
        calls = []
        def runner(store, key, req, cfg):
            return SimpleNamespace(thread=SimpleNamespace(start=lambda: calls.append(req)))
        monkeypatch.setattr('beanoflight.machine_jobs.server.Runner', runner)
        for invalid in (dict(profile, duty_percent=11), dict(profile, frequency_hz=37.12),
                        dict(profile, target_g=1.8), dict(profile, interval_s=0)):
            with pytest.raises(ValueError, match='speaker'):
                manager.start(str(uuid4()), dict(request, speaker_settings=invalid))
        manager.start(str(uuid4()), request)
        assert calls == [request] and calls[0]['speaker_settings'] == profile
        assert calls[0]['settings']['vibration_speaker'] == preset
    finally:
        manager.lockfile.close()
