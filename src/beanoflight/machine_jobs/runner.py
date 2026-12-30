"""Headless machine jobs with explicit pass-through and calibrated valve recipes."""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter, defaultdict
from dataclasses import asdict
import copy
import hashlib
import json
import math
from pathlib import Path
import queue
import shutil
import statistics
import threading
import time

from . import LIVE_CUTOFF, SELECT_ALL, VALVE_RECIPES
from .store import encode, utc, fingerprint
from .controller import Controller,valve_status
from .feed import LiveFeed
from .fastcam import CameraHTTP,ScheduledCapture
from .manual_fastcam import ManualCamera
from .manual_motors import ManualMotors
from .storage import artifact_root


class Journal:
    def __init__(self, store, job):
        self.store=store;self.job=job;self.queue=queue.Queue(2048);self.error=None
        self.thread=threading.Thread(target=self._work,daemon=True);self.thread.start()
    def _work(self):
        while True:
            value=self.queue.get()
            try:
                if value is None:return
                if not self.error:
                    operation,kind,data=value
                    if operation=='status':self.store.status(self.job,data)
                    else:self.store.append(self.job,kind,data)
            except Exception as exc:self.error=exc
            finally:self.queue.task_done()
    def put(self,kind,data):
        self._put(('event',kind,data))
    def status(self,data):
        # A snapshot must not change while it waits behind numerical records.
        self._put(('status',None,copy.deepcopy(data)))
    def _put(self,value):
        if self.error:raise RuntimeError('Numerical journal failed') from self.error
        try:self.queue.put(value,timeout=.1)
        except queue.Full:raise RuntimeError('Numerical journal backlog exceeded its bound')
    def flush(self):
        self.queue.join()
        if self.error:raise RuntimeError('Numerical journal failed') from self.error
    def close(self):
        self.queue.put(None);self.thread.join()


