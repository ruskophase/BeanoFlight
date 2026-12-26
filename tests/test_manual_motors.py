"""Hardware-free tests of the lease owner, including partial RPC failures."""
from copy import deepcopy
from types import SimpleNamespace
import threading
import pytest

from beanoflight.machine_jobs.controller import Controller
from beanoflight.machine_jobs.feed import LiveFeed
from beanoflight.machine_jobs.manual_motors import ManualMotors, validate
from beanoflight.machine_jobs.server import Manager
from test_machine_jobs import config, fake_live_job, wait_until


@pytest.fixture
def machine(tmp_path):
    manager = Manager(config(tmp_path))
    settings = {'vibration_motor': {'frequency_hz': 4000, 'direction': 'clockwise', 'duty_percent': 28},
                'conveyor': {'speed_steps_per_second': 90, 'direction': 'reverse', 'acceleration_steps_per_second_squared': 10}}
    manager.store.create('job', {'source': 'live', 'settings': settings})
    device = Controller('http://unused', 'job')
    calls = []
    def record(endpoint, **values):
        calls.append((endpoint, values))
    device.api = record
    mode = ['running', 0]
    events = []
    feed = LiveFeed(device, lambda g: True, lambda: None, lambda *a: None, False)
    motors = ManualMotors(feed, settings, lambda: tuple(mode) if mode[0] else None,
                          lambda kind, data: events.append((kind, data)))
    manager.runners['job'] = SimpleNamespace(manual_motors=motors)
    def submit(key='first', revision=0, speed=90, duty=28):
        return manager.update_motors('job', dict(id=key, revision=revision, operator='operator-1',
                                                 speed_sps=speed, duty_percent=duty))
    try:
        yield SimpleNamespace(submit=submit, calls=calls, events=events, manager=manager, mode=mode,
                              feed=feed, device=device, settings=settings, motors=motors, record=record)
    finally:
        feed.join()
        manager.lockfile.close()


def test_explicit_changed_only_cached_reads_and_durable_retries(machine):
    x = machine
    before = deepcopy(x.settings)
    for _ in range(5):
        assert x.manager.motor_status('job')['speed_sps'] == 90
    assert x.calls == []
    assert x.submit('no-change')['state'] == 'unchanged'
    assert x.calls == []
    result = x.submit(speed=115, duty=27.5)
    assert x.calls == [('conveyor/config', {'direction':'reverse','acceleration_sps2':10,'speed_sps':115}),
                       ('vibration/config', {'direction':'clockwise','frequency_hz':4000,'duty_percent':27.5})]
    assert x.settings == before and result['state'] == 'acknowledged'
    assert x.submit(speed=115, duty=27.5) == result
    assert x.submit('old-tab', speed=110)['state'] == 'not_sent'
    assert len(x.calls) == 2
    assert x.submit('only-speed', 1, 120, 27.5)['outcomes'] == {'speed_sps':'acknowledged'}
    assert len(x.calls) == 3
    x.manager.runners.clear()
    assert x.submit('only-speed', 1, 120, 27.5)['state'] == 'acknowledged'
    assert x.submit('closed', 2)['state'] == 'not_sent'
    assert len(x.calls) == 3
    assert x.events[-1][1]['acknowledged_monotonic_ns']['speed_sps'] > 0


def test_zero_pwm_resume_and_restore(machine):
    x = machine
    x.submit(duty=0)
    x.mode[0] = 'paused'
    x.feed.request('resume', 0, 0, None)
    x.feed.worker.submit(lambda: None).result()  # Wait for the queued resume.
    assert x.calls[-1] == ('conveyor/enabled', {'enabled':True})
    assert len(x.calls) == 2
    x.submit('paused-duty', 1, duty=25)
    assert len(x.calls) == 3 and x.calls[-1][0] == 'vibration/config'
    x.feed.request('resume', 0, 0, None)
    x.feed.worker.submit(lambda: None).result()
    assert x.calls[-1] == ('vibration/enabled', {'enabled':True})
    x.mode[0] = 'running'
    x.submit('off-again', 2, duty=0)
    x.submit('running-duty', 3, duty=12.5)
    assert [path for path,_ in x.calls[-2:]] == ['vibration/config','vibration/enabled']


def test_partial_failure_and_explicit_retry(machine):
    x = machine
    def fail(path, **values):
        x.record(path, **values)
        if path == 'vibration/config':raise OSError('acknowledgement timeout')
    x.device.api = fail
    result = x.submit(speed=118,duty=12.5)
    assert result['outcomes'] == {'speed_sps':'acknowledged','duty_percent':'unconfirmed'}
    status = x.manager.motor_status('job')
    assert status['speed_sps'] == 118 and status['duty_percent'] is None
    assert result == x.submit(speed=118,duty=12.5) and len(x.calls) == 2
    x.device.api = x.record
    x.submit('retry', 1, 118, 12.5)
    assert x.calls[-2][0] == 'vibration/config' and len(x.calls) == 4


