"""Local TensorRT FP16 inference timings; model outputs never control hardware."""
import argparse
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import subprocess
import time

import cv2
import numpy as np

from beanoflight.machine_jobs.camera_access import idle_camera_reservation


def summary(values):
    return dict(zip(('mean','p50','p95','p99','max'),map(float,
        [np.mean(values),*np.percentile(values,[50,95,99]),np.max(values)])))


def preprocessing(size, letterbox, iterations=300):
    random=np.random.default_rng(20261229)
    shape=(1088,1456,3) if letterbox else (320,320,3)
    images=[random.integers(0,256,shape,dtype=np.uint8) for _ in range(2)]
    output=np.empty((2,3,size,size),np.float32)
    times=[]
    for index in range(iterations+50):
        start=time.perf_counter_ns()
        for n,image in enumerate(images):
            if letterbox:
                ratio=min(size/image.shape[1],size/image.shape[0])
                w,h=round(image.shape[1]*ratio),round(image.shape[0]*ratio)
                resized=cv2.resize(image,(w,h),interpolation=cv2.INTER_LINEAR)
                dy,dx=(size-h)//2,(size-w)//2
                pixels=cv2.copyMakeBorder(resized,dy,size-h-dy,dx,size-w-dx,
                                         cv2.BORDER_CONSTANT,value=(114,114,114))
            else:
                pixels=cv2.resize(image,(size,size),interpolation=cv2.INTER_AREA)
            output[n]=pixels[:,:,::-1].transpose(2,0,1)
        output *= 1/255.
        if index>=50:times.append((time.perf_counter_ns()-start)/1e6)
    return summary(times)


def run(args):
    cv2.setNumThreads(1)
    cases=[('stereo_resnet18_one_bean','mock-stereo-resnet18-fp16.engine','CamL:1x3x224x224,CamR:1x3x224x224',1),
           ('yolo26n_detect_two_views','mock-yolo26n-detect-fp16.engine','images:2x3x640x640',None),
           ('yolo26n_segment_two_views','mock-yolo26n-segment-fp16.engine','images:2x3x640x640',None),
           ('stereo_resnet18_four_beans','mock-stereo-resnet18-fp16.engine','CamL:4x3x224x224,CamR:4x3x224x224',4)]
    report={'purpose':'Mock-model inference timing only. No accuracy claim or hardware commands.',
            'timing_tool':'TensorRT trtexec, one inference stream, 1000 ms warm-up per invocation',
            'precision':'FP16 permitted, TF32 disabled at engine build',
            'exclusions':['RAW decoding/calibration','bean tracking and geometry','external YOLO filtering/mask reconstruction','valve scheduling'],
            'cases':{}}
    for repetition in range(args.repetitions):
        # Alternate order to reduce a fixed ordering/temperature advantage.
        for name,file,shapes,beans in (cases if repetition%2==0 else list(reversed(cases))):
            engine=args.engine_directory/file
            trace=args.output.parent/f'{name}-{repetition}-times.json'
            log=trace.with_suffix('.log')
            cmd=['/usr/src/tensorrt/bin/trtexec','--loadEngine='+str(engine),
                 '--shapes='+shapes,'--infStreams=1','--warmUp=1000','--duration=5',
                 '--iterations=300','--percentile=50,95,99','--exportTimes='+str(trace)]
            with log.open('w') as f:subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT,check=True)
            rows=json.loads(trace.read_text())
            case=report['cases'].setdefault(name,{'shapes':shapes,'bean_pairs_per_call':beans,
                    'engine_sha256':hashlib.sha256(engine.read_bytes()).hexdigest(),'trials':[]})
            keys=[k for k in ('computeMs','latencyMs','h2dMs','d2hMs','enqueueMs') if k in rows[0]]
            assert 'computeMs' in keys, list(rows[0])
            case['trials'].append({'repetition':repetition,'samples':len(rows),'command':cmd,
                                  'milliseconds':{k:summary([r[k] for r in rows]) for k in keys}})
            args.output.write_text(json.dumps(report,indent=2)+'\n')
            print(name,repetition,json.dumps(case['trials'][-1]['milliseconds']),flush=True)
    report['reference_preprocessing_ms']={
        'two_320px_bgr_crops_to_224px_rgb':preprocessing(224,False),
        'two_1456x1088_bgr_frames_to_640px_rgb_letterbox':preprocessing(640,True)}
    report['preprocessing_note']='Separate CPU reference preprocessing, measured serially on synthetic images; not added to inference percentiles. The production stereo classifier overlaps the two views.'
    args.output.write_text(json.dumps(report,indent=2)+'\n')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--engine-directory',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--station-root',type=Path)
    p.add_argument('--repetitions',type=int,default=3)
    args=p.parse_args();args.output.parent.mkdir(parents=True,exist_ok=True)
    with idle_camera_reservation(args.station_root) if args.station_root else nullcontext():
        run(args)


if __name__=='__main__':main()
