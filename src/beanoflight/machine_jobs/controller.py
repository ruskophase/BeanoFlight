"""Single lease owner. Heartbeats are independent of camera and journal work."""
import faulthandler
import json
from http.client import HTTPException
import signal
import threading
import time
import urllib.request
import uuid
from urllib.error import HTTPError


# Only the single-job Linux service uses its process timer for diagnostics.
_trace_heartbeat_stalls = False


def enable_heartbeat_traces():
    global _trace_heartbeat_stalls
    faulthandler.register(signal.SIGALRM, all_threads=True)
    _trace_heartbeat_stalls = True


class Controller:
    def __init__(self,url,job_id):
        self.url=url.rstrip('/');self.client_id='beanosort-job:'+job_id
        self.owned=False;self.error=None;self.quit=threading.Event();self.thread=None
        self.last_progress=time.monotonic();self.watch_progress=False
        self.tray_feedback=None;self.on_tray_sample=None
        self.speaker_settings = None
        self.speaker_run = None
        self.speaker_report = None
        self.speaker_fault = None
        self.on_speaker_start = None
        self.capture_lidar=False
        self.lidar_feedback=None
        self.on_lidar_change=None
        self.lease_timeout_s=None

    def api(self,path,**data):
        req=urllib.request.Request(self.url+'/api/'+path,
            json.dumps({'client_id':self.client_id,**data}).encode(),{'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=2) as r: return json.load(r)
        except HTTPError as exc:
            try:detail=json.loads(exc.read(4096)).get('detail',str(exc))
            except ValueError:detail=str(exc)
            raise RuntimeError(str(detail)) from None

    def acquire(self):
        options = {'capture_lidar': True} if self.capture_lidar else {}
        if self.speaker_settings is not None:
            options["job_speaker"] = self.speaker_settings
        state=self.api('control/acquire',operator_name='BeanoSort job',**options);self.owned=True
        if self.speaker_settings is not None:
            if not state.get("device", {}).get("speaker_sorter") or state["lease"].get("job_speaker") != self.speaker_settings:
                raise RuntimeError("Station did not acknowledge this job's pinned speaker profile")
        if self.capture_lidar and (state.get('connection',{}).get('firmware') or '').endswith('-s3'):
            pinned = state.get('conveyor_lidar') or {}
            if not pinned.get('job') or not isinstance(pinned.get('settings'),dict):
                raise RuntimeError('Waveform controller did not snapshot the WebGUI LiDAR settings')
            self.lidar_feedback = pinned
            if self.on_lidar_change:
                self.on_lidar_change('conveyor_lidar_settings', pinned)
        self.lease_timeout_s=state['lease']['timeout_s']
        self.thread=threading.Thread(target=self._heartbeat,daemon=True);self.thread.start()
        self.api('stop')

    def state(self):
        with urllib.request.urlopen(self.url+'/api/state',timeout=2) as r:return json.load(r)

    def stopped_control_fault(self):
        """Read this job's latched stop reason even if capture exited first."""
        if self.speaker_fault:
            return 'speaker_fault', self.speaker_fault
        lidar = self.lidar_feedback or {}
        if lidar.get('fault'):
            return 'conveyor_lidar_fault', lidar
        feedback = self.tray_feedback or {}
        if not feedback.get('fault'):
            try:
                state = self.state()
            except (OSError, HTTPException, ValueError, RuntimeError):
                return None
            lease = state.get('lease', {})
            expiry = lease.get('last_expiry') or {}
            if expiry.get('client_id') == self.client_id:
                fault = (f"Machine control heartbeat expired after {expiry['heartbeat_age_s']:g} s "
                         f"({expiry['timeout_s']:g} s timeout)")
                return 'control_lease_expired', dict(expiry, fault=fault)
            if lease.get('client_id') != self.client_id:
                return None
            lidar = state.get('conveyor_lidar') or {}
            if lidar.get('fault'):
                self.lidar_feedback = lidar
                return 'conveyor_lidar_fault', lidar
            feedback = state.get('tray_feedback') or {}
            if not feedback.get('fault'):
                return None
            self.tray_feedback = feedback
        return 'tray_feedback_fault', {'fault': feedback['fault'], 'latest': feedback.get('latest')}

    def _heartbeat(self):
        # A one-shot native stack dump can run even when a thread holds the GIL.
        # It writes to the journal and has no connection to lease renewal or STOP.
        tracing = _trace_heartbeat_stalls and self.lease_timeout_s is not None
        try:
            self._send_heartbeats(tracing)
        finally:
            if tracing:
                signal.setitimer(signal.ITIMER_REAL, 0)

    def _send_heartbeats(self, tracing):
        if tracing:
            signal.setitimer(signal.ITIMER_REAL, self.lease_timeout_s)
        while not self.quit.wait(.75):
            try:
                expected_run = self.speaker_run
                heartbeat = self.api('control/heartbeat')
                if expected_run and expected_run == self.speaker_run:
                    self.observe_speaker(expected_run, heartbeat.get('speaker'))
                lidar = heartbeat.get('conveyor_lidar')
                if lidar and self.capture_lidar:
                    previous_lidar = self.lidar_feedback or {}
                    self.lidar_feedback = lidar
                    if self.on_lidar_change and any(lidar.get(k) != previous_lidar.get(k)
                            for k in ('mode','normal_sps','effective_sps','fault')):
                        self.on_lidar_change('conveyor_lidar_change', lidar)
                    if lidar.get('fault'):
                        raise RuntimeError('LiDAR conveyor fault: ' + lidar['fault'])
                if tracing:
                    signal.setitimer(signal.ITIMER_REAL, self.lease_timeout_s)
                feedback = heartbeat.get('tray_feedback')
                previous = (self.tray_feedback or {}).get('latest')
                self.tray_feedback = feedback
                if feedback:
                    if feedback.get('fault'):
                        raise RuntimeError('Tray feedback fault: ' + feedback['fault'])
                    latest = feedback.get('latest')
                    if latest and latest != previous and self.on_tray_sample:
                        self.on_tray_sample(latest)
                if self.watch_progress and time.monotonic()-self.last_progress>5:
                    raise RuntimeError('Image processing stopped making progress')
            except Exception as exc:
                self.error=str(exc)
                try:self.api('stop')
                except Exception:pass
                return

    def observe_speaker(self, run_id, report):
        if not report or report.get("run_id") != run_id or not report.get("enabled"):
            reason = (report or {}).get("reason", "missing report")
            message = f"Speaker feed stopped or lost its run identity ({reason})"
            self.speaker_fault = {"fault": message, "run_id": run_id, "report": report}
            raise RuntimeError(message)
        if report != self.speaker_report:
            self.speaker_report = report
            if self.on_tray_sample:
                self.on_tray_sample(report)

    def feed_settings(self, bundle):
        """Resolve the job's pinned LiDAR base speed without editing the recipe snapshot."""
        lidar = self.lidar_feedback or {}
        if not (lidar.get('settings') or {}).get('enabled') or lidar.get('starting_sps') is None:
            return bundle
        return {**bundle, 'conveyor': {**bundle['conveyor'], 'speed_steps_per_second': lidar['starting_sps']}}

    def configure(self,b,external_trigger=None):
        c=b['conveyor'];v=b.get('vibration_motor');a=b['cameras']
        self.set_conveyor(c,c['speed_steps_per_second'])
        if self.speaker_settings is not None:
            if b.get('vibration_speaker') != self.speaker_settings or v is not None:
                raise ValueError('Invalid feeder identity in the job configuration')
        elif v.get('rms_control'):
            self.api('vibration/config', frequency_hz=v['frequency_hz'], duty_percent=v['duty_percent'],
                     direction=v['direction'], rms_control=v['rms_control'])
            if self.state().get('tray_feedback', {}).get('settings') != v['rms_control']:
                raise RuntimeError('Controller did not acknowledge the pinned tray RMS configuration')
        else:
            self.set_vibration(v,v['duty_percent'])
        self.api('triggers/config',frequency_hz=a['frame_rate_hz'],low_us=a['trigger_low_us'])
        self.api('strobe/config',lead_us=a['strobe_lead_us'],lag_us=a['strobe_lag_us'])
        if external_trigger is not None:
            self.api('high-speed/config',**external_trigger)
        self.api('strobe/enabled',enabled=True);self.api('triggers/enabled',enabled=True)

    def verify_configuration(self,b):
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            if self.error:raise RuntimeError(self.error)
            s=self.state();c=s.get('conveyor',{});a=b['cameras']
            if (s.get('lease',{}).get('client_id')==self.client_id and s.get('mode')!='FAILSAFE'
                and s.get('triggers',{}).get('enabled') and s.get('strobe',{}).get('enabled')
                and abs(s['triggers']['frequency_hz']-a['frame_rate_hz'])<.01
                and s['triggers']['low_us']==a['trigger_low_us']
                and s['strobe']['lead_us']==a['strobe_lead_us'] and s['strobe']['lag_us']==a['strobe_lag_us']
                and c.get('speed_sps')==b['conveyor']['speed_steps_per_second']
                and c.get('direction')==b['conveyor']['direction']
                and self.feeder_ready(s, b)
                and not c.get('enabled') and not s.get('high_speed',{}).get('enabled')):
                return
            time.sleep(.1)
        raise RuntimeError('Controller did not confirm the pinned settings and capture readiness')

    def feeder_ready(self, state, bundle):
        if self.speaker_settings is not None:
            return (state.get('device', {}).get('speaker_sorter')
                    and state.get('lease', {}).get('job_speaker') == self.speaker_settings
                    and (state.get('speaker') or {}).get('enabled') is False)
        actual = state.get('vibration_motor', {})
        pinned = bundle['vibration_motor']
        return (not actual.get('enabled')
                and all(actual.get(k) == pinned[k] for k in ('frequency_hz', 'duty_percent', 'direction'))
                and state.get('tray_feedback', {}).get('settings') == pinned.get('rms_control'))

    def set_conveyor(self, settings, speed):
        self.api('conveyor/config', speed_sps=speed, direction=settings['direction'],
                 acceleration_sps2=settings['acceleration_steps_per_second_squared'])

    def set_vibration(self, settings, duty):
        self.api('vibration/config', duty_percent=duty, frequency_hz=settings['frequency_hz'],
                 direction=settings['direction'])

    def feed(self, enabled, *, enable_allowed=None, on_ack=None, vibrate=True):
        speaker = self.speaker_settings is not None
        feeder = 'vibration/enabled'
        if speaker:
            feeder = 'job-speaker/start' if enabled else 'job-speaker/stop'
        for endpoint in ('conveyor/enabled', feeder):
            if enabled and endpoint == 'vibration/enabled' and not vibrate:
                continue
            if enabled and enable_allowed is not None and not enable_allowed():
                return False
            if speaker and endpoint == feeder:
                if enabled:
                    run_id = uuid.uuid4().hex
                    ack = self.api(feeder, settings=self.speaker_settings, run_id=run_id, duration_s=0)
                    if ack.get("run_id") != run_id:
                        raise RuntimeError("Speaker start was not acknowledged")
                    self.speaker_report = None
                    self.speaker_run = run_id
                    if self.on_speaker_start:
                        self.on_speaker_start(run_id)
                else:
                    self.speaker_run = None
                    self.api(feeder)
            else:
                self.api(endpoint, enabled=enabled)
            if on_ack is not None:
                on_ack(endpoint)
        return True

    def close(self):
        if not self.owned:return
        try:self.api('control/release')
        finally:
            self.quit.set()
            if self.thread:self.thread.join(3)
            self.owned=False


def valve_status(controller):
    state = controller.state().get('valves', {})
    ready = bool(state.get('connected') and state.get('synchronized') and not state.get('testing')
                 and state.get('sorting_enabled', True)
                 and not state.get('busy') and not any(state.get('gate_states', {}).values()))
    return {'ready': ready, 'connected': bool(state.get('connected')),
            'synchronized': bool(state.get('synchronized'))}
