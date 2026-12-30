import cv2
import numpy as np
import pytest

from beanoflight.statistics_features import calibrated_area_scale,local_area_scale
from beanoflight.prediction import _axis_variance


def test_batched_distortion_and_homography_preserve_area_scale():
    matrix=np.asarray([[1500.,0,728],[0,1490.,544],[0,0,1.]])
    distortion=np.asarray([-.13,.04,.001,-.002,.002])
    first=np.asarray([[-1.02,.01,1480.],[.005,1.01,-5.],[.00001,-.00002,1.]])
    metric=np.asarray([[.082,.003,-60.],[-.002,.085,-45.],[.00004,.00001,1.]])
    def point_to_mm(point):
        u=cv2.undistortPoints(np.asarray(point,float).reshape(1,1,2),matrix,distortion,P=matrix)
        return tuple(cv2.perspectiveTransform(cv2.perspectiveTransform(u,first),metric).reshape(2))
    for x in np.linspace(5,1450,13):
        for y in np.linspace(5,1080,11):
            assert calibrated_area_scale((x,y),matrix,distortion,metric@first)==pytest.approx(
                local_area_scale((x,y),point_to_mm),rel=1e-10,abs=1e-12)


def test_scalar_prediction_variance_matches_full_covariance_projection():
    rng=np.random.default_rng(48)
    for _ in range(200):
        a=rng.normal(size=(4,4));covariance=a@a.T;dt=rng.uniform(0,.5)
        for position,velocity in [(0,2),(1,3)]:
            vector=np.zeros(4);vector[position]=1;vector[velocity]=dt
            assert _axis_variance(covariance.tolist(),position,velocity,dt)==pytest.approx(
                vector@covariance@vector,rel=1e-12,abs=1e-12)
