"""Repeat association checks from numerical traces captured during RAW replay."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path

from beanoflight.models import Detection, Observation
from beanoflight.tracking import TrackerSettings, TrackManager
from benchmark_tracking_recordings import observation_key


def replay(path):
    with gzip.open(path, 'rt') as stream:
        header = json.loads(next(stream))
        managers = [TrackManager(top_y_mm=header['top_y_mm'], bottom_y_mm=header['bottom_y_mm'],
                     image_width_px=header['image_width_px'], settings=TrackerSettings(continuity_checks=g))
                    for g in (False, True)]
        tracks = [{}, {}]
        counts = [Counter(), Counter()]
        frames = 0
        for line in stream:
            row = json.loads(line)
            def observations(key):
                return [Observation(row['frame'], row['timestamp_ns'], Detection(**v['detection']),
                                    tuple(v['position_mm'])) for v in row[key]]
            births, continuations = observations('births'), observations('continuations')
            for i, manager in enumerate(managers):
                updates = manager.update(births, row['timestamp_ns'], continuations=continuations if i else ())
                tracks[i].update({t.bean_ref.sequence:t for t in updates})
                counts[i]['continuations'] += len(manager.last_continuations)
                counts[i].update('rejected:'+r.reason for r in manager.last_rejections)
            frames += 1
    owners = {observation_key(o):seq for seq,t in tracks[1].items() for o in t.history}
    retained = 0
    reduced = []
    for seq,t in tracks[0].items():
        if t.hits < 3:continue
        matches = Counter(owners[observation_key(o)] for o in t.history if observation_key(o) in owners)
        if matches and max(matches.values()) >= 3:
            retained += 1
        else:
            reduced.append(dict(original_id=seq, observations=[dict(frame=o.frame_index,
                centroid_px=o.detection.centroid_px, position_mm=o.position_mm) for o in t.history],
                matches=dict(matches), new_track_hits={str(i):tracks[1][i].hits for i in matches}))
    return dict(recording=header['recording'], trace=str(path), frames=frames,
        variants=[dict(guarded=bool(i), tracks=len(values), confirmed=sum(t.hits>=2 for t in values.values()),
                       three_positions=sum(t.hits>=3 for t in values.values()), counts=dict(counts[i]))
                  for i,values in enumerate(tracks)],
        baseline_three_position_tracks_retained=retained, reduced=reduced)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('traces', nargs='+', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args=parser.parse_args()
    results=[]
    for path in args.traces:
        result=replay(path);results.append(result)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(results,indent=2)+'\n')
        print(json.dumps({k:v for k,v in result.items() if k not in ('reduced',)}),flush=True)
