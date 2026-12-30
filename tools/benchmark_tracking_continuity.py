"""Replay saved diagnostic green planes without opening cameras or controllers."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from beanoflight.analysis import AnalysisEngine
from beanoflight.calibration import MetricPlaneCalibration
from beanoflight.detection import DetectorSettings, RawGreenDetector
from beanoflight.tracking import TrackerSettings


# Manually inspected positions identify physical beans, not their original IDs.
# Fragmented silhouettes have approximate centres; this is a diagnostic review
# set, not exhaustive ground truth for every physical bean in the recordings.
ANCHORS = {
    '21df93e7-f644-4d4b-acf9-cfb824d64abd': {
        2: [(274, 1124, 126), (275, 1127, 334), (276, 1132, 571), (277, 1139, 849)],
        4: [(781, 527, 151), (782, 524, 362), (783, 521, 609), (784, 519, 892)],
        7: [(1315, 1142, 113), (1316, 1145, 314), (1317, 1146, 552), (1318, 1148, 823)],
        9: [(1834, 124, 257), (1835, 121, 489), (1836, 123, 760)],
    },
    '3492a78a-a065-47a7-8289-d7f1c9e0ac0e': {
        2: [(784, 85, 144), (785, 86, 331), (786, 96, 567), (787, 101, 852)],
        5: [(949, 323, 142), (950, 314, 323), (951, 313, 536), (952, 314, 773)],
        7: [(1259, 1285, 230), (1260, 1292, 457), (1261, 1299, 717)],
    },
}


def replay(directory, thresholds):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text())
    pack = directory.parent / 'calibration'
    calibration = MetricPlaneCalibration.from_pinkplane(pack / 'geometry/homography.json')
    profile = json.loads((pack / 'CamL/profile.json').read_text())['calibration']
    matrix = np.asarray(profile['camera_matrix'], dtype=float)
    distortion = np.asarray(profile['distortion_coefficients'], dtype=float)

    def positions(points):
        if not points:
            return ()
        undistorted = cv2.undistortPoints(np.asarray(points, dtype=float).reshape(-1, 1, 2),
                                        matrix, distortion, P=matrix).reshape(-1, 2)
        return calibration.pixels_to_mm(undistorted)

    with np.load(directory / 'context.npz', allow_pickle=False) as context:
        background = context['caml_background']
    metadata = {f['frame_index']: f for f in manifest['frames']}
    images = {}
    for index, meta in metadata.items():
        with np.load(directory / meta['path'], allow_pickle=False) as arrays:
            images[index] = arrays['caml_green']
    result = []
    for guarded, threshold in [(False, 22), (False, 18), *((True, t) for t in thresholds)]:
        totals = Counter()
        rows = []
        for clip in manifest['clips']:
            detector = RawGreenDetector(DetectorSettings(**manifest['context']['detector_settings']).updated(
                threshold=threshold), collect_continuations=guarded)
            tracker_settings = TrackerSettings(continuity_checks=guarded)
            engine = AnalysisEngine(calibration, detector, background,
                                    tracker_settings=tracker_settings, positions_mapper=positions)
            snapshots = {}
            observed = {}
            frame_rows = []
            for index in clip['saved_frame_indices']:
                frame = SimpleNamespace(detection_gray=images[index], native_size_px=(1456, 1088))
                analysis = engine.process(frame, index, metadata[index]['timestamp_ns'])
                totals['frames'] += 1
                totals['detections'] += len(analysis.detections)
                totals['continuations_used'] += len(engine.tracker.last_continuations)
                totals.update('rejected:' + r.reason for r in analysis.rejections)
                points = []
                for track in analysis.tracks:
                    seq = track.bean_ref.sequence
                    snapshots[seq] = track
                    if track.history[-1].frame_index == index:
                        observation = track.history[-1]
                        value = dict(id=seq, frame=index, centroid_px=observation.detection.centroid_px,
                                     position_mm=observation.position_mm)
                        points.append(value)
                        observed[(index, seq)] = value
                frame_rows.append(dict(frame=index, points=points,
                                       detections=[asdict(d) for d in analysis.detections],
                                       processing_ms=analysis.processing_ms))
            anchors = ANCHORS.get(directory.parent.name, {}).get(clip['id'], [])
            matches = []
            for index, x, y in anchors:
                choices = [(np.hypot(v['centroid_px'][0]-x, v['centroid_px'][1]-y), seq)
                           for (f, seq), v in observed.items() if f == index]
                matches.append(dict(frame=index, target=[x, y],
                                    id=min(choices)[1] if choices and min(choices)[0] < 50 else None))
            counts = Counter(v['id'] for v in matches if v['id'] is not None)
            recovered = max(counts.values(), default=0)
            totals['tracks'] += len(snapshots)
            totals['confirmed'] += sum(t.hits >= 2 for t in snapshots.values())
            totals['three_positions'] += sum(t.hits >= 3 for t in snapshots.values())
            rows.append(dict(clip=clip['id'], kind=clip['kind'], original_sequence=clip['bean_sequence'],
                             anchors=matches, most_anchors_on_one_id=recovered,
                             frames=frame_rows, tracks={str(s): [dict(frame=o.frame_index,
                                 centroid_px=o.detection.centroid_px) for o in t.history]
                                 for s, t in snapshots.items()}))
        result.append(dict(guarded=guarded, threshold=threshold, totals=dict(totals), clips=rows))
    return dict(job_id=directory.parent.name, variants=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directories', nargs='+', type=Path)
    parser.add_argument('--thresholds', nargs='+', type=int, default=[22, 20, 18, 16, 14, 12])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    report = [replay(directory, args.thresholds) for directory in args.directories]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    for job in report:
        for variant in job['variants']:
            print(json.dumps(dict(job=job['job_id'], guarded=variant['guarded'], threshold=variant['threshold'],
                                  totals=variant['totals'], anchors={c['clip']: c['most_anchors_on_one_id']
                                      for c in variant['clips'] if c['anchors']})), flush=True)
