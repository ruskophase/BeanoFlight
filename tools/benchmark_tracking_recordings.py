"""Compare baseline and guarded continuity on complete archived RAW recordings."""

import argparse
from collections import Counter
from dataclasses import asdict
import gzip
import json
from pathlib import Path
import time

import cv2
import numpy as np

from beanoflight.analysis import AnalysisEngine
from beanoflight.calibration import MetricPlaneCalibration, find_pinkplane_homography
from beanoflight.detection import DetectorSettings, RawGreenDetector
from beanoflight.source import MMapRawVideoSource
from beanoflight.tracking import TrackerSettings


def observation_key(observation):
    return (observation.frame_index, *[round(v, 3) for v in observation.detection.centroid_px])


class InspectableDetector(RawGreenDetector):
    def detect(self, *args, **kwargs):
        self.last_result = super().detect(*args, **kwargs)
        return self.last_result


def replay(recording, max_frames=None, trace_directory=None):
    source = MMapRawVideoSource(recording, crop_processing='calibrated')
    homography = find_pinkplane_homography(recording)
    source.configure_stereo(homography, (2, 8, 14))
    background = source.build_background((2, 8, 14))
    calibration = MetricPlaneCalibration.from_pinkplane(homography,
        image_size_px=(source.metadata.width, source.metadata.height))
    engines = [AnalysisEngine(calibration, InspectableDetector(DetectorSettings(), collect_continuations=guarded),
                    background, tracker_settings=TrackerSettings(continuity_checks=guarded),
                    positions_mapper=lambda points: calibration.pixels_to_mm(source.undistort_points(points)))
               for guarded in (False, True)]
    tracks = [{}, {}]
    timings = [[], []]
    counts = [Counter(), Counter()]
    total = min(source.metadata.frame_count, max_frames or source.metadata.frame_count)
    started = time.monotonic()
    trace = None
    if trace_directory is not None:
        trace_directory.mkdir(parents=True, exist_ok=True)
        trace = gzip.open(trace_directory/(recording.name+'.jsonl.gz'), 'wt', compresslevel=1)
        trace.write(json.dumps(dict(top_y_mm=calibration.top_y_mm, bottom_y_mm=calibration.bottom_y_mm,
                                    image_width_px=source.metadata.width, recording=str(recording)))+'\n')
    try:
        for index in range(total):
            frame = source.frame(index)
            try:
                # Alternate order to reduce systematic cache-warming advantage.
                for variant in (0, 1) if index % 2 == 0 else (1, 0):
                    engine = engines[variant]
                    analysis = engine.process(frame, index, source.timestamp_ns(index))
                    timings[variant].append(analysis.processing_ms)
                    counts[variant]['continuations'] += len(engine.tracker.last_continuations)
                    counts[variant].update('rejected:' + r.reason for r in analysis.rejections)
                    for track in analysis.tracks:
                        tracks[variant][track.bean_ref.sequence] = track
                if trace is not None:
                    result = engines[1].detector.last_result
                    row = dict(frame=index, timestamp_ns=source.timestamp_ns(index))
                    for key, detections in [('births', result.detections), ('continuations', result.continuations)]:
                        positions = calibration.pixels_to_mm(source.undistort_points(tuple(d.centroid_px for d in detections)))
                        row[key] = [dict(detection=asdict(d), position_mm=p) for d,p in zip(detections,positions)]
                    trace.write(json.dumps(row)+'\n')
            finally:
                source.release_frame(frame)
            if (index+1) % 3000 == 0:
                print(json.dumps(dict(recording=str(recording), frames=index+1, total=total,
                                      elapsed_s=round(time.monotonic()-started, 1))), flush=True)
    finally:
        source.close()
        if trace is not None:
            trace.close()
    owners = {observation_key(o): seq for seq, t in tracks[1].items() for o in t.history}
    retained = 0
    reduced = []
    for seq, original in tracks[0].items():
        if original.hits < 3:
            continue
        matches = Counter(owners[observation_key(o)] for o in original.history if observation_key(o) in owners)
        if matches and max(matches.values()) >= 3:
            retained += 1
        else:
            reduced.append(dict(original_id=seq, observations=[dict(frame=o.frame_index,
                centroid_px=o.detection.centroid_px, position_mm=o.position_mm) for o in original.history],
                matches=dict(matches)))
    variants = []
    for variant in (0, 1):
        values = timings[variant]
        variants.append(dict(guarded=bool(variant), frames=total, tracks=len(tracks[variant]),
            confirmed=sum(t.hits >= 2 for t in tracks[variant].values()),
            three_positions=sum(t.hits >= 3 for t in tracks[variant].values()), counts=dict(counts[variant]),
            processing_ms=dict(mean=float(np.mean(values)), p95=float(np.percentile(values, 95)),
                               p99=float(np.percentile(values, 99)))))
    return dict(recording=str(recording), threshold=22, variants=variants,
                baseline_three_position_tracks_retained=retained, reduced= reduced,
                notes=['Original threshold retained for recordings made under the older lighting.',
                       'Baseline associations are not independent physical-bean ground truth.',
                       'Three positions means measured observations, not Kalman predictions.',
                       'Offline processing time does not predict live end-to-end deadlines.'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recordings', nargs='+', type=Path)
    parser.add_argument('--max-frames', type=int)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--station-root', type=Path)
    parser.add_argument('--trace-dir', type=Path)
    args = parser.parse_args()
    from contextlib import nullcontext
    from beanoflight.machine_jobs.camera_access import idle_camera_reservation
    cv2.setNumThreads(1)
    reports = []
    with idle_camera_reservation(args.station_root) if args.station_root else nullcontext():
        for recording in args.recordings:
            result = replay(recording, args.max_frames, args.trace_dir)
            reports.append(result)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(reports, indent=2) + '\n')
            print(json.dumps({k: v for k, v in result.items() if k != 'reduced'}), flush=True)
