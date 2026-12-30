"""The same calibrated colour and silhouette kernels used by offline bundles."""
import time
import cv2
from concurrent.futures import ThreadPoolExecutor
from beanoflight.detection import DetectorSettings
from beanoflight.statistics_features import foreground_mask, component_crop_mask, extract_view_features, local_area_scale, paired_features


class Measurements:
    def __init__(self, source, background, calibration, crop_size=320):
        self.source=source; self.background=background; self.calibration=calibration;self.crop_size=crop_size
        self.left_settings=DetectorSettings().updated(close_kernel=3)
        self.right_settings=self.left_settings.updated(blur_kernel=5,threshold=22,close_iterations=1,
            open_kernel=3,open_iterations=1,dilate_iterations=0)
        self.right_background=source.right_background_gray()
        self.fallback_background=source.right_background_gray(dual_green=True)
        self.frame_index=None;self.foregrounds={}
        self.right_worker=ThreadPoolExecutor(1,thread_name_prefix='right-colour')
        self.profile = False
        self.last_timing = None

    def close(self):
        self.right_worker.shutdown(wait=True)

    def measure(self, frame, centroid, index, timestamp):
        timings = {} if self.profile else None
        started = time.monotonic_ns()
        reason = 'exception'
        try:
            result, reason = self._measure(frame, centroid, index, timestamp, timings)
            return result, reason
        finally:
            self.last_timing = ({
                'frame_index': index,
                'started_monotonic_ns': started,
                'completed_monotonic_ns': time.monotonic_ns(),
                'reason': reason,
                'stages_ms': timings,
            } if timings is not None else None)

    def _measure(self, frame, centroid, index, timestamp, timings):
        started=time.perf_counter_ns(); source=self.source
        def timed(name, function, *args, **kwargs):
            if timings is None:
                return function(*args, **kwargs)
            before = time.perf_counter_ns()
            try:
                return function(*args, **kwargs)
            finally:
                timings[name] = (time.perf_counter_ns() - before) / 1e6
        if self.frame_index!=index: self.foregrounds.clear();self.frame_index=index
        prepared=timed('stereo_preparation',source.prepare_stereo_crop,frame,centroid,self.crop_size,allow_padding=False,allow_resize=True)
        if prepared is None: return None,'stereo_crop_unavailable'
        if 'left' not in self.foregrounds:
            self.foregrounds['left']=timed('foreground_left',foreground_mask,frame.detection_gray,self.background,self.left_settings)
            self.foregrounds['right']=timed('foreground_right',lambda:foreground_mask(source.right_detection_gray(frame),self.right_background,self.right_settings))
        left_mask=timed('component_left',component_crop_mask,self.foregrounds['left'],prepared.pair.caml_centroid_px,prepared.source_size_px,maximum_distance_px=24.)
        right_mask=timed('component_right',component_crop_mask,self.foregrounds['right'],prepared.pair.camr_centroid_px,prepared.source_size_px,maximum_distance_px=24.)
        if right_mask is None:
            if 'fallback' not in self.foregrounds:
                self.foregrounds['fallback']=timed('foreground_right_fallback',lambda:foreground_mask(source.right_detection_gray(frame,dual_green=True),self.fallback_background,self.right_settings))
            right_mask=timed('component_right_fallback',component_crop_mask,self.foregrounds['fallback'],prepared.pair.camr_centroid_px,prepared.source_size_px,maximum_distance_px=24.)
        if left_mask is None or right_mask is None: return None,'component_mask_unavailable'
        def left_mm(p): return self.calibration.pixel_to_mm(source.undistort_point(p))
        def right_mm(p): return self.calibration.pixel_to_mm(source.stereo_calibration.project_distorted_camr_to_undistorted_caml(p))
        def measure_right():
            image=timed('calibrated_crop_right',prepared.camr_materializer)
            scale=timed('metric_scale_right',local_area_scale,prepared.pair.camr_centroid_px,right_mm)
            features=timed('features_right',extract_view_features,image,right_mask,area_scale_mm2_per_px=scale)
            return image,features
        right_future=self.right_worker.submit(measure_right)
        try:
            left=timed('calibrated_crop_left',prepared.caml_materializer)
            scale=timed('metric_scale_left',local_area_scale,prepared.pair.caml_centroid_px,left_mm)
            lf=timed('features_left',extract_view_features,left,left_mask,area_scale_mm2_per_px=scale)
            right,rf=timed('wait_right',right_future.result)
        except ValueError:
            try:right_future.result()
            except ValueError:pass
            return None,'invalid_or_clipped_silhouette'
        finally:
            # A worker must release its RAW-frame view before the caller releases it.
            if not right_future.done():
                try:right_future.result()
                except Exception:pass
        row={'frame_index':index,'timestamp_ns':timestamp,'right_frame_index':prepared.pair.right_frame_index,
            'synchronization_delta_ns':prepared.pair.synchronization_delta_ns,'source_crop_size_px':prepared.source_size_px,
            'caml_centroid_x_px':prepared.pair.caml_centroid_px[0],'caml_centroid_y_px':prepared.pair.caml_centroid_px[1],
            'camr_centroid_x_px':prepared.pair.camr_centroid_px[0],'camr_centroid_y_px':prepared.pair.camr_centroid_px[1]}
        row.update({'caml_'+k:v for k,v in lf.values.items()});row.update({'camr_'+k:v for k,v in rf.values.items()})
        row.update(timed('paired_geometry',paired_features,lf.values,rf.values,prepared.pair.refinement_distance_px))
        row['measurement_ms']=(time.perf_counter_ns()-started)/1e6
        return (row,left,right),None