def test_stop_during_zero_to_positive_prevents_enable_and_reader_keeps_up(tmp_path,monkeypatch):
    blocked,release = threading.Event(),threading.Event()
    calls = []
    def endpoint(path,values):
        calls.append((path,values))
        if path=='vibration/config' and values['duty_percent']==12:
            blocked.set()
            assert release.wait(3)
    job = fake_live_job(tmp_path,monkeypatch,on_rpc=endpoint)
    job.r.request['duration_seconds'] = 20
    job.r.thread.start()
    try:
        wait_until(lambda:job.r.state=='running')
        motors = job.r.manual_motors
        args = dict(revision=0,speed_sps=90,duty_percent=0,operator='test')
        assert motors.apply('zero',args)['state']=='acknowledged'
        result=[]
        thread=threading.Thread(target=lambda:result.append(motors.apply('positive',dict(args,revision=1,duty_percent=12))))
        thread.start()
        assert blocked.wait(3)
        count=len(job.Source.instance.indices)
        wait_until(lambda:len(job.Source.instance.indices)>=count+3)
        job.r.command('stop')
        assert calls[-1][0]=='stop'
    finally:
        release.set()
        job.r.thread.join(6)
    thread.join(3)
    after = calls[calls.index(('vibration/config',{'duty_percent':12,'frequency_hz':4000,'direction':'clockwise'}))+1:]
    assert not any(p.endswith('/enabled') and d['enabled'] for p,d in after)
    assert job.r.state=='failed' and not motors.snapshot()['available']


@pytest.mark.parametrize('override',[{'speed_sps':9},{'speed_sps':5001},{'speed_sps':True},
    {'duty_percent':-1},{'duty_percent':100.1},{'duty_percent':28.05},{'duty_percent':float('nan')},
    {'duty_percent':float('inf')},{'revision':True},{'operator':''},{'client_id':'forged'},{'enabled':True}])
def test_invalid_values(override):
    with pytest.raises(ValueError):
        validate(dict(speed_sps=90,duty_percent=28,revision=0,operator='user') | override)


def test_partial_change_pauses_before_second_rpc(machine):
    x=machine
    def interrupt(path, **values):
        x.record(path, **values)
        x.mode[:]=['paused',1]
    x.device.api=interrupt
    result=x.submit(speed=110,duty=19)
    assert result['state']=='interrupted'
    assert result['outcomes']=={'speed_sps':'acknowledged','duty_percent':'not_sent'}
    assert len(x.calls)==1
    status=x.manager.motor_status('job')
    assert status['speed_sps']==110 and status['duty_percent']==28


def test_authenticated_motor_endpoint_never_accepts_lease_or_enable_from_client(machine):
    import json
    from http.server import ThreadingHTTPServer
    from urllib.error import HTTPError
    from urllib.request import Request,urlopen
    from beanoflight.machine_jobs.server import make_handler
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(machine.manager,'test-token'))
    thread=threading.Thread(target=server.serve_forever);thread.start()
    url=f'http://127.0.0.1:{server.server_port}/v1/jobs/job/motors'
    def call(payload=None):
        body=json.dumps(payload).encode() if payload is not None else None
        with urlopen(Request(url,body,headers={'Authorization':'Bearer test-token'}),timeout=3) as r:
            return json.load(r)
    try:
        with pytest.raises(HTTPError) as err:urlopen(url)
        assert err.value.code==401
        assert call()['speed_sps']==90 and machine.calls==[]
        payload=dict(id='api',revision=0,speed_sps=125,duty_percent=28,operator='operator-1')
        with pytest.raises(HTTPError) as err:call(payload|{'client_id':'wrong'})
        assert err.value.code==409 and machine.calls==[]
        assert call(payload)['state']=='acknowledged'
        assert call()['speed_sps']==125 and len(machine.calls)==1
    finally:
        server.shutdown();thread.join();server.server_close()


def test_speed_display_and_duty_edit_after_a_physical_knob_click(machine):
    x = machine
    x.device.lidar_feedback = dict(knob_revision=2, normal_sps=92, effective_sps=46)
    assert x.motors.snapshot()['speed_sps'] == 92
    assert x.motors.snapshot()['revision'] == 1
    with pytest.raises(ValueError, match='changed'):
        x.motors.apply('old',dict(revision=0))
    assert x.submit('duty-only',revision=1,speed=92,duty=29)['state'] == 'acknowledged'
    assert all(path != 'conveyor/config' for path, _ in x.calls)


def test_speaker_apply_uses_running_segment_and_keeps_new_job_settings_on_resume(machine):
    x=machine
    preset=dict(method="speaker-peak-v2",frequency_hz=37,duty_percent=8,interval_s=5)
    settings=dict(x.settings,vibration_speaker=preset)
    del settings["vibration_motor"]
    x.manager.store.status("job",dict(state="completed"))
    x.manager.store.create("speaker-job",{"source":"live","settings":settings})
    x.device.speaker_settings=preset
    x.device.speaker_run="ac"*16
    motors=ManualMotors(x.feed,settings,lambda:tuple(x.mode),lambda kind,data:x.events.append((kind,data)))
    x.manager.runners["speaker-job"]=SimpleNamespace(manual_motors=motors)
    update=dict(id="apply-1",run_id=x.device.speaker_run,revision=1,operator="operator-1",
                speaker_settings=dict(preset,duty_percent=6.75,frequency_hz=38.1))
    reply=x.manager.update_motors("speaker-job",update)
    assert reply["state"]=="acknowledged" and x.manager.update_motors("speaker-job",update)==reply
    assert [name for name,_ in x.calls]==["job-speaker/apply"]
    assert motors.snapshot()["speaker"]==x.device.speaker_settings==update["speaker_settings"]
    assert x.manager.store.job("speaker-job")["request"]["settings"]["vibration_speaker"]==preset
    assert [kind for kind,_ in x.events]==["speaker_settings_requested","speaker_settings_result"]
    x.mode[0]="paused"
    assert x.manager.update_motors("speaker-job",dict(update,id="late"))["state"]=="not_sent"
    def acknowledge(endpoint, **values):
        x.calls.append((endpoint,values))
        return values
    x.device.api=acknowledge
    assert x.device.feed(False) and x.device.feed(True)
    assert x.calls[-1][0]=="job-speaker/start" and x.calls[-1][1]["settings"]==update["speaker_settings"]
