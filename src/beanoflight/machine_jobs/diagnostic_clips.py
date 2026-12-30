"""Bounded, opt-in RAW evidence; image files are written only after outputs stop."""

from collections import Counter, deque
from dataclasses import dataclass
import json
from pathlib import Path
import queue
import random
import time

import numpy as np


@dataclass
class EvidenceFrame:
    metadata: dict
    arrays: dict
    bytes: int


def retained(array, *, mapping=None, copy_writable=False):
    """Live bytes stay owned after frame release; mmap replay must be detached."""
    value = array.copy() if mapping is not None or (copy_writable and array.flags.writeable) else array.view()
    value.setflags(write=False)
    owner = value
    while isinstance(getattr(owner, 'base', None), np.ndarray):owner = owner.base
    base = getattr(owner, 'base', None)
    charged = max(value.nbytes, len(base) if isinstance(base, (bytes, bytearray)) else owner.nbytes)
    return value, charged


class DiagnosticClips:
    """Reader-owned frame store; worker callbacks only enqueue small events.

    The masks and green planes supplied by the detector are newly allocated for
    every frame and never reused. RAWs are immutable live bytes or copied replay
    mappings. Retained arrays cannot observe a later frame overwriting a buffer.
    """

    def __init__(self, duration_seconds, seed, *, max_bytes=768*1024**2,
                 ring_frames=24, max_clips=24):
        self.max_bytes, self.ring_frames, self.max_clips = max_bytes, ring_frames, max_clips
        self.events = queue.Queue(128)
        self.records, self.selected, self.clips, self.spans = {}, set(), [], {}
        self.resident_bytes = self.peak_bytes = self.frame_bytes = 0
        self.current = -1
        self.counts, self.skipped, self.last_category_frame = Counter(), Counter(), {}
        self.overhead_ns = []
        self.initial_timestamp = None
        rng = random.Random(seed)
        self.sample_offsets = deque(
            int((begin+rng.uniform(3,12))*1e9) for begin in range(0,int(duration_seconds),20)
            if begin+15 < duration_seconds)
        self.sample_offsets_initial = list(self.sample_offsets)
        self.context, self.context_metadata = {}, {}

    def configure(self, source, background, detector_settings):
        self.context = {'caml_background':background,
                        'camr_background':source.right_background_gray(),
                        'camr_fallback_background':source.right_background_gray(dual_green=True),
                        'caml_stored_lut':source._stored_detection_lut,
                        'camr_stored_lut':source._right_stored_detection_lut}
        from dataclasses import asdict
        self.context_metadata = {'detector_settings':asdict(detector_settings),
                                 'native_size_px':[source.metadata.width,source.metadata.height]}

    def event(self, kind, data):
        if kind == 'pipeline_ready':
            if data['available_before_deadline']:return
            value = ('late',data['bean_sequence'],{'late_ms':
                (data['ready_monotonic_ns']-data['nominal_decision_deadline_monotonic_ns'])/1e6})
        elif kind == 'bean':
            value = ('final',data['bean_sequence'],{'sample_count':data['sample_count']})
        elif kind == 'reader_sequence_gap':
            value = ('capture_gap',None,{'first':data['previous']['index']-1,
                'last':data['current']['index']+2,
                'skipped_right_exposures':data['skipped_right_exposures']})
        elif kind == 'measurement' and data.get('stereo_low_contrast_recovery'):
            value = ('camr_recovery',data['bean_sequence'],{
                'first':data['frame_index']-1,'last':data['frame_index']+2,
                'measurement_frame_index':data['frame_index'],
                'foreground_threshold':data['stereo_foreground_threshold']})
        else:return
        try:self.events.put_nowait(value)
        except queue.Full:self.skipped['event_queue_full'] += 1

    def _drain(self):
        while True:
            try:kind,seq,detail = self.events.get_nowait()
            except queue.Empty:return
            span = self.spans.get(seq)
            if kind == 'final':
                if span is None:continue
                if detail['sample_count'] >= 2 and span['count'] >= 3:continue
                kind = 'incomplete'
                detail['observed_positions'] = span['count']
            if kind in ('capture_gap','camr_recovery'):
                start,end = detail['first'],detail['last']
            elif span:
                start,end = span['first']-1,span['last']+2
            else:
                self.skipped['missing_track_span'] += 1
                continue
            self._request(kind,seq,start,end,detail)

    def _request(self, kind, seq, start, end, detail):
        limits = {'late':6,'incomplete':6,'capture_gap':3,'sample':3,'camr_recovery':3}
        if len(self.clips) >= self.max_clips or self.counts[kind] >= limits[kind]:
            self.skipped['category_or_clip_limit:'+kind] += 1
            return
        if kind != 'sample' and self.current-self.last_category_frame.get(kind,-10000) < 120:
            self.skipped['sample_spacing:'+kind] += 1
            return
        start=max(0,start);end=min(end,start+11)
        indices=set(range(start,end+1))
        reserve = 6*len(self.sample_offsets) if kind != 'sample' else 0
        capacity = max(0,self.max_bytes//max(1,self.frame_bytes)-self.ring_frames-1)
        if len(self.selected|indices)+reserve > capacity:
            self.skipped['memory_budget:'+kind] += 1
            return
        if not any(i in self.records for i in indices if i <= self.current):
            self.skipped['history_unavailable:'+kind] += 1
            return
        self.selected.update(indices)
        self.clips.append({'id':len(self.clips)+1,'kind':kind,'bean_sequence':seq,
                           'requested_frame_indices':sorted(indices),'details':detail,
                           'requested_at_reader_frame':self.current})
        self.counts[kind] += 1
        self.last_category_frame[kind] = self.current

    def observe(self, frame, timestamp_ns, labels, detections, observations):
        started = time.monotonic_ns()
        self.current = frame.index
        self._drain()
        for i in list(self.records):
            if i <= self.current-self.ring_frames and i not in self.selected:
                self.resident_bytes -= self.records.pop(i).bytes
        arrays, charged = {}, 0
        for name,value,mapping,copy_writable in (
            ('caml_raw',frame.mosaic,frame._mapping,True),
            ('camr_raw',frame.right_mosaic,frame._right_mapping,True),
            ('caml_green',frame.detection_gray,None,False),
            ('caml_labels',labels,None,False)):
            array,size = retained(value,mapping=mapping,copy_writable=copy_writable)
            arrays[name] = array;charged += size
        self.frame_bytes = max(self.frame_bytes,charged)
        if self.resident_bytes+charged <= self.max_bytes:
            metadata = {'frame_index':frame.index,'timestamp_ns':timestamp_ns,
                'right_frame_sequence':frame.right_frame_index,
                'right_timestamp_ns':frame.right_timestamp_ns,
                'caml_source_path':str(frame.path),'camr_source_path':str(frame.right_path),
                'detections':[{'centroid_px':list(d.centroid_px),'bbox_px':list(d.bbox_px),
                               'area_px':d.area_px} for d in detections],
                'tracks':observations}
            self.records[frame.index] = EvidenceFrame(metadata,arrays,charged)
            self.resident_bytes += charged
            self.peak_bytes = max(self.peak_bytes,self.resident_bytes)
        else:self.skipped['frame_memory_budget'] += 1
        for track in observations:
            if not track['observed_on_this_frame']:continue
            seq = track['bean_sequence']
            span = self.spans.setdefault(seq,{'first':frame.index,'last':frame.index,'count':0})
            span['last']=frame.index;span['count'] += 1
        if self.initial_timestamp is None:self.initial_timestamp=timestamp_ns
        if self.sample_offsets and timestamp_ns-self.initial_timestamp >= self.sample_offsets[0]:
            self.sample_offsets.popleft()
            self._request('sample',None,frame.index-2,frame.index+3,{})
        self.overhead_ns.append(time.monotonic_ns()-started)

    def save_after_stop(self, destination):
        """Called by Runner only after producer and controller have closed."""
        self._drain()
        destination=Path(destination);destination.mkdir(parents=True,exist_ok=True)
        frames=[];bytes_written=0
        for index in sorted(self.selected & self.records.keys()):
            frame=self.records[index]
            name=f'{index:08d}.npz'
            path=destination/name
            np.savez(path,**frame.arrays)
            bytes_written += path.stat().st_size
            frames.append(dict(frame.metadata,path=name))
        if self.context:
            np.savez(destination/'context.npz',**self.context)
        for clip in self.clips:
            clip['saved_frame_indices']=[i for i in clip['requested_frame_indices'] if i in self.records]
            clip['complete']=clip['saved_frame_indices']==clip['requested_frame_indices']
        overhead=np.asarray(self.overhead_ns,dtype=float)/1e6
        manifest={'schema':'beano-diagnostic-clips/v1','context':self.context_metadata,
            'memory_limit_bytes':self.max_bytes,'peak_retained_bytes':self.peak_bytes,
            'random_sample_offsets_ns':self.sample_offsets_initial,'selection_counts':dict(self.counts),
            'skipped':dict(self.skipped),'clips':self.clips,'frames':frames,
            'frame_bytes_written':bytes_written,'saved_after_outputs_stopped':True,
            'capture_overhead_ms':({'mean':float(overhead.mean()),
                'p95':float(np.percentile(overhead,95)),'p99':float(np.percentile(overhead,99)),
                'max':float(overhead.max())} if len(overhead) else None),
            'notes':['Selected diagnostic RAW pairs, not a continuous recording or statistics bundle.',
                     'Frames unavailable to the live reader cannot be recovered by this buffer.',
                     'Clips are sampled and bounded; every numerical failure remains in the job journal.',
                     'CamL labels are the complete pre-filter segmentation; accepted detections and track assignments are separate.',
                     'Only CamL segmentation was performed in the reader; CamR RAWs and background allow offline inspection.']}
        (destination/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        result={k:manifest[k] for k in ('schema','peak_retained_bytes','memory_limit_bytes',
                'selection_counts','skipped','frame_bytes_written','capture_overhead_ms')}
        result.update(frame_pairs_saved=len(frames),clips_saved=len(self.clips))
        self.records.clear();self.context.clear();self.resident_bytes=0
        return result
