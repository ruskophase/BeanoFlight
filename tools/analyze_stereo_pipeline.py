"""Summarize complete stereo readiness separately from per-pair measurement rate."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np


def distribution(values):
    if not values:
        return None
    values = np.asarray(values, dtype=float)
    return dict(zip(('count','mean','p50','p95','p99','max'),
                    (len(values),float(values.mean()),*map(float,np.percentile(values,[50,95,99])),
                     float(values.max()))))


def analyze(events, status):
    confirmed = set()
    measurements = defaultdict(list)
    observations = defaultdict(list)
    readiness = {}
    inference = []
    stages = defaultdict(list)
    failed_attempts = Counter()
    capture = None
    first_timestamp = None
    feed_bins = Counter()
    for event in events:
        kind, row = event['kind'], event['data']
        if kind == 'bean':
            confirmed.add(row['bean_sequence'])
        elif kind == 'measurement':
            measurements[row['bean_sequence']].append(row)
        elif kind == 'pipeline_ready':
            readiness[row['bean_sequence']] = row
        elif kind == 'inference_profile':
            assert row['purpose'] == 'timing_only'
            inference.append(row)
        elif kind == 'capture_timing_summary':
            capture = row
        elif kind == 'measurement_profile':
            for name,value in row['stages_ms'].items():
                stages[name].append(value)
            for name,start,end in (
                ('capture_to_result','capture_monotonic_ns','collected_monotonic_ns'),
                ('tracking','frame_ready_monotonic_ns','tracked_monotonic_ns'),
                ('queue_and_transfer','submitted_monotonic_ns','started_monotonic_ns'),
                ('result_delivery','completed_monotonic_ns','collected_monotonic_ns')):
                stages[name].append((row[end]-row[start])/1e6)
            if row['reason'] is not None:
                failed_attempts[row['reason']] += 1
        elif kind == 'observations':
            if first_timestamp is None:first_timestamp=row['timestamp_ns']
            for track in row['tracks']:
                if track['observed_on_this_frame']:
                    seq = track['bean_sequence']
                    if not observations[seq]:
                        feed_bins[int((row['timestamp_ns']-first_timestamp)//10_000_000_000)] += 1
                    observations[seq].append(dict(track,frame_index=row['frame_index'],
                                                   timestamp_ns=row['timestamp_ns']))
    all_rows = [row for seq in confirmed for row in measurements[seq]]
    assert len(all_rows) == status['metrics']['measurements']
    assert len(confirmed) == status['metrics']['tracked_beans']
    for seq in confirmed:
        assert len({row['frame_index'] for row in measurements[seq]}) == len(measurements[seq]) <= 2
    two = {seq for seq in confirmed if len(measurements[seq]) == 2}
    three = {seq for seq in confirmed if len({r['frame_index'] for r in observations[seq]}) >= 3}
    timely = Counter({seq:sum(row['available_before_deadline'] for row in measurements[seq])
                      for seq in confirmed})
    ready = confirmed & readiness.keys()
    on_time = {seq for seq in ready if readiness[seq]['available_before_deadline']}
    assert len(ready) == status['metrics'].get('beans_pipeline_ready',0)
    assert len(on_time) == status['metrics'].get('beans_pipeline_ready_on_time',0)
    insufficient = confirmed-two
    missing_third = confirmed-three
    late = ready-on_time
    def count(sequences):
        return {'count':len(sequences),'percent':100*len(sequences)/len(confirmed) if confirmed else None}
    return {
        'job_id':status['id'],'state':status['state'],'error':status.get('error'),
        'requested_seconds':status['duration_seconds'],'active_seconds':status['active_seconds'],
        'request':{k:status['request'].get(k) for k in (
            'measurement_profile','measurement_workers','measurement_worker_backend',
            'measurement_valve_lead_ms','mock_inference','image_mode',
            'diagnostic_clips','speaker_settings','detection_threshold','tracking_continuity',
            'camr_fallback_threshold','runtime_gc_freeze','mock_inference_batching','pipeline_cpu_partition','measurement_worker_nice')},
        'confirmed_tracks':len(confirmed),'measurement_pairs':len(all_rows),
        'at_least_one_full_pair':count({s for s in confirmed if measurements[s]}),
        'two_full_pairs':count(two),'three_observed_positions':count(three),
        'one_pair_before_deadline':count({s for s in confirmed if timely[s]>=1}),
        'two_pairs_before_deadline':count({s for s in confirmed if timely[s]>=2}),
        'two_pairs_plus_three_positions':count(ready),
        'two_pairs_plus_three_positions_before_deadline':count(on_time),
        'readiness_failures':{
            'fewer_than_two_full_pairs':sorted(insufficient),
            'fewer_than_three_positions':sorted(missing_third),
            'both_requirements_missing':sorted(insufficient & missing_third),
            'complete_but_late':sorted(late)},
        'short_tracks':[{'bean_sequence':s,'observations':observations[s]}
                        for s in sorted(missing_third)],
        'measurement_ms':distribution([row['measurement_ms'] for row in all_rows]),
        'stages_ms':{k:distribution(v) for k,v in stages.items()},
        'inference_pairs':len(inference),
        'inference_batch_sizes_by_pair':dict(Counter(r.get('batch_size',1) for r in inference)),
        'inference_ms':{k:distribution([row[k] for row in inference])
                        for k in ('preprocessing_ms','execution_ms','total_ms')},
        'inference_queue_ms':distribution([(r['started_monotonic_ns']-r['submitted_monotonic_ns'])/1e6
                                          for r in inference]),
        'readiness_margin_ms':distribution([(r['nominal_decision_deadline_monotonic_ns']-r['ready_monotonic_ns'])/1e6
                                            for s,r in readiness.items() if s in confirmed]),
        'failed_attempts':dict(failed_attempts),'capture_stages_ms':capture,
        'source_statistics':status.get('source_statistics'),
        'new_tracks_per_10_seconds_from_first_observation':dict(sorted(feed_bins.items())),
        'notes':[
            'Denominator is confirmed tracks; no independent ground truth counts every physical bean.',
            'Readiness requires two distinct full stereo measurements and at least three observed positions.',
            'With mock_inference enabled, both pairs also completed timing-only mock classification.',
            'The nominal deadline reserves valve lead plus 4 ms command notice; no valve plans were issued.',
            'Capture-to-result and queue distributions include failed attempts; measurement_ms uses accepted pairs.',
            'Timing-only inference counts can include discarded tentative or invalid numerical observations.',
            'For batched inference, each pair reports the duration of its whole batch; these durations must not be summed as GPU time.',
            'Short-track records help distinguish missed exposures from late detection or field-of-view limits.']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events',type=Path,required=True)
    parser.add_argument('--status',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    with args.events.open() as stream:
        report=analyze((json.loads(line) for line in stream),json.loads(args.status.read_text()))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print(json.dumps({k:report[k] for k in (
        'job_id','confirmed_tracks','two_full_pairs','three_observed_positions',
        'two_pairs_before_deadline','two_pairs_plus_three_positions_before_deadline',
        'inference_ms')},indent=2))


if __name__ == '__main__':
    main()
