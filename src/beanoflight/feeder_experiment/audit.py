"""Replay a short RAW excerpt and export an unlabelled CamL contact sheet for hand counting."""

import json
from dataclasses import asdict

import cv2
import numpy as np

from ..analysis import AnalysisEngine
from ..calibration import MetricPlaneCalibration, find_pinkplane_homography
from ..detection import DetectorSettings, RawGreenDetector
from ..source import MMapRawVideoSource
from .counting import LineCounter


def audit(recording, start, length, output, line=544):
    output.mkdir(parents=True, exist_ok=False)
    src = MMapRawVideoSource(recording, crop_processing="calibrated")
    images, events = [], []
    try:
        h = find_pinkplane_homography(recording)
        src.configure_stereo(h, (2, 8, 14))
        bg = src.build_background((2, 8, 14))
        cal = MetricPlaneCalibration.from_pinkplane(
            h, image_size_px=(src.metadata.width, src.metadata.height)
        )
        engine = AnalysisEngine(
            cal,
            RawGreenDetector(DetectorSettings().updated(close_kernel=3)),
            bg,
            positions_mapper=lambda pts: cal.pixels_to_mm(src.undistort_points(pts)),
        )
        count = LineCounter(line, src.metadata.fps)
        for i in range(max(0, start - 10), start + length):
            frame = src.frame(i)
            try:
                tracks = engine.process(frame, i, src.timestamp_ns(i)).tracks
                rows = [
                    {
                        "bean_sequence": t.bean_ref.sequence,
                        "status": t.status.value,
                        "observed_on_this_frame": True,
                        "centroid_px": t.history[-1].detection.centroid_px,
                    }
                    for t in tracks
                    if t.history and t.history[-1].frame_index == i
                ]
                ev = count.frame(i, src.timestamp_ns(i), rows)
                if i < start:
                    continue
                events.extend(map(asdict, ev))
                gray = cv2.resize(frame.detection_gray, (360, 216))
                img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
                y = round(line * 216 / src.metadata.height)
                cv2.line(img, (0, y), (359, y), (100, 170, 220), 1)
                cv2.putText(img, str(i), (4, 20), 0, 0.55, (255, 255, 255), 1)
                images.append(img)
            finally:
                src.release_frame(frame)
        for k in range(0, len(images), 16):
            tiles = images[k : k + 16]
            tiles += [np.zeros_like(tiles[0])] * (16 - len(tiles))
            cv2.imwrite(
                str(output / f"frames-{start + k}.jpg"),
                np.vstack([np.hstack(tiles[j : j + 4]) for j in range(0, 16, 4)]),
            )
        (output / "crossings.json").write_text(
            json.dumps(
                {
                    "recording": str(recording.resolve()),
                    "line_y": line,
                    "start": start,
                    "length": length,
                    "events": events,
                },
                indent=2,
            )
        )
    finally:
        src.close()