class Runner:
    def __init__(self,store,key,request,config):
        self.store=store;self.key=key;self.request=request;self.config=config
        self.commands=queue.Queue();self.state='starting';self.active=0.;self.paused=0.;self.started=time.monotonic()
        self.metrics=Counter();self.error=None;self.controller=None;self.final_sequence=None
        self.thread=threading.Thread(target=self.run,name='machine-job-'+key,daemon=True)
        self.root=Path(config.get('artifact_root',config['data_root'])).expanduser().resolve()/key
        self.audit_root=Path(config['data_root'])/key
        self.raw_bundle=None;self.raw_report=None;self.source_stats={};self.paused_at=None;self.pause_ready=False
        self.valve_inhibit=threading.Event()
        self.valve_inhibit.set()  # Only an acknowledged start or resume admits valve plans.
        self.ending=threading.Event()
        self.emergency=threading.Event()
        self.feed_lock=threading.RLock()
        self.feed_generation=0
        self.valve_lock=threading.Lock()
        self.selective=request.get("recipe") in VALVE_RECIPES
        self.select_all=request.get("recipe")==SELECT_ALL
        self.withheld_reasons=Counter()
        self.fastcam=None
        self.manual_fastcam=None
        self.manual_motors=None
    def _end_feed(self):
        with self.feed_lock:
            self.ending.set()
            self.valve_inhibit.set()

    def _enable_allowed(self, generation):
        with self.feed_lock:
            return (generation == self.feed_generation and not self.ending.is_set()
                    and not (self.controller and self.controller.error))

    def motor_window(self):
        """An edit is valid only within one acknowledged, uninterrupted feed state."""
        with self.feed_lock:
            if self.ending.is_set() or not self.controller or not self.controller.owned or self.controller.error:
                return None
            if ((self.state=='running' and not self.valve_inhibit.is_set())
                    or (self.state=='paused' and self.pause_ready)):
                return self.state,self.feed_generation
            return None

    def command(self,action):
        if action not in {'pause','resume','end','stop'}:raise ValueError('Unknown command')
        with self.feed_lock:
            if action in {'pause','end','stop'}:
                self.feed_generation+=1
                self.valve_inhibit.set()
            if action=='stop':self.emergency.set()
            if action in {'end','stop'}:self.ending.set()
            if action in {'resume','end','stop'}:self.pause_ready=False
            self.commands.put((action,self.feed_generation))
        if action in {'stop','end'} and self.fastcam:self.fastcam.request_stop()
        if action in {'stop','end'} and self.manual_fastcam:self.manual_fastcam.request_stop()
        if action=='stop' and self.controller:
            with self.valve_lock:
                if self.controller.owned:self.controller.api('stop')
        return {'accepted':True,'action':action}
    def status(self):
        return {'state':self.state,'active_seconds':round(self.active,3),
            'paused_seconds':round(self.paused,3),
            'elapsed_seconds':round(time.monotonic()-self.started,3),'duration_seconds':self.request['duration_seconds'],
            'metrics':dict(self.metrics),'final_sequence':self.final_sequence,'error':self.error,
            **({'withheld_reasons':dict(self.withheld_reasons)} if self.select_all else {}),
            'measurement_profile':self.request.get('measurement_profile'),
            'image_mode':self.request['image_mode'],'raw_bundle':self.raw_bundle,
            'artifact_directory':str(self.root),
            'raw_recording_report':self.raw_report,
            'source_statistics':self.source_stats,'pause_drained':self.pause_ready,
            'images_location':'Jetson only; image bytes are not exported',
            'fastcam':self.fastcam.snapshot() if self.fastcam else {'state':'disabled'},
            'manual_motors':self.manual_motors.snapshot() if self.manual_motors else None,
            'conveyor_lidar':getattr(self.controller,'lidar_feedback',None),
            'manual_fastcam':self.manual_fastcam.snapshot() if self.manual_fastcam else None,
            'decision_basis': {
                SELECT_ALL: 'Select every confirmed track; calibrated nozzle and timing checks',
                LIVE_CUTOFF: 'First usable stereo feature; calibrated nozzle and timing checks',
            }.get(self.request.get('recipe'), 'All Pass-through; no measurements required and no valve plans issued')}
    def persist(self):self.store.status(self.key,self.status())
    def run(self):
        import cv2
        from beanoflight.analysis import AnalysisEngine
        from beanoflight.calibration import MetricPlaneCalibration,find_pinkplane_homography
        from beanoflight.detection import DetectorSettings,RawGreenDetector
        from beanoflight.source import MMapRawVideoSource
        from beanoflight.live_source import SharedMemoryRawStereoSource,FastCapLiveProducer
        from beanoflight.nozzle_map import resolve_gate_layout
        from .measurements import Measurements
        from .shadow import enabled, ShadowMeasurements, PROVISIONAL_PROFILE, ROI_PROFILE, PIPELINE_PROFILE
        from .reader_timing import ReaderFrame, ReaderTiming
        shadow_enabled=enabled(self.request)
        provisional=self.request.get('measurement_profile')==PROVISIONAL_PROFILE
        shadow=None
        roi = None
        pipeline_enabled = self.request.get('measurement_profile') == PIPELINE_PROFILE
        clips = None
        if self.request.get('diagnostic_clips'):
            from .diagnostic_clips import DiagnosticClips
            clips = DiagnosticClips(self.request['duration_seconds'],self.key)
        roi_enabled = self.request.get('measurement_profile') in (ROI_PROFILE, PIPELINE_PROFILE)
        cv2.setNumThreads(2 if shadow_enabled else 1)
        dispatch=None
        recent_predictions={}
        early_samples={}
        source=producer=measurer=None;pending=None;held=None;image_futures=[]
        workers=ThreadPoolExecutor(1,thread_name_prefix='stereo-measure')
        images=ThreadPoolExecutor(1,thread_name_prefix='stereo-save')
        feed=None
        index=0
        drain_started=False
        drain_complete=False
        last_right_sequence=None
        drain_boundary=None
        journal=Journal(self.store,self.key);beans={};unfinished=set();attempts=Counter();samples=defaultdict(list);timely=set()
        live=self.request['source']=='live';paced=self.request.get('paced',True)
        last_tick=time.monotonic();drain_until=None;last_status=0;last_frame_time=None
        bundle = self.request['settings']
        timing_lead = (self.request.get('measurement_valve_lead_ms', 5) if pipeline_enabled
                       else bundle.get('valves', {}).get('lead_ms', 0))
        if 'speaker_settings' in self.request:
            bundle = dict(bundle, vibration_speaker=self.request['speaker_settings'])
        fps = bundle['cameras']['frame_rate_hz']
        max_wall=self.request['duration_seconds']+self.config.get('maximum_pause_seconds',600)+60
        pack=Path(self.config['calibration_pack'])
        def emit(kind,data):
            journal.put(kind,data)
            if clips is not None:clips.event(kind,data)
        profile_measurements = self.request.get('profile_measurements', False)
        reader_timing=ReaderTiming(emit) if live and (shadow_enabled or profile_measurements) else None
        runtime_timing = None
        runtime_gc = None
        def apply_feed(transition, generation, at):
            nonlocal replay_origin
            with self.feed_lock:
                if self.ending.is_set():
                    return
                if transition == 'pause':
                    self.state='paused';self.paused_at=at
                elif self._enable_allowed(generation):
                    if self.paused_at is not None:
                        replay_origin+=at-self.paused_at
                    self.paused_at=None;self.pause_ready=False
                    self.valve_inhibit.clear()
                    self.state='running'
                    if self.fastcam:self.fastcam.begin(at)
                else:
                    return
            emit('state',{'state':self.state})

        def change_feed(transition, generation):
            if feed is None:
                apply_feed(transition,generation,time.monotonic())
            else:
                feed.request(transition,generation,index,last_right_sequence)

        def drain_event(phase, **details):
            emit('drain',{'phase':phase,'monotonic_ns':time.monotonic_ns(),
                 'reader_frames':index,'last_right_sequence':last_right_sequence,**details})
        def capture_event(e):
            if e.get('event')=='finalized':self.raw_bundle=e['path'];self.raw_report=e.get('report')
            if e.get('event')!='frame':emit('capture',e)
        def save_pair(row,left,right):
            target=self.root/'stereo'/str(row['bean_sequence']);target.mkdir(parents=True,exist_ok=True)
            paths=[]
            for cam,im in [('CamL',left),('CamR',right)]:
                path=target/f"{row['frame_index']:08d}-{cam}.png"
                if not cv2.imwrite(str(path),im):raise RuntimeError('Could not save stereo image')
                paths.append(str(path.relative_to(self.root)))
            return {'bean_sequence':row['bean_sequence'],'frame_index':row['frame_index'],'paths':paths}
        def collect_image(future):
            try:
                emit('images',future.result());self.metrics['image_pairs_saved']+=1
            except Exception as exc:
                self.metrics['image_pairs_failed']+=1
                emit('image_failed',{'error':str(exc)})
        def accept_measurement(seq,deadline,result,reason,completed_ns):
            if result is None:
                self.metrics['failed_measurements']+=1
                emit('measurement_failed',{'bean_sequence':seq,'reason':reason})
            else:
                row,left,right=result;row['bean_sequence']=seq
                row['nominal_decision_deadline_monotonic_ns']=deadline
                row['available_before_deadline']=deadline is not None and completed_ns<=deadline
                row['used_for_decision']=False
                if self.selective and not self.select_all and 'decision' not in beans[seq]:
                    from .selection import decision_value
                    result=decision_value(self.request['cutoff'],row)
                    if result is not None:
                        value,decision=result
                        beans[seq].update(decision=decision,decision_value=value)
                        self.metrics['measurements_used_for_decisions']+=1
                        self.metrics['matching_tracks']+=int(decision=='selected')
                        row['used_for_decision']=True
                        emit('selection_decision',{'bean_sequence':seq,'decision':decision,'value':value,
                             'frame_index':row['frame_index'],'cutoff':self.request['cutoff']})
                row['completed_monotonic_ns']=completed_ns
                self.metrics['measurements']+=1
                self.metrics['measurement_processing_ms_total']+=row['measurement_ms']
                if row['available_before_deadline']:
                    self.metrics['measurements_before_deadline']+=1
                    if seq not in timely:
                        timely.add(seq);self.metrics['beans_with_timely_measurements']+=1
                if not samples[seq]:self.metrics['beans_with_colour']+=1;self.metrics['beans_with_volume']+=1
                samples[seq].append(row)
                if len(samples[seq])==2:self.metrics['beans_with_two_pairs']+=1
                emit('measurement',row)
                if self.request['image_mode']=='stereo':
                    if len(image_futures)<8:image_futures.append(images.submit(save_pair,row,left,right))
                    else:self.metrics['image_pairs_skipped']+=1
        def collect(wait=False):
            nonlocal pending,held
            if roi is not None:
                roi.collect(wait)
            if pending is None or (not wait and not pending[0].done()):return
            future,seq,deadline,submission=pending
            try:
                result,reason=future.result()
                completed_ns=time.monotonic_ns()
                if profile_measurements and measurer.last_timing is not None:
                    emit('measurement_profile', dict(measurer.last_timing,
                        **submission, bean_sequence=seq,
                        collected_monotonic_ns=completed_ns,
                        nominal_decision_deadline_monotonic_ns=deadline))
                if self.selective and seq not in beans:
                    early_samples[seq]=(result,reason,completed_ns)
                else:
                    accept_measurement(seq,deadline,result,reason,completed_ns)
            finally:
                source.release_frame(held);held=None;pending=None;self.metrics['pending_measurements']=0
        def poll_valves(check_worker=True):
            if dispatch is None:return
            while True:
                try:kind,data=dispatch.results.get_nowait()
                except queue.Empty:break
                bean=beans[data['bean_sequence']]
                if kind=='gate_cycle':
                    bean['cycle']=data
                    self.metrics['successful_gate_cycles' if data['success'] else 'failed_gate_cycles']+=1
                else:
                    bean['receipt']=data['status']
                    bean['receipt_reason']=data.get('reason')
                    self.metrics['plans_'+data['status']]+=1
            if check_worker:dispatch.busy()

        def waiting_for_valve(bean):
            return (bean.get('sent') and 'cycle' not in bean and bean.get('receipt') not in {'rejected','withheld'}
                    and time.monotonic_ns()<bean['result_deadline'])

        def finalize(seq):
            bean=beans[seq]
            if bean.get('finalized'):return
            if shadow is not None:
                rows,attempts[seq]=shadow.finish(seq)
            else:rows=samples.pop(seq,[])
            numeric={}
            if rows:
                for name,value in rows[0].items():
                    if (name.startswith(('caml_','camr_')) or name in {'projected_area_geomean_mm2','rotational_ellipsoid_volume_proxy_mm3'}) and type(value) in (int,float):
                        numeric[name]=statistics.median(r[name] for r in rows if name in r)
            bean['finalized']=True
            unfinished.discard(seq)
            decision=bean.get('decision','unknown') if self.selective else 'pass'
            action='not_issued'
            if bean.get('cycle',{}).get('success'):action='attempted'
            elif bean.get('sent') and bean.get('receipt') not in {'rejected','withheld'}:action='unknown'
            if self.selective and decision=='selected' and action!='attempted':
                self.metrics['matches_withheld' if action=='not_issued' else 'matches_unconfirmed']+=1
                if self.select_all and action=='not_issued':
                    reason = bean.get('receipt_reason') or bean.get('receipt') or bean['reason']
                    self.withheld_reasons[reason] += 1
                    bean['reason'] = reason
            emit('bean',{'bean_sequence':seq,'ordinal':bean['ordinal'],'first_timestamp_ns':bean['first_timestamp_ns'],
                'sample_count':len(rows),'features':numeric,'decision':decision,'action':action,
                **({'decision_value':bean.get('decision_value'),'withheld_reason':bean.get('reason'),
                    'plan_receipt':bean.get('receipt'),'gate_cycle':bean.get('cycle')} if self.selective else {}),
                'decision_measurements_used':int('decision_value' in bean),'measurement_attempts':attempts[seq],
                'measurement_status':'measured' if rows else 'missing','terminal_status':bean.get('terminal','run_ended')})
            self.metrics['finalized_beans']+=1
            if pipeline_enabled and roi is not None:
                roi.retire(seq)
                timely.discard(seq)
        try:
            if pipeline_enabled and profile_measurements:
                from .runtime_timing import RuntimeTiming
                runtime_timing = RuntimeTiming(emit)
            artifact_root(self.config)
            self.root.mkdir(parents=True,exist_ok=True)
            self.audit_root.mkdir(parents=True,exist_ok=True)
            # Pinned configuration is copied into the run before opening devices.
            (self.root/'request.json').write_text(encode(self.request))
            from .provenance import tree_hashes, file_hash
            code=tree_hashes(Path(__file__).parent)
            code.update({name:file_hash(Path(__file__).parent.parent/name) for name in (
                'statistics_features.py','source.py','live_source.py','analysis.py','tracking.py','prediction.py','detection.py','calibration.py','live_clock.py')})
            if pipeline_enabled:
                native = Path(__file__).resolve().parents[4]/'BeanoFastCap/native'
                code.update({'fastcap/'+name:file_hash(native/name) for name in ('fastcap_capture.cpp','fastcap-capture')})
            emit('software',{'files':code,'opencv_version':cv2.__version__})
            emit('manifest',{'schema':'beano-machine-job/v1','request':self.request,
                'source_kind':'live' if live else 'archived_raw_replay','software':self.request.get('recipe','all_pass_through'),
                'clock':'hardware counter with refreshed host mapping' if live else 'recorded timestamps; replay timing is not live timing',
                'measurement_kernel':self.request.get('measurement_profile','beanoflight.statistics_features'),
                'volume':'unmeasured' if shadow_enabled else 'apparent rotational ellipsoid proxy, not weighed mass',
                'nominal_decision_deadline':{'lead_ms':timing_lead,'notice_ms':4},
                'diagnostic_clips':bool(clips),
                'images_exported':False,'started_at':utc()})
            if min(shutil.disk_usage(p).free for p in (self.root,self.audit_root))<2*1024**3:raise RuntimeError('Less than 2 GiB free on machine or recording storage')
            if self.selective:
                from .selection import ValveDispatch,validate
                validate(self.request)
                dispatch=ValveDispatch(self.audit_root,lambda:self.state=='running' and not self.ending.is_set() and not self.valve_inhibit.is_set()
                                       and self.controller.owned and not self.controller.error,emit,lock=self.valve_lock)
            if live:
                if self.emergency.is_set():raise RuntimeError('Immediate Stop all requested')
                shutil.copytree(pack,self.root/'calibration',dirs_exist_ok=True)
                pack=self.root/'calibration'
                nozzle_snapshot=self.root/'nozzle-map.json'
                shutil.copyfile(self.config['nozzle_map'],nozzle_snapshot)
                actual={'calibration':tree_hashes(pack),'nozzle_map_sha256':file_hash(nozzle_snapshot)}
                if self.request.get('configuration',{}).get('id')!=fingerprint(actual):
                    raise RuntimeError('Calibration changed before capture startup')
                from beanoflight.statistics_features import warm_up_lab_conversion
                warm_started=time.monotonic_ns()
                warm_up_lab_conversion()
                emit('measurement_warmup',{'conversion':'uint8 BGR to Lab',
                     'elapsed_ms':(time.monotonic_ns()-warm_started)/1e6})
                self.controller=Controller(self.config['controller_url'],self.key)
                feed=LiveFeed(self.controller,self._enable_allowed,self._end_feed,emit,reader_timing is not None)
                if self.selective and not valve_status(self.controller)['ready']:
                    raise RuntimeError('Valve board disconnected, unsynchronized or busy')
                self.controller.on_tray_sample = lambda sample: emit('tray_rms', sample)
                self.controller.on_speaker_start = lambda run_id: emit('speaker_start_acknowledged', {'run_id': run_id})
                self.controller.speaker_settings = bundle.get('vibration_speaker')
                self.controller.capture_lidar = True
                self.controller.on_lidar_change = emit
                self.controller.acquire()
                if self.emergency.is_set():raise RuntimeError('Immediate Stop all requested')
                fastcam_plan=self.request.get('fastcam')
                external=fastcam_plan and fastcam_plan['settings']['external_trigger']
                feed_settings=self.controller.feed_settings(bundle)
                self.controller.configure(feed_settings,fastcam_plan['trigger'] if external else None)
                self.controller.verify_configuration(feed_settings)
                self.manual_motors=ManualMotors(feed,feed_settings,self.motor_window,emit)
                if self.emergency.is_set():raise RuntimeError('Immediate Stop all requested')
                if self.selective:
                    if not valve_status(self.controller)['ready']:
                        raise RuntimeError('BeanoActuator must be connected, synchronized, idle and enabled for sorting; commissioning mode permits channel tests only')
                paths={c:Path('/dev/shm')/('beano-job-'+self.key+'-'+c+'.raw') for c in ('CamL','CamR')}
                producer=FastCapLiveProducer(pack,self.root/'raw',paths,duration_seconds=max_wall,frame_rate_hz=fps,
                    controller_url=self.config['controller_url'].rstrip('/')+'/api/state',test_override=True,
                    record_raw=self.request['image_mode']=='raw',event_callback=capture_event,
                    capture_timing=pipeline_enabled)
                producer.start();producer.clock_snapshot()
                source=SharedMemoryRawStereoSource(pack,paths,frame_count=math.ceil(max_wall*fps),fps=fps,
                    clock_source_timestamp_ns=producer.clock_source_timestamp_ns,clock_monotonic_ns=producer.clock_monotonic_ns,
                    producer_check=producer.check_running,crop_processing='calibrated',use_opencv_green_lut=True)
                background=source.acquire_background(15)
                homography=pack/'geometry/homography.json'
            else:
                recording=Path(self.config['recordings'][self.request['source']]['path'])
                source=MMapRawVideoSource(recording,crop_processing='calibrated');fps=source.metadata.fps
                homography=find_pinkplane_homography(recording)
                source.configure_stereo(homography,(2,8,14));background=source.build_background((2,8,14))
                if self.request['image_mode']=='raw':self.raw_bundle=str(recording)  # Existing immutable RAWs, never duplicate.
            calibration=MetricPlaneCalibration.from_pinkplane(homography,image_size_px=(source.metadata.width,source.metadata.height))
            nozzle=nozzle_snapshot if live else None
            layout=resolve_gate_layout(calibration,nozzle)
            if self.selective:
                from ..valve_channels import validate_wired_layout
                validate_wired_layout(layout)
            from beanoflight.tracking import TrackerSettings
            continuity = pipeline_enabled and self.request.get('tracking_continuity', True)
            threshold = self.request.get('detection_threshold', 18 if live else 22) if pipeline_enabled else 22
            engine=AnalysisEngine(calibration,RawGreenDetector(DetectorSettings().updated(close_kernel=3,threshold=threshold),
                retain_component_geometry=provisional or roi_enabled,collect_continuations=continuity),background,
                tracker_settings=TrackerSettings(continuity_checks=continuity),
                gate_layout=layout,positions_mapper=lambda p:calibration.pixels_to_mm(source.undistort_points(p)))
            engine.tracker.run_id=self.key
            if clips is not None:
                clips.configure(source,background,engine.detector.settings)
                clips.context_metadata['tracker_settings'] = asdict(engine.tracker_settings)
            if pipeline_enabled:
                # Keep both cameras' masks consistent with this job's tuned
                # threshold, including the isolated numerical worker copies.
                source._stereo_refinement_threshold = threshold
                source._stereo_close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3,3))
                source._measurement_detector_settings = engine.detector.settings
                source._measurement_profile_runtime = profile_measurements
                source._measurement_camr_fallback_threshold = self.request.get('camr_fallback_threshold', 10 if live and threshold > 10 else None)
                if clips is not None:
                    clips.context_metadata['camr_fallback_threshold'] = source._measurement_camr_fallback_threshold
                emit('detection_settings', {'detector':asdict(engine.detector.settings),
                    'tracker':asdict(engine.tracker_settings),'continuation_candidates':continuity,
                    'right_localizer_close_kernel':3,
                    'camr_fallback_threshold':source._measurement_camr_fallback_threshold})
                from .pipeline_measurements import PipelineMonitor
                engine_path = (Path(__file__).resolve().parents[3]/'artifacts/inference-comparison-20261229/mock-stereo-resnet18-fp16.engine'
                               if self.request.get('mock_inference') else None)
                roi = PipelineMonitor(source,engine.detector,calibration,samples,attempts,self.metrics,
                    accept_measurement,emit,timing_lead+4,profile=profile_measurements,
                    workers=self.request.get('measurement_workers',2),classifier_path=engine_path,
                    worker_backend=self.request.get('measurement_worker_backend','process'))
            elif roi_enabled:
                from .roi_measurements import ROIMonitor
                roi = ROIMonitor(source,engine.detector,calibration,samples,attempts,self.metrics,
                                 accept_measurement,emit,bundle.get('valves',{}).get('lead_ms',0)+4,
                                 profile=profile_measurements)
            elif shadow_enabled:
                shadow=ShadowMeasurements(source,engine.detector,calibration,workers,bundle['valves']['lead_ms']+4,self.metrics,emit,engine=engine if provisional else None)
            else:
                measurer=Measurements(source,background,calibration)
                measurer.profile=profile_measurements
            emit('calibration',{'homography_sha256':hashlib.sha256(Path(homography).read_bytes()).hexdigest(),
                'nozzle_layout':layout.to_dict(),'pipeline':source.pipeline_metadata,
                'settings_sha256':self.request['settings_sha256']})
            if pipeline_enabled and self.request.get('runtime_gc_freeze', live):
                from .runtime_gc import RuntimeGC
                runtime_gc = RuntimeGC(emit)
                runtime_gc.prepare()  # Warm workers ready; feeding still off.
            # The live source reserves frame zero explicitly after its empty
            # background is ready. Do this before any feeder start or resume.
            if live:source.prime()
            if live and self.request.get('fastcam'):
                self.fastcam=ScheduledCapture(CameraHTTP(self.config['controller_url'],self.controller.client_id),self.request['fastcam'],emit)
                self.fastcam.prepare()  # Feeding is still off; worker owns all camera IO.
            if live and not shadow_enabled:
                self.manual_fastcam=ManualCamera(CameraHTTP(self.config['controller_url'],self.controller.client_id),
                    lambda:self.state in {'running','paused'} and self.controller.owned,self.fastcam,emit)
            initially_paused=self.request.get('start_paused',False)
            desired='paused' if initially_paused else 'running'
            last_tick=time.monotonic();replay_origin=last_tick
            if initially_paused:
                self.state='paused';self.paused_at=last_tick
            else:
                change_feed('start',0)
            if self.controller:
                self.controller.last_progress=last_tick
                self.controller.watch_progress=True
            source_origin=source.timestamp_ns(0) if not live else 0
            self.persist()
            while index<source.metadata.frame_count:
                tick=time.monotonic();delta=tick-last_tick;last_tick=tick
                if self.state=='running' and desired=='running' and not self.valve_inhibit.is_set():self.active+=delta if live or paced else 1/fps
                if self.state=='paused':self.paused+=delta
                if self.paused>self.config.get('maximum_pause_seconds',600):raise RuntimeError('Maximum cumulative pause allowance reached')
                if time.monotonic()-self.started>max_wall:raise RuntimeError('Maximum wall duration reached, including pause allowance')
                if self.controller:
                    if self.controller.error:raise RuntimeError(self.controller.error)
                    self.controller.last_progress=tick
                while not self.commands.empty():
                    action,generation=self.commands.get_nowait()
                    if action=='stop':
                        raise RuntimeError('Immediate Stop all requested')
                    if action=='end':
                        self.state=desired='draining'
                    elif not self.ending.is_set():
                        if action=='pause' and desired=='running':
                            desired='paused'
                            change_feed('pause',generation)
                        elif action=='resume' and desired=='paused':
                            desired='running'
                            change_feed('resume',generation)
                if self.state=='running' and self.active>=self.request['duration_seconds']:
                    self.state=desired='draining'
                if self.state=='draining' and not drain_started:
                    drain_started=True
                    self._end_feed()
                    if feed:
                        drain_boundary=(index,last_right_sequence)
                        requested_ns=feed.request('drain',self.feed_generation,index,last_right_sequence)
                        drain_event('feed_stop_requested',requested_monotonic_ns=requested_ns)
                    else:drain_until=tick
                    if self.fastcam:self.fastcam.request_stop()
                    emit('state',{'state':'draining'})
                if feed:
                    for reply in feed.replies(index,last_right_sequence):
                        if reply.outcome=='failed':
                            if reply.transition=='drain':drain_event('feed_stop_failed',error=reply.error)
                            raise RuntimeError(f'Feed {reply.transition} acknowledgement failed: {reply.error}')
                        if reply.transition=='drain':
                            drain_event('feed_stop_acknowledged',acknowledged_monotonic_ns=reply.finished_ns)
                            drain_until=reply.finished_ns/1e9+2
                        elif reply.outcome=='acknowledged':
                            apply_feed(reply.transition,reply.generation,reply.finished_ns/1e9)
                collect()
                poll_valves()
                remaining=[]
                for f in image_futures:
                    if f.done():collect_image(f)
                    else:remaining.append(f)
                image_futures=remaining
                for seq in tuple(unfinished):
                    b=beans[seq]
                    if (b.get('terminal') and not b.get('finalized') and (pending is None or pending[1]!=seq)
                            and (roi is None or not roi.has_pending(seq)) and not waiting_for_valve(b)):
                        recent=recent_predictions.get(seq)
                        if recent and b.get('decision')=='selected' and not b.get('sent') and self.state=='running' and time.monotonic_ns()-recent[3]<=30_000_000:
                            continue
                        finalize(seq)
                if drain_until is not None and tick>=drain_until:
                    drain_complete=True
                    if live:
                        start_index,start_sequence=drain_boundary
                        skipped=(last_right_sequence-start_sequence-(index-start_index)
                                 if start_sequence is not None and last_right_sequence is not None else None)
                        drain_event('completed',reader_frames_during_drain=index-start_index,
                                    skipped_right_exposures=skipped)
                    break
                if self.state=='paused' and desired=='paused' and self.paused_at and tick-self.paused_at>=2:
                    with self.feed_lock:
                        self.pause_ready=(pending is None and (roi is None or not roi.pending)
                                          and not unfinished and self.commands.empty()
                                          and not self.ending.is_set())
                    if self.pause_ready:journal.flush()
                status_write_ns=0
                if tick-last_status>=1:
                    self.source_stats=source.stereo_statistics()
                    if reader_timing:write_started=time.monotonic_ns()
                    self.metrics['pending_measurements']=len(roi.pending) if roi is not None else int(pending is not None)
                    # SQLite commits can wait tens of milliseconds for the event
                    # writer. Keep them off the camera loop, ordered in its queue.
                    journal.status(self.status());last_status=tick
                    if reader_timing:status_write_ns=time.monotonic_ns()-write_started
                    artifact_root(self.config)
                    if min(shutil.disk_usage(p).free for p in (self.root,self.audit_root))<1024**3:raise RuntimeError('Machine or recording storage reserve reached')
                if not live and self.state=='paused':time.sleep(.02);continue
                if not live and paced:
                    due=replay_origin+(source.timestamp_ns(index)-source_origin)/1e9
                    if tick<due:time.sleep(min(due-tick,.02));continue
                if reader_timing:read_started=time.monotonic_ns()
                frame=source.frame(index);received_ns=time.monotonic_ns();timestamp=source.timestamp_ns(index)
                if live:last_right_sequence=getattr(frame,'right_frame_index',None)
                try:
                    if runtime_timing:
                        engine_runqueue_ns = runtime_timing.runqueue_ns()
                        engine_started_ns = time.monotonic_ns()
                        engine_cpu_ns = time.thread_time_ns()
                    analysis=engine.process(frame,index,timestamp);tracked_ns=time.monotonic_ns();self.metrics['frames_processed']+=1
                    if runtime_timing:
                        runtime_timing.processed(analysis, engine_started_ns, tracked_ns,
                            (time.thread_time_ns()-engine_cpu_ns)/1e6, self.state,
                            runtime_timing.runqueue_delta_ms(engine_runqueue_ns))
                    if continuity:
                        self.metrics['continuation_observations'] = self.metrics.get('continuation_observations',0) + len(engine.tracker.last_continuations)
                        self.metrics['ambiguous_associations'] = self.metrics.get('ambiguous_associations',0) + sum(
                            r.reason == 'ambiguous track association' for r in analysis.rejections)
                    predictions={p.bean_ref.sequence:p for p in analysis.predictions}
                    observations=[]
                    for track in analysis.tracks:
                        prediction=predictions.get(track.bean_ref.sequence)
                        observations.append({'bean_sequence':track.bean_ref.sequence,'status':track.status.value,
                            'hits':track.hits,'state_mm_and_mm_per_second':list(track.state),
                            'state_covariance':track.covariance,
                            'centroid_px':list(track.history[-1].detection.centroid_px) if track.history else None,
                            'observed_on_this_frame':bool(track.history and track.history[-1].frame_index==index),
                            'predicted_crossing_timestamp_ns':prediction.crossing_timestamp_ns if prediction else None,
                            'predicted_crossing_x_mm':prediction.x_mean_mm if prediction else None,
                            'predicted_crossing_x_std_mm':prediction.x_std_mm if prediction else None,
                            'predicted_crossing_time_std_ms':prediction.time_std_ms if prediction else None})
                    if observations:emit('observations',{'frame_index':index,'timestamp_ns':timestamp,'tracks':observations})
                    if clips is not None:
                        clips.observe(frame,timestamp,engine.detector.component_labels,analysis.detections,observations)
                    if live:
                        clock=producer.clock_snapshot();producer.drain_events()
                        source_host=clock.source_to_monotonic_ns(timestamp)
                        if pipeline_enabled:source.record_capture_timing(clock.source_to_monotonic_ns)
                        self.metrics['last_frame_age_ms']=round((time.monotonic_ns()-source_host)/1e6,3)
                    else:source_host=round((replay_origin+(timestamp-source_origin)/1e9)*1e9) if paced else time.monotonic_ns()
                    candidates=[]
                    for t in analysis.tracks:
                        seq=t.bean_ref.sequence
                        if t.status.value=='tentative' or t.hits<engine.tracker_settings.confirmation_hits:continue
                        if seq not in beans:
                            self.pause_ready=False
                            unfinished.add(seq)
                            beans[seq]={'ordinal':len(beans),'first_timestamp_ns':t.history[0].timestamp_ns}
                            self.metrics['tracked_beans']+=1;emit('tracked',{'bean_sequence':seq,'ordinal':beans[seq]['ordinal'],
                                'first_timestamp_ns':beans[seq]['first_timestamp_ns']})
                            if self.select_all:
                                bean = beans[seq]
                                bean['decision'] = 'selected'
                                bean['reason'] = 'no_prediction' if self.state == 'running' else 'feed_inactive'
                                self.metrics['matching_tracks'] += 1
                                emit('selection_decision', {'bean_sequence': seq, 'decision': 'selected',
                                     'frame_index': index, 'basis': 'confirmed_track', 'recipe': SELECT_ALL})
                        if t.status.value in {'exited','cancelled'}:beans[seq]['terminal']=t.status.value
                        if not beans[seq].get('finalized') and t.history and t.history[-1].frame_index==index and t.status.value=='confirmed':candidates.append(t)
                    if shadow is not None:
                        to_host=clock.source_to_monotonic_ns if live else lambda ns:source_host+(ns-timestamp)
                        shadow.observe(frame,analysis,predictions,beans,timestamp,source_host,received_ns,tracked_ns,to_host)
                        candidates=[]
                    if roi is not None:
                        to_host=clock.source_to_monotonic_ns if live else lambda ns:source_host+(ns-timestamp)
                        roi.observe(frame,analysis,predictions,beans,timestamp,source_host,received_ns,tracked_ns,to_host)
                        candidates=[]
                    if dispatch is not None:
                        from .selection import plan_for
                        # Start feature work on a visible track before it confirms. A
                        # tentative track alone cannot create a decision or a valve plan.
                        visible={t.bean_ref.sequence for t in analysis.tracks}
                        for seq in list(early_samples):
                            if seq in beans and seq in unfinished:
                                result,reason,completed_ns=early_samples.pop(seq)
                                pred=predictions.get(seq)
                                deadline=(clock.source_to_monotonic_ns(pred.crossing_timestamp_ns)
                                          -round((bundle['valves']['lead_ms']+4)*1e6)) if pred else None
                                accept_measurement(seq,deadline,result,reason,completed_ns)
                            elif seq not in visible:
                                del early_samples[seq]
                        collect()
                        # An exited bean can still be above the nozzle line. Retain its
                        # last calibrated prediction briefly while its measurement finishes.
                        for t in analysis.tracks:
                            seq=t.bean_ref.sequence
                            pred=predictions.get(seq)
                            if pred:
                                last_crossing=max((g.crossing_timestamp_ns for g in pred.gates if g.crossing_timestamp_ns is not None),
                                                  default=pred.crossing_timestamp_ns)
                                clear_after=clock.source_to_monotonic_ns(last_crossing)+round((bundle['valves']['lag_ms']+10)*1e6)
                                recent_predictions[seq]=(t,pred,timestamp,source_host,clear_after)
                            else:
                                recent_predictions.pop(seq,None)
                        fresh_ns=time.monotonic_ns()
                        recent_predictions={seq:item for seq,item in recent_predictions.items()
                                            if fresh_ns<=item[4]}
                        neighbours=tuple(item[1] for item in recent_predictions.values())
                        if self.state=='running' and not self.valve_inhibit.is_set():
                            now_ns=time.monotonic_ns()
                            end_ns=now_ns+round(max(0,self.request['duration_seconds']-self.active)*1e9)
                            for seq,(track,pred,observed_timestamp,observed_host,_) in recent_predictions.items():
                                if seq not in unfinished:continue
                                bean=beans[seq]
                                if bean.get('finalized') or bean.get('decision')!='selected' or bean.get('sent'):continue
                                if not -2_000_000<=now_ns-observed_host<=30_000_000:bean['reason']='stale_frame';continue
                                if dispatch.busy():bean['reason']='dispatcher_busy';continue
                                result,reason=plan_for(pred,neighbours,observed_timestamp,clock,bundle['valves'],now_ns,end_ns,recipe=self.request['recipe'])
                                bean['reason']=reason
                                if result:
                                    decision,plan=result
                                    if dispatch.submit(track,pred,decision,plan):
                                        bean.update(sent=True,result_deadline=plan.close_monotonic_ns+1_000_000_000)
                        if self.select_all:
                            candidates=[t for t in candidates if not samples[t.bean_ref.sequence]]
                        else:
                            candidates=[t for t in candidates if 'decision' not in beans[t.bean_ref.sequence]]
                        if 0<=time.monotonic_ns()-source_host<=35_000_000:
                            candidates.extend(t for t in analysis.tracks if t.status.value=='tentative' and t.history
                                              and t.history[-1].frame_index==index and t.bean_ref.sequence not in early_samples)
                        else:
                            candidates=[]
                    self.metrics['measurement_opportunities']+=len(candidates)
                    if pending is None and candidates:
                        t=min(candidates,key=lambda t:(len(samples[t.bean_ref.sequence]),attempts[t.bean_ref.sequence],t.bean_ref.sequence))
                        seq=t.bean_ref.sequence;attempts[seq]+=1;p=predictions.get(seq)
                        crossing_host=(clock.source_to_monotonic_ns(p.crossing_timestamp_ns) if live else source_host+p.crossing_timestamp_ns-timestamp) if p else None
                        deadline=crossing_host-round((bundle.get('valves',{}).get('lead_ms',0)+4)*1e6) if p else None
                        submission = {'capture_monotonic_ns':source_host,
                            'frame_ready_monotonic_ns':received_ns,
                            'tracked_monotonic_ns':tracked_ns,
                            'submitted_monotonic_ns':time.monotonic_ns()} if profile_measurements else None
                        held=frame;pending=(workers.submit(measurer.measure,frame,t.history[-1].detection.centroid_px,index,timestamp),seq,deadline,submission)
                        self.metrics['pending_measurements']=1
                        self.metrics['measurement_attempts']+=1
                        self.metrics['opportunities_skipped_busy']+=max(0,len(candidates)-1)
                    else:self.metrics['opportunities_skipped_busy']+=len(candidates)
                    if not live and not paced:collect(True)  # exhaustive replay is explicitly not a live throughput test
                finally:
                    if held is not frame:source.release_frame(frame)
                if reader_timing and last_right_sequence is not None:
                    reader_timing.record(ReaderFrame(index,last_right_sequence,timestamp,source_host,
                        read_started,received_ns,tracked_ns,time.monotonic_ns(),status_write_ns),self.state)
                index+=1;last_frame_time=tick
            self._end_feed()
            if live and drain_started and not drain_complete:
                raise RuntimeError('Camera source ended before feed stop and drain completed')
            if self.controller:
                if not drain_complete:
                    feed.request('source_end',self.feed_generation,index,last_right_sequence)
                    feed.join()
                    for reply in feed.replies(index,last_right_sequence):
                        if reply.outcome=='failed':raise RuntimeError(f'Feed {reply.transition} failed: {reply.error}')
                self.controller.watch_progress=False
            self.state='draining';journal.status(self.status());collect(True)
            if pipeline_enabled and roi is not None:roi.finish()
            if dispatch:
                until=time.monotonic()+1.2
                while any(waiting_for_valve(b) for b in beans.values()) and time.monotonic()<until:
                    poll_valves();time.sleep(.005)
                poll_valves()
            for seq in beans:finalize(seq)
            for f in image_futures:collect_image(f)
            image_futures=[]
            self.source_stats=source.stereo_statistics()
            if shadow is not None:shadow.report()
            journal.flush()
        except Exception as exc:
            self._end_feed()
            self.error=f'{type(exc).__name__}: {exc}'
            if self.controller and self.controller.owned:
                try:
                    with self.valve_lock:self.controller.api('stop')
                except Exception:pass
                stopped = self.controller.stopped_control_fault()
                if stopped:
                    kind, evidence = stopped
                    prefix = {'tray_feedback_fault': 'Tray feedback fault: ',
                              'conveyor_lidar_fault': 'LiDAR conveyor fault: '}.get(kind, '')
                    fault = prefix + evidence['fault']
                    self.error = fault if str(exc) == fault else f'{fault}. Job also reported {self.error}'
                    emit(kind, evidence)
            try:
                collect(True)
                poll_valves(check_worker=False)
                for seq in beans:finalize(seq)
            except Exception:pass
        finally:
            self._end_feed()
            if feed:
                feed.join()
                # An enable already on the wire may have finished after the first STOP.
                if self.error and self.controller.owned:
                    try:
                        with self.valve_lock:self.controller.api('stop')
                    except Exception as exc:self.error+=f'; final stop failed: {exc}'
                try:
                    for reply in feed.replies(index,last_right_sequence):
                        if reply.outcome=='failed':self.error=self.error or reply.error
                except Exception as exc:self.error=self.error or str(exc)
            if dispatch:
                try:dispatch.close()
                except Exception as exc:self.error=self.error or str(exc)
            if self.manual_fastcam:self.manual_fastcam.request_stop()
            workers.shutdown(wait=True);images.shutdown(wait=True)
            if measurer:measurer.close()
            if roi:
                try:roi.close()
                except Exception as exc:self.error=self.error or f'Measurement cleanup: {exc}'
            if producer:
                try:
                    producer.close()
                    if self.request['image_mode']=='raw' and not self.raw_bundle:raise RuntimeError('RAW recording did not finalize successfully')
                except Exception as exc:self.error=self.error or str(exc)
            if source:
                if pipeline_enabled and hasattr(source, 'capture_timing_report'):
                    try:emit('capture_timing_summary', source.capture_timing_report())
                    except Exception as exc:self.error=self.error or f'Capture timing report: {exc}'
                try:source.close()
                except Exception as exc:self.error=self.error or str(exc)
            if self.fastcam:
                try:self.fastcam.finish()
                except Exception as exc:self.error=self.error or 'FastCamUSB cleanup: '+str(exc)
            if self.manual_fastcam:
                try:self.manual_fastcam.close()
                except Exception as exc:self.error=self.error or 'Manual FastCamUSB cleanup: '+str(exc)
            if self.controller:
                try:
                    with self.valve_lock:self.controller.close()
                except Exception as exc:self.error=self.error or str(exc)
            if runtime_gc:
                try:runtime_gc.close()
                except Exception as exc:self.error=self.error or f'Runtime GC cleanup: {exc}'
            if clips is not None:
                try:
                    if live and self.controller:
                        stopped=self.controller.state()
                        if any(stopped[k]['enabled'] for k in ('triggers','strobe','conveyor','vibration_motor','speaker')):
                            raise RuntimeError('Outputs are not confirmed stopped; deferring diagnostic image writes')
                    evidence=clips.save_after_stop(self.root/'diagnostic-clips')
                    self.metrics['diagnostic_frame_pairs_saved']=evidence['frame_pairs_saved']
                    self.metrics['diagnostic_clips_saved']=evidence['clips_saved']
                    emit('diagnostic_clips_saved',evidence)
                except Exception as exc:
                    self.error=self.error or f'Diagnostic evidence save: {exc}'
            if self.emergency.is_set():self.error=self.error or 'Immediate Stop all requested'
            if runtime_timing:
                try:runtime_timing.close()
                except Exception as exc:self.error=self.error or f'Runtime timing cleanup: {exc}'
            self.state='failed' if self.error else 'completed'
            self.metrics.setdefault('measurements_used_for_decisions',0)
            self.metrics['beans_without_measurements']=self.metrics['tracked_beans']-self.metrics['beans_with_colour']
            try:
                journal.flush();self.final_sequence=self.store.append(self.key,self.state,self.status())
            except Exception as exc:self.state='failed';self.error=self.error or str(exc)
            journal.close();self.persist()
            try:(self.root/'result.json').write_text(encode(self.status()))
            except OSError as exc:
                self.state='failed';self.error=self.error or f'Cannot save recording result: {exc}'
                self.final_sequence=self.store.append(self.key,'failed',self.status());self.persist()
