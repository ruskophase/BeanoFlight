"""Compare full-feature ROI measurements with an archived reference on fixed RAWs."""
import argparse
from collections import Counter, defaultdict
import csv
import importlib.util
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from beanoflight.calibration import MetricPlaneCalibration, find_pinkplane_homography
from beanoflight.detection import DetectorSettings, RawGreenDetector
from beanoflight.machine_jobs.roi_measurements import FullROIMeasurer
from beanoflight.source import MMapRawVideoSource
from beanoflight.statistics_features import warm_up_lab_conversion


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def full_sensor_oracle(source, frame, detection, calibration, reference):
    """Validate additional edge recoveries independently of rectangular ROIs."""
    geometry=source.locate_stereo_component(frame,detection.centroid_px)
    if geometry is None:return None
    projected,component=geometry
    processors=source.configure_statistics_processing()
    settings=DetectorSettings().updated(close_kernel=3)
    right_settings=settings.updated(blur_kernel=5,threshold=22,close_iterations=1,
                                   open_kernel=3,open_iterations=1,dilate_iterations=0)
    values=[]
    for side,processor,centre,to_mm in (
        ('left',processors[0],detection.centroid_px,lambda p:calibration.pixel_to_mm(source.undistort_point(p))),
        ('right',processors[1],component.centroid_px,lambda p:calibration.pixel_to_mm(source.stereo_calibration.project_distorted_camr_to_undistorted_caml(p)))):
        mosaic=frame.mosaic if side=='left' else frame.right_mosaic
        gray=frame.detection_gray if side=='left' else source.right_detection_gray(frame)
        background=source.build_background((2,8,14)) if side=='left' else source.right_background_gray()
        foreground=reference.foreground_mask(gray,background,settings if side=='left' else right_settings)
        count,labels,stats,centres=cv2.connectedComponentsWithStats(foreground,connectivity=8)
        choices=[(float(np.linalg.norm(2*centres[i]-centre)),i) for i in range(1,count)
                 if stats[i,cv2.CC_STAT_AREA]*4>=100 and np.linalg.norm(2*centres[i]-centre)<=24]
        if not choices:return None
        selected=min(choices)[1]
        mask=cv2.resize(np.asarray(labels==selected,np.uint8)*255,(mosaic.shape[1],mosaic.shape[0]),interpolation=cv2.INTER_NEAREST)
        image=processor.extract_region(mosaic,0,0,mosaic.shape[1],mosaic.shape[0])
        try:features=reference.extract_view_features(image,mask,area_scale_mm2_per_px=reference.local_area_scale(centre,to_mm)).values
        except ValueError:return None
        values.append(features)
    row={'caml_'+k:v for k,v in values[0].items()};row.update({'camr_'+k:v for k,v in values[1].items()})
    row.update(reference.paired_features(*values,float(np.linalg.norm(np.subtract(component.centroid_px,projected)))))
    return row


class PipelineKernel:
    """Check numerical fidelity separately from live crowd/ownership screening."""
    def __init__(self, source, detector, calibration, *, backend='thread'):
        from beanoflight.machine_jobs.pipeline_measurements import PairWorker
        if backend == 'process':
            from beanoflight.machine_jobs.feature_process import ProcessPairWorker
            PairWorker = ProcessPairWorker
        self.source, self.detector = source, detector
        self.worker = PairWorker(source, calibration)

    def prepare(self, frame, detection, index, timestamp):
        from beanoflight.machine_jobs.pipeline_measurements import FrameInput
        return FrameInput(frame.detached(),self.source._stereo_pairs[index],(detection,),detection,
                          self.detector.component_mask_evidence(detection),timestamp,{}),None

    def measure(self, prepared):
        result,reason,timing,_inference = self.worker(prepared)
        return result,reason,timing

    def close(self):
        self.worker.close()


