"""Asynchronous full stereo diagnostics, isolated from valve decisions."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import copy
from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
import threading
import time

from beanoflight.statistics_features import extract_view_features, paired_features
from .deadline_workers import DeadlineWorkers, Task
from .decision_features import stereo_owners
from .roi_measurements import FullROIMeasurer


@dataclass(frozen=True)
class FrameInput:
    frame: object
    stereo_pair: object
    detections: tuple
    detection: object
    evidence: object
    timestamp_ns: int
    submission: dict


class MockClassifier:
    """One resident TensorRT context; outputs are discarded, timings retained."""

    def __init__(self, path, *, isolated=False):
        self.pool = ThreadPoolExecutor(1, thread_name_prefix='roi-mock-resnet')
        self.path = Path(path).resolve()
        self.isolated = isolated
        self.sha256 = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.model = None
        try:
            self.pool.submit(self._load).result()
        except Exception:
            self.close()
            raise

    def _load(self):
        if self.isolated:
            from .inference_process import ProcessInference
            self.model = ProcessInference(self.path)
        else:
            from beanoflight.tensorrt_inference import TensorRTStereoResNet18
            self.model = TensorRTStereoResNet18(self.path)
        self.model.warm_up()

    def submit(self, left, right):
        submitted = time.monotonic_ns()
        return self.pool.submit(self._infer, left, right, submitted)

    def _infer(self, left, right, submitted):
        started = time.monotonic_ns()
        result = self.model.infer((left,), (right,))
        return {'model': 'mock_stereo_resnet18', 'engine_sha256': self.sha256,
                'purpose': 'timing_only', 'submitted_monotonic_ns': submitted,
                'started_monotonic_ns': started, 'completed_monotonic_ns': time.monotonic_ns(),
                'preprocessing_ms': result.preprocessing_ms,
                'execution_ms': result.execution_ms, 'total_ms': result.total_ms}

    def close(self):
        try:
            if self.model is not None:
                self.pool.submit(self.model.close).result()
        finally:
            self.pool.shutdown(wait=True)


class SnapshotDetector:
    def component_mask_evidence(self, _detection):
        return self.evidence


class PairWorker:
    """Each worker owns stereo caches; only immutable calibration is shared."""

    def __init__(self, source, calibration, classifier=None):
        source.configure_statistics_processing()
        self.source = copy.copy(source)
        self.source._active = {}
        self.source._stereo_pairs = {}
        self.source._stereo_geometry_cache = {}
        self.source._stereo_geometry_cache_frame = -1
        self.source._stereo_failure_counts = {}
        self.source._stereo_failure_examples = []
        self.source._stereo_refinement_fallbacks = 0
        self.detector = SnapshotDetector()
        self.measurer = FullROIMeasurer(self.source, self.detector, calibration)
        self.classifier = classifier
        self.camr_fallback_threshold = getattr(source, '_measurement_camr_fallback_threshold', None)

    def _prepare(self, frame, item):
        matches, owners = stereo_owners(self.source, frame, item.detections, [item.detection], True)
        component = matches.get(id(item.detection))
        if component is None:
            return None, 'stereo_crop_unavailable'
        if owners[component.component_origin_px] > 1:
            return None, 'shared_right_component'
        return self.measurer.prepare(frame, item.detection, frame.index, item.timestamp_ns)

    def _prepare_with_fallback(self, frame, item):
        prepared, reason = self._prepare(frame, item)
        primary = self.source._stereo_refinement_threshold
        fallback = self.camr_fallback_threshold
        if reason != 'stereo_crop_unavailable' or fallback is None:
            return prepared, reason, primary, False
        settings = self.measurer.settings
        try:
            # Recheck every neighbouring left detection at the same threshold.
            # Never mix component identities from the two foreground masks.
            self.source._stereo_refinement_threshold = fallback
            self.measurer.settings = settings.updated(threshold=fallback)
            self.source._stereo_geometry_cache.clear()
            prepared, reason = self._prepare(frame, item)
            return prepared, reason, fallback, True
        finally:
            self.source._stereo_refinement_threshold = primary
            self.measurer.settings = settings
            self.source._stereo_geometry_cache.clear()

    def __call__(self, item):
        started = time.monotonic_ns()
        frame = replace(item.frame)  # Independent lazy CamR cache for each worker.
        self.source._stereo_pairs = {frame.index: item.stereo_pair}
        self.detector.evidence = item.evidence
        prepared, reason, threshold, fallback = self._prepare_with_fallback(frame, item)
        preparation_done = time.monotonic_ns()
        stages = {'stereo_preparation': (preparation_done-started)/1e6}
        result = inference = None
        if prepared is not None:
            left, right, distance, row, _ = prepared
            row['stereo_foreground_threshold'] = threshold
            row['stereo_low_contrast_recovery'] = fallback
            def image(region, side):
                at = time.monotonic_ns()
                value = region.materialize()
                stages['calibrated_crop_'+side] = (time.monotonic_ns()-at)/1e6
                return value
            pending_image = self.measurer.right_worker.submit(image, right, 'right')
            try:
                li = image(left, 'left')
            finally:
                ri = pending_image.result()
            # Classify as soon as both calibrated images exist, concurrently with
            # numerical features. The random model's logits never leave this path.
            pending_inference = self.classifier.submit(li, ri) if self.classifier else None
            def features(im, region, area_scale, side):
                at = time.monotonic_ns()
                scale = area_scale(region.centre)
                stages['metric_scale_'+side] = (time.monotonic_ns()-at)/1e6
                at = time.monotonic_ns()
                value = extract_view_features(im, region.mask, area_scale_mm2_per_px=scale).values
                stages['features_'+side] = (time.monotonic_ns()-at)/1e6
                return value
            pending_right = self.measurer.right_worker.submit(features, ri, right, self.measurer.right_area_scale, 'right')
            try:
                lf = features(li, left, self.measurer.left_area_scale, 'left')
                rf = pending_right.result()
                row.update({'caml_'+k:v for k,v in lf.items()})
                row.update({'camr_'+k:v for k,v in rf.items()})
                row.update(paired_features(lf, rf, distance))
                row['numerical_completed_monotonic_ns'] = time.monotonic_ns()
                result = (row, None, None)
            except ValueError:
                reason = 'invalid_or_clipped_silhouette'
            finally:
                try:
                    pending_right.result()
                except ValueError:
                    pass
                if pending_inference is not None:
                    inference = pending_inference.result()
            if result is not None:
                row['measurement_ms'] = (time.monotonic_ns()-started)/1e6
                row['mock_classification_complete'] = inference is not None
        timing = {'started_monotonic_ns': started, 'completed_monotonic_ns': time.monotonic_ns(),
                  'stages_ms': stages, 'reason': reason, 'frame_index': frame.index,
                  'camr_fallback_attempted': fallback,
                  'camr_fallback_recovered': fallback and result is not None}
        return result, reason, timing, inference

    def close(self):
        self.measurer.close()


class PipelineMonitor:
    """Bounded snapshots, deadline scheduling and immediate synchronized delivery."""

    def __init__(self, source, detector, calibration, samples, attempts, metrics,
                 accept, emit, guard_ms, *, profile=False, capacity=8, workers=2,
                 classifier_path=None, worker_backend='process'):
        self.source, self.detector = source, detector
        self.samples, self.attempts, self.metrics = samples, attempts, metrics
        self.accept, self.emit, self.profile = accept, emit, profile
        self.guard_ns, self.capacity = round(guard_ms*1e6), capacity
        self.condition = threading.Condition(threading.RLock())
        self.jobs = set()
        self.early, self.frames = defaultdict(list), defaultdict(set)
        self.confirmed, self.active = set(), set()
        self.deadlines, self.observed, self.third_ready = {}, defaultdict(set), {}
        self.ready_reported = set()
        self.error = None
        self.classifier = (MockClassifier(classifier_path,isolated=worker_backend=='process')
                           if classifier_path else None)
        self.pair_workers = []
        try:
            worker_type = PairWorker
            if worker_backend == 'process':
                from .feature_process import ProcessPairWorker
                worker_type = ProcessPairWorker
            for _ in range(workers):
                self.pair_workers.append(worker_type(source, calibration, self.classifier))
            self.pool = DeadlineWorkers([lambda w=w:w for w in self.pair_workers], self._complete, capacity=capacity)
        except Exception:
            for worker in self.pair_workers:
                worker.close()
            if self.classifier:
                self.classifier.close()
            raise

    @property
    def pending(self):
        with self.condition:
            return tuple(self.jobs)

    def has_pending(self, seq):
        with self.condition:
            return any(key[0] == seq for key in self.jobs)

    def _record_retention(self):
        retained = len(self.observed)
        self.metrics['pipeline_retained_tracks'] = retained
        self.metrics['pipeline_retained_tracks_peak'] = max(
            self.metrics['pipeline_retained_tracks_peak'], retained)

    def _retire(self, seq):
        # Caller owns the condition and has accounted for every worker result.
        retained = seq in self.observed or seq in self.confirmed
        for mapping in (self.early, self.frames, self.deadlines, self.observed,
                        self.third_ready, self.samples, self.attempts):
            mapping.pop(seq, None)
        for values in (self.confirmed, self.active, self.ready_reported):
            values.discard(seq)
        self.metrics['pipeline_retired_tracks'] += int(retained)
        self._record_retention()

    def retire(self, seq):
        """Forget working state after the runner has queued the final bean row."""
        with self.condition:
            if any(key[0] == seq for key in self.jobs):
                raise RuntimeError('Cannot retire a bean with pending measurements')
            self._retire(seq)

    def _retire_unconfirmed(self, seq):
        for result in self.early.get(seq, ()):
            self.emit('unconfirmed_measurement', dict(result[0], bean_sequence=seq,
                      completed_monotonic_ns=time.monotonic_ns()))
        self._retire(seq)

    def _check(self):
        if self.error is not None:
            raise RuntimeError(f'Stereo pipeline worker failed: {type(self.error).__name__}: {self.error}') from self.error
        if self.pool.error is not None:
            raise RuntimeError('Stereo deadline worker failed') from self.pool.error

    def collect(self, wait=False):
        with self.condition:
            self._check()
            while wait and self.jobs:
                self.condition.wait(.05)
                self._check()

    def _deliver(self, seq, result, reason):
        at = time.monotonic_ns()
        self.accept(seq, self.deadlines.get(seq), result, reason, at)
        self._assess(seq)

    def _assess(self, seq):
        if (seq in self.ready_reported or seq not in self.confirmed
                or seq not in self.third_ready or len(self.samples[seq]) < 2
                or seq not in self.deadlines):
            return
        self.ready_reported.add(seq)
        at, deadline = time.monotonic_ns(), self.deadlines[seq]
        self.metrics['beans_pipeline_ready'] += 1
        self.metrics['beans_pipeline_ready_on_time'] += int(at <= deadline)
        self.emit('pipeline_ready', {'bean_sequence': seq, 'ready_monotonic_ns': at,
            'nominal_decision_deadline_monotonic_ns': deadline,
            'available_before_deadline': at <= deadline,
            'three_observations_ready_monotonic_ns': self.third_ready[seq],
            'measurement_frames': [r['frame_index'] for r in self.samples[seq]],
            'mock_classification_complete': self.classifier is not None,
            'valve_plan_issued': False})

    def _complete(self, task, value, error, worker_started):
        with self.condition:
            try:
                if error is not None:
                    raise error
                result, reason, timing, inference = value
                self.metrics['camr_low_contrast_attempts'] += int(timing.get('camr_fallback_attempted', False))
                self.metrics['camr_low_contrast_recoveries'] += int(timing.get('camr_fallback_recovered', False))
                seq = task.key[0]
                at = time.monotonic_ns()
                if self.profile:
                    self.emit('measurement_profile', dict(timing, **task.payload.submission,
                        bean_sequence=seq, worker_started_monotonic_ns=worker_started,
                        collected_monotonic_ns=at,
                        nominal_decision_deadline_monotonic_ns=self.deadlines.get(seq)))
                if inference is not None:
                    self.emit('inference_profile', dict(inference, bean_sequence=seq, frame_index=task.key[1]))
                    self.metrics['mock_inference_pairs'] += 1
                if result is None or seq in self.confirmed:
                    self._deliver(seq, result, reason)
                elif seq in self.active:
                    self.early[seq].append(result)
                else:
                    self.emit('unconfirmed_measurement', dict(result[0], bean_sequence=seq,
                              completed_monotonic_ns=at))
            except Exception as exc:
                self.error = exc
            finally:
                self.jobs.discard(task.key)
                seq = task.key[0]
                if (seq not in self.active and seq not in self.confirmed
                        and not any(key[0] == seq for key in self.jobs)):
                    try:
                        self._retire_unconfirmed(seq)
                    except Exception as exc:
                        self.error = exc
                self.metrics['pending_measurements'] = len(self.jobs)
                self.condition.notify_all()

    def observe(self, frame, analysis, predictions, beans, timestamp, capture_ns,
                ready_ns, tracked_ns, to_host):
        with self.condition:
            self._check()
            tracks = [t for t in analysis.tracks
                      if not beans.get(t.bean_ref.sequence, {}).get('finalized')]
            self.active = {t.bean_ref.sequence for t in tracks
                           if t.status.value in {'tentative','confirmed'}}
            # The runner retains historical bean rows for its audit/lifecycle.
            # Only tracks in this frame can newly confirm; late worker results
            # keep their prior confirmation until explicit finalization.
            self.confirmed.update(t.bean_ref.sequence for t in tracks if t.bean_ref.sequence in beans)
            for seq, prediction in predictions.items():
                if seq in self.active or seq in self.confirmed:
                    self.deadlines[seq] = to_host(prediction.crossing_timestamp_ns)-self.guard_ns
            self.pool.reprioritize(self.deadlines)
            for track in tracks:
                seq = track.bean_ref.sequence
                if track.history and track.history[-1].frame_index == frame.index:
                    self.observed[seq].add(frame.index)
                    if len(self.observed[seq]) >= 3 and seq not in self.third_ready:
                        self.third_ready[seq] = tracked_ns
                if seq in self.confirmed:
                    for result in self.early.pop(seq, []):
                        self._deliver(seq, result, None)
                    self._assess(seq)
            counts = Counter(key[0] for key in self.jobs)
            known = self.observed.keys() | self.frames.keys() | self.early.keys() | self.deadlines.keys()
            for seq in known-self.active-self.confirmed-counts.keys():
                self._retire_unconfirmed(seq)
            self._record_retention()
            candidates = [t for t in tracks if
                t.bean_ref.sequence in self.active
                and t.history and t.history[-1].frame_index == frame.index
                and frame.index not in self.frames[t.bean_ref.sequence]
                and len(self.samples[t.bean_ref.sequence])+len(self.early[t.bean_ref.sequence])+counts[t.bean_ref.sequence] < 2]
            candidates.sort(key=lambda t: (self.deadlines.get(t.bean_ref.sequence, float('inf')),
                                          len(self.samples[t.bean_ref.sequence]), t.bean_ref.sequence))
            self.metrics['measurement_opportunities'] += len(candidates)
            selected = candidates[:max(0,self.capacity-len(self.jobs))]
            self.metrics['opportunities_skipped_busy'] += len(candidates)-len(selected)
            for track in selected:
                seq = track.bean_ref.sequence
                self.jobs.add((seq, frame.index))
                self.frames[seq].add(frame.index)
        if not selected:
            return
        # No right-view localization, calibration or features on the reader.
        # Live snapshots retain immutable bytes; mmap replay copies its buffers.
        try:
            snapshot = frame.detached()
            pair = self.source._stereo_pairs.get(frame.index)
            self._submit_selected(frame, snapshot, pair, selected, analysis, timestamp,
                                  capture_ns, ready_ns, tracked_ns)
        except Exception as exc:
            with self.condition:
                self.error = exc
                self.condition.notify_all()
            raise

    def _submit_selected(self, frame, snapshot, pair, selected, analysis, timestamp,
                         capture_ns, ready_ns, tracked_ns):
        for track in selected:
            seq, detection = track.bean_ref.sequence, track.history[-1].detection
            evidence = self.detector.component_mask_evidence(detection)
            submitted = time.monotonic_ns()
            submission = {'capture_monotonic_ns': capture_ns, 'frame_ready_monotonic_ns': ready_ns,
                          'tracked_monotonic_ns': tracked_ns, 'submitted_monotonic_ns': submitted}
            item = FrameInput(snapshot, pair, tuple(analysis.detections), detection, evidence, timestamp, submission)
            task = Task((seq,frame.index), item, submitted, self.deadlines.get(seq))
            with self.condition:
                if self.pool.submit(task):
                    self.attempts[seq] += 1
                    self.metrics['measurement_attempts'] += 1
                    self.metrics['roi_queue_peak'] = max(self.metrics['roi_queue_peak'], len(self.jobs))
                else:
                    self.jobs.discard(task.key)
                    self.frames[seq].discard(frame.index)
                    self.metrics['opportunities_skipped_busy'] += 1
                self.metrics['pending_measurements'] = len(self.jobs)

    def finish(self):
        self.collect(True)
        with self.condition:
            known = self.observed.keys() | self.frames.keys() | self.early.keys() | self.deadlines.keys()
            for seq in known-self.confirmed:
                self._retire_unconfirmed(seq)

    def close(self):
        self.pool.close()
        with self.condition:
            self.jobs.clear()
            # Results belong to the runner until finalization; close only this
            # monitor's metadata, including exception paths.
            for mapping in (self.early, self.frames, self.deadlines, self.observed, self.third_ready):
                mapping.clear()
            for values in (self.confirmed, self.active, self.ready_reported):
                values.clear()
            self._record_retention()
            self.metrics['pending_measurements'] = 0
        if self.classifier:
            self.classifier.close()