def run(recording, reference, limit, *, pipeline=False, backend='thread'):
    source = MMapRawVideoSource(recording, crop_processing='calibrated')
    homography = find_pinkplane_homography(recording)
    source.configure_stereo(homography, (2, 8, 14))
    background = source.build_background((2, 8, 14))
    calibration = MetricPlaneCalibration.from_pinkplane(homography, image_size_px=(source.metadata.width, source.metadata.height))
    detector = RawGreenDetector(DetectorSettings().updated(close_kernel=3), retain_component_geometry=True)
    old = reference.Measurements(source, background, calibration)
    new = PipelineKernel(source, detector, calibration, backend=backend) if pipeline else FullROIMeasurer(source, detector, calibration)
    with (recording/'postprocess/statistics-bundle/observations.csv').open() as f:
        available = sorted({int(row['frame_index']) for row in csv.DictReader(f)})
    indices = [available[i] for i in np.linspace(0, len(available)-1, min(limit, len(available)), dtype=int)]
    outcomes = Counter(); differences = defaultdict(float); mismatches = []; timings = defaultdict(list)
    checked = 0; recoveries=[]
    try:
        for index in indices:
            frame = source.frame(index)
            try:
                detections = detector.detect(frame, background).detections
                for detection in detections:
                    timestamp = source.timestamp_ns(index)
                    expected, old_reason = old.measure(frame, detection.centroid_px, index, timestamp)
                    prepared, reason = new.prepare(frame, detection, index, timestamp)
                    actual = None
                    if prepared is not None:
                        actual, reason, timing = new.measure(prepared)
                        if actual is not None:
                            timings['roi_ms'].append(actual[0]['measurement_ms'])
                    if expected is not None:
                        timings['reference_ms'].append(expected[0]['measurement_ms'])
                    if expected is not None and actual is not None:
                        outcomes['both_valid'] += 1
                        for key, value in expected[0].items():
                            if key in {'measurement_ms', 'source_crop_size_px'}:
                                continue
                            other = actual[0][key]
                            if np.isfinite(value) and np.isfinite(other):
                                differences[key] = max(differences[key], abs(value-other))
                            if not np.isclose(value, other, rtol=1e-5, atol=1e-4, equal_nan=True):
                                mismatches.append({'frame':index,'centroid':detection.centroid_px,
                                                   'feature':key,'reference':value,'roi':other})
                    elif expected is not None:
                        outcomes['reference_only:'+str(reason)] += 1
                    elif actual is not None:
                        outcomes['roi_only:'+str(old_reason)] += 1
                        oracle=full_sensor_oracle(source,frame,detection,calibration,reference)
                        recovery={'frame':index,'centroid':detection.centroid_px,'reference_reason':old_reason,
                                  'full_sensor_oracle_valid':oracle is not None}
                        recoveries.append(recovery)
                        if oracle is not None:
                            for key,value in oracle.items():
                                other=actual[0][key]
                                if not np.isclose(value,other,rtol=1e-5,atol=1e-4,equal_nan=True):
                                    mismatches.append({'frame':index,'feature':key,'reference':value,'roi':other,'oracle':'full_sensor'})
                    else:
                        outcomes['neither:'+str(reason)] += 1
                    checked += 1
                    if checked >= limit:
                        break
            finally:
                source.release_frame(frame)
            if checked >= limit:
                break
    finally:
        old.close();new.close();source.close()
    return {'recording':str(recording),'observations_checked':checked,'outcomes':dict(outcomes),
            'mismatches':mismatches,'maximum_absolute_differences':dict(differences),
            'additional_recoveries':recoveries,
            'timing':{k:{'mean':float(np.mean(v)), 'p50':float(np.percentile(v,50)),
                         'p95':float(np.percentile(v,95))} for k,v in timings.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recordings', nargs='+', type=Path)
    parser.add_argument('--reference-directory', type=Path, required=True)
    parser.add_argument('--observations', type=int, default=200)
    parser.add_argument('--pipeline', action='store_true', help='compare the asynchronous pipeline feature kernel')
    parser.add_argument('--worker-backend', choices=('thread','process'), default='thread')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    cv2.setNumThreads(1);warm_up_lab_conversion()
    reference = load('reference_measurements', args.reference_directory/'reference_measurements.py')
    features = load('beanoflight._reference_statistics_features', args.reference_directory/'reference_statistics_features.py')
    for name in ('foreground_mask','component_crop_mask','extract_view_features','local_area_scale','paired_features'):
        setattr(reference,name,getattr(features,name))
    reports=[]
    for recording in args.recordings:
        report=run(recording,reference,args.observations,pipeline=args.pipeline,backend=args.worker_backend)
        report['pipeline_kernel'] = args.pipeline
        report['worker_backend'] = args.worker_backend
        reports.append(report)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(reports,indent=2,allow_nan=False)+'\n')
        print(json.dumps({k:report[k] for k in ('recording','observations_checked','outcomes','timing')}),flush=True)
        print('Feature mismatches:',len(report['mismatches']),flush=True)
    if any(r['mismatches']
           or any(n for outcome,n in r['outcomes'].items() if outcome.startswith('reference_only:'))
           or any(not item['full_sensor_oracle_valid'] for item in r['additional_recoveries'])
           for r in reports):
        raise SystemExit(2)


if __name__ == '__main__':
    main()
