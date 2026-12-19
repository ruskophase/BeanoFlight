"""Offline RAW-only trial of stereo decision coverage, timing and numerical parity."""

import argparse
import csv
import hashlib
import json
import sqlite3
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np

from beanoflight.analysis import AnalysisEngine
from beanoflight.calibration import MetricPlaneCalibration, find_pinkplane_homography
from beanoflight.detection import DetectorSettings, RawGreenDetector
from beanoflight.machine_jobs.decision_features import DecisionMeasurer, stereo_owners
from beanoflight.machine_jobs.measurements import Measurements
from beanoflight.nozzle_map import resolve_gate_layout
from beanoflight.source import MMapRawVideoSource
from beanoflight.tracking import TrackManager


class RectangularEntryTrial(TrackManager):
    """Offline variant of the existing tracker's square-crop entry condition."""

    def _top_birth_pending_reason(self, observation):
        if observation.detection.bbox_px[1] <= 0:
            return super()._top_birth_pending_reason(observation)
        return None


def summary(values):
    if not values:
        return {}
    return dict(
        zip(
            ("min", "p50", "p95", "p99", "max"),
            map(float, np.percentile(values, [0, 50, 95, 99, 100])),
        )
    )


def reference_rows(directory):
    rows = {}
    with (directory / "postprocess/statistics-bundle/observations.csv").open() as f:
        for row in csv.DictReader(f):
            key = (
                int(row["frame_index"]),
                round(float(row["caml_centroid_x_px"]), 3),
                round(float(row["caml_centroid_y_px"]), 3),
            )
            rows[key] = (
                int(row["bean_sequence"]),
                tuple(
                    float(row[k])
                    for k in (
                        "caml_lab_l_mean",
                        "camr_lab_l_mean",
                        "projected_area_geomean_mm2",
                        "caml_area_mm2",
                        "camr_area_mm2",
                    )
                ),
            )
    return rows


def check_idle(path):
    if path:
        with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as c:
            if c.execute(
                "SELECT 1 FROM jobs WHERE state NOT IN ('completed','failed','cancelled','aborted') LIMIT 1"
            ).fetchone():
                raise RuntimeError("Live station has a job. Archive benchmark stopped.")


def run(args):
    check_idle(args.station_journal)
    cv2.setNumThreads(args.cv_threads)
    cv2.cvtColor(np.zeros((1, 1, 3), np.uint8), cv2.COLOR_BGR2LAB)
    source = MMapRawVideoSource(args.recording, crop_processing="calibrated")
    homography = find_pinkplane_homography(args.recording)
    source.configure_stereo(homography, (2, 8, 14))
    background = source.build_background((2, 8, 14))
    cal = MetricPlaneCalibration.from_pinkplane(
        homography, image_size_px=(source.metadata.width, source.metadata.height)
    )
    detector = RawGreenDetector(
        DetectorSettings().updated(close_kernel=3),
        retain_component_geometry=args.probe_recovery,
    )
    engine = AnalysisEngine(
        cal,
        detector,
        background,
        gate_layout=resolve_gate_layout(cal, args.nozzle_map),
        positions_mapper=lambda points: cal.pixels_to_mm(
            source.undistort_points(points)
        ),
    )
    if args.rectangular_entry:
        engine.tracker = RectangularEntryTrial(
            top_y_mm=cal.top_y_mm,
            bottom_y_mm=cal.bottom_y_mm,
            image_width_px=source.metadata.width,
            settings=engine.tracker_settings,
        )
    worker = ThreadPoolExecutor(args.bean_workers) if args.parallel_views else None
    bean_pool = ThreadPoolExecutor(args.bean_workers) if args.bean_workers > 1 else None
    compact = DecisionMeasurer(source, detector, cal, right_worker=worker)
    probe = None
    if args.probe_recovery:
        from replay_recovery_probe import RecoveryProbe

        probe = RecoveryProbe(source, detector, engine, compact)
    full = Measurements(source, background, cal) if args.kernel == "full" else None
    reference = reference_rows(args.recording)
    identities = defaultdict(set)
    rejection_counts = Counter()
    trace = []
    traced = set(args.trace_track)
    confirmed = set()
    seen = set()
    first_seen = {}
    first_prediction = {}
    valid = {}
    decisions = {}
    fresh_decisions = set()
    reasons = defaultdict(Counter)
    attempts = Counter()
    compared = set()
    differences = []
    differing = []
    timings = []
    frame_cost = []
    backlog = []
    conflicts = 0
    used_frames = 0
    first = args.start_frame
    if not 0 <= first < source.metadata.frame_count:
        raise ValueError("Start frame is outside the recording")
    limit = min(
        first + (args.frames or source.metadata.frame_count),
        source.metadata.frame_count,
    )
    source_origin = source.timestamp_ns(first)
    start = time.perf_counter_ns()
    last_check = start
    timed = args.paced or args.model_clock
    previous_end = 0
    release_ns = round(args.release_ms * 1e6)
    guard_ns = round((args.lead_ms + 4) * 1e6)

    def process_frame(frame, previous_end):
        nonlocal conflicts
        i = frame.index
        ts = source.timestamp_ns(i)
        due = start + ts - source_origin + release_ns
        if args.paced:
            delay = due - time.perf_counter_ns()
            if delay > 0:
                time.sleep(delay / 1e9)
            backlog.append((time.perf_counter_ns() - due) / 1e6)
        tick = time.perf_counter_ns()
        simulated_start = max(ts + release_ns, previous_end)
        if args.model_clock:
            backlog.append((simulated_start - (ts + release_ns)) / 1e6)

        def source_now():
            if args.model_clock:
                return simulated_start + (time.perf_counter_ns() - tick)
            return time.perf_counter_ns() - start + source_origin

        analysis = engine.process(frame, i, ts)
        preds = {p.bean_ref.sequence: p for p in analysis.predictions}
        rejection_counts.update(r.reason for r in analysis.rejections)
        tracks = {}
        for t in analysis.tracks:
            seq = t.bean_ref.sequence
            if (
                t.hits >= engine.tracker_settings.confirmation_hits
                and t.status.value != "tentative"
            ):
                confirmed.add(seq)
            if t.history and t.history[-1].frame_index == i:
                tracks[seq] = t
                seen.add(seq)
                first_seen.setdefault(seq, i)
                key = (
                    i,
                    *(round(v, 3) for v in t.history[-1].detection.centroid_px),
                )
                if key in reference:
                    identities[seq].add(reference[key][0])
        for seq in preds:
            first_prediction.setdefault(seq, i)

        # A value retained on a tentative hit becomes actionable only now,
        # with a confirmed identity and a prediction actually available.
        def assess(seq):
            pred = preds.get(seq)
            if pred is None or seq not in confirmed or seq not in valid:
                return
            ready = source_now()
            deadline = pred.crossing_timestamp_ns - guard_ns
            slack = (deadline - ready) / 1e6
            decisions.setdefault(
                seq,
                (
                    slack,
                    i,
                    (deadline - ts) / 1e6,
                    (deadline - valid[seq][2]) / 1e6,
                ),
            )
            if seq in tracks and slack >= 0 and 0 <= ready - ts <= 30_000_000:
                fresh_decisions.add(seq)

        for seq in preds:
            if seq not in fresh_decisions:
                assess(seq)
        if probe:
            probe.second_hit(frame, analysis, valid, source_now, guard_ns)

        def eligible(seq):
            return args.audit or seq not in valid

        candidates = [
            seq
            for seq in tracks
            if eligible(seq) and (not args.confirmed_only or seq in confirmed)
        ]
        located = {}
        owners = Counter()
        if candidates:
            needed = [tracks[seq].history[-1].detection for seq in candidates]
            located, owners = stereo_owners(
                source,
                frame,
                analysis.detections,
                needed,
                args.screen_neighbours,
            )
        # Service confirmed beans with the earliest available deadline first.
        candidates.sort(
            key=lambda seq: (
                preds[seq].crossing_timestamp_ns if seq in preds else float("inf")
            )
        )

        def sample(seq):
            detection = tracks[seq].history[-1].detection
            component = located.get(id(detection))
            begin = time.perf_counter_ns()
            if component is not None and owners[component.component_origin_px] > 1:
                return seq, None, "shared_right_component", None
            if full:
                result, reason = full.measure(frame, detection.centroid_px, i, ts)
                values = (
                    None
                    if result is None
                    else tuple(
                        result[0][k]
                        for k in (
                            "caml_lab_l_mean",
                            "camr_lab_l_mean",
                            "projected_area_geomean_mm2",
                            "caml_area_mm2",
                            "camr_area_mm2",
                        )
                    )
                )
            else:
                result, reason = compact.measure(
                    frame,
                    detection,
                    component,
                    defer_full_search=args.defer_full_search and attempts[seq] < 2,
                )
                values = (
                    None
                    if result is None
                    else (
                        result.caml_lab_l_mean,
                        result.camr_lab_l_mean,
                        result.projected_area_geomean_mm2,
                        result.caml_area_mm2,
                        result.camr_area_mm2,
                    )
                )
            return seq, values, reason, (time.perf_counter_ns() - begin) / 1e6

        if bean_pool and len(candidates) > 1:
            futures = [bean_pool.submit(sample, seq) for seq in candidates]
            results = (future.result() for future in as_completed(futures))
        else:
            results = map(sample, candidates)
        for seq, values, reason, elapsed in results:
            detection = tracks[seq].history[-1].detection
            component = located.get(id(detection))
            if seq in traced:
                trace.append(
                    {
                        "frame": i,
                        "track": seq,
                        "status": tracks[seq].status.value,
                        "left_bbox": detection.bbox_px,
                        "left_centroid": detection.centroid_px,
                        "right_centroid": component.centroid_px if component else None,
                        "right_bbox_size": component.component_size_px
                        if component
                        else None,
                        "right_origin": component.component_origin_px
                        if component
                        else None,
                        "right_owners": owners[component.component_origin_px]
                        if component
                        else 0,
                    }
                )
            attempts[seq] += 1
            if elapsed is not None:
                timings.append(elapsed)
            if values is None:
                reasons[seq][reason] += 1
                conflicts += int(reason == "shared_right_component")
                if probe and reason == "no_stereo_match":
                    probe.missing_right(frame, detection, analysis.detections, seq)
                continue
            # Only numeric measurements survive this frame.
            valid.setdefault(seq, (i, values, source_now()))
            if probe:
                probe.first_pair(seq, detection, component)
            if seq not in fresh_decisions:
                assess(seq)
            key = (i, *(round(v, 3) for v in detection.centroid_px))
            if key in reference:
                compared.add(key)
                delta = [
                    abs(v - expected) for v, expected in zip(values, reference[key][1])
                ]
                differences.append(delta)
                if max(delta) > 1e-9:
                    differing.append((key, delta))
        spent = time.perf_counter_ns() - tick
        frame_cost.append(spent / 1e6)
        return simulated_start + spent

    # Exclude archive I/O by preloading bounded RAM blocks. Carry all processing
    # backlog across block boundaries by advancing the host origin by only I/O time.
    try:
        for block in range(first, limit, 48):
            loading = time.perf_counter_ns()
            check_idle(args.station_journal)
            frames = [source.frame(i) for i in range(block, min(limit, block + 48))]
            start += time.perf_counter_ns() - loading
            for frame in frames:
                previous_end = process_frame(frame, previous_end)
                source.release_frame(frame)
                used_frames += 1
            if time.perf_counter_ns() - last_check > 30_000_000_000:
                print(
                    f"{args.recording.name[:8]} {used_frames}/{limit} frames, {len(confirmed)} confirmed",
                    flush=True,
                )
                last_check = time.perf_counter_ns()
    finally:
        if bean_pool:
            bean_pool.shutdown(wait=True)
        if worker:
            worker.shutdown(wait=True)
        if full:
            full.close()
        source.close()
    misses = {
        s: {
            "attempts": attempts[s],
            "evidence_failures": dict(reasons[s]),
            "first_seen": first_seen.get(s),
            "first_prediction": first_prediction.get(s),
            "first_valid_pair": valid[s][0] if s in valid else None,
            "numeric_slack_ms": decisions[s][3] if s in decisions else None,
            "decision_frame": decisions[s][1] if s in decisions else None,
            "deadline_from_decision_frame_ms": decisions[s][2]
            if s in decisions
            else None,
            "has_pair": s in valid,
            "deadline_slack_ms": decisions[s][0] if s in decisions else None,
        }
        for s in sorted(confirmed)
        if s not in decisions or (timed and decisions[s][0] < 0)
    }
    missed_reference = sorted(
        k for k in reference if first <= k[0] < limit and k not in compared
    )
    archive_to_track = defaultdict(set)
    for seq in confirmed:
        for old in identities[seq]:
            archive_to_track[old].add(seq)
    archive_ids = {
        value[0] for key, value in reference.items() if first <= key[0] < limit
    }
    return {
        **(
            {"recovery_probe": probe.report(confirmed, decisions, fresh_decisions)}
            if probe
            else {}
        ),
        "screen_neighbours": args.screen_neighbours,
        "bean_workers": args.bean_workers,
        "defer_full_search": args.defer_full_search,
        "rectangular_entry": args.rectangular_entry,
        "parallel_views": args.parallel_views,
        "cv_threads": args.cv_threads,
        "start_frame": first,
        "reference_tracks": len(archive_ids),
        "reference_tracks_without_confirmed_match": sorted(
            archive_ids - archive_to_track.keys()
        ),
        "reference_tracks_split": {
            old: sorted(v) for old, v in archive_to_track.items() if len(v) > 1
        },
        "confirmed_tracks_merged": {
            seq: sorted(identities[seq])
            for seq in confirmed
            if len(identities[seq]) > 1
        },
        "confirmed_without_reference_track": sorted(
            seq for seq in confirmed if not identities[seq]
        ),
        "rejected_detection_observations": dict(rejection_counts),
        "recording": args.recording.name,
        "kernel": args.kernel,
        "paced": args.paced,
        "modeled_clock": args.model_clock,
        "audit": args.audit,
        "confirmed_only": args.confirmed_only,
        "release_ms": args.release_ms,
        "lead_ms": args.lead_ms,
        "nozzle_map": args.nozzle_map.name,
        "nozzle_map_sha256": hashlib.sha256(args.nozzle_map.read_bytes()).hexdigest(),
        "homography_sha256": hashlib.sha256(homography.read_bytes()).hexdigest(),
        "opencv": cv2.__version__,
        "pace_fps_from_recording": source.metadata.fps,
        "frames": used_frames,
        "confirmed": len(confirmed),
        "observed_unconfirmed_tracks": len(seen - confirmed),
        "confirmed_with_pair": len(confirmed.intersection(valid)),
        "confirmed_with_prediction_and_pair": len(decisions),
        "measured_by_first_decision_deadline": sum(
            d[3] >= 0 for d in decisions.values()
        )
        if timed
        else None,
        "timely_with_observed_prediction_age_at_most_30ms": len(fresh_decisions)
        if timed
        else None,
        "confirmed_with_deadline_before_frame_delivery": sum(
            d[2] <= args.release_ms for d in decisions.values()
        ),
        "timely_at_transport_ms_same_schedule": {
            ms: sum(d[0] + args.release_ms >= ms for d in decisions.values())
            for ms in (0, 10, 15, 20, 25, 30)
        }
        if timed
        else None,
        "confirmed_timely": sum(d[0] >= 0 for d in decisions.values())
        if timed
        else None,
        "deadline_slack_ms": summary([d[0] for d in decisions.values()])
        if timed
        else None,
        "reference_compared": len(compared),
        "reference_uncompared": len(missed_reference),
        "parity_max_L_left_L_right_area": np.max(differences, axis=0).tolist()[:3]
        if differences
        else None,
        "parity_max_area_left_right": np.max(differences, axis=0).tolist()[3:]
        if differences
        else None,
        "parity_differences": len(differing),
        "different_examples": differing[:10],
        "uncompared_examples": missed_reference[:10],
        "shared_right_attempts": conflicts,
        "attempted_pairs": sum(attempts.values()),
        "valid_pairs": sum(attempts.values())
        - sum(sum(r.values()) for r in reasons.values()),
        "attempt_failures": dict(sum(reasons.values(), Counter())),
        "frame_work_ms": summary(frame_cost),
        "measurement_ms_excl_localization": summary(timings),
        "backlog_ms": summary(backlog),
        "frames_backlogged_one_period": sum(
            b > 1000 / source.metadata.fps for b in backlog
        ),
        "misses": misses,
        "traced_observations": trace,
        "without_timely_fresh_observation": sorted(confirmed - fresh_decisions)
        if timed
        else None,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("recording", type=Path)
    p.add_argument("--nozzle-map", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--expected-confirmed",
        type=int,
        help="Independent confirmed-track denominator for this recording or window",
    )
    p.add_argument("--frames", type=int)
    p.add_argument(
        "--probe-recovery",
        action="store_true",
        help="Score additional candidate observations without updating the baseline tracker",
    )
    p.add_argument("--start-frame", type=int, default=0)
    p.add_argument("--cv-threads", type=int, default=1, choices=(1, 2, 3, 4))
    p.add_argument("--trace-track", type=int, action="append", default=[])
    p.add_argument("--kernel", choices=("full", "region"), default="region")
    clock = p.add_mutually_exclusive_group()
    clock.add_argument("--paced", action="store_true")
    clock.add_argument(
        "--model-clock",
        action="store_true",
        help="Model capture cadence and backlog with measured per-frame CPU wall times",
    )
    p.add_argument(
        "--require-zero-misses",
        action="store_true",
        help="Exit unsuccessfully if any confirmed track is late or missing either property",
    )
    p.add_argument(
        "--audit",
        action="store_true",
        help="Measure every observed opportunity for parity",
    )
    p.add_argument("--confirmed-only", action="store_true")
    p.add_argument(
        "--screen-neighbours",
        action="store_true",
        help="Skip only other detections outside the stereo association bounds",
    )
    p.add_argument(
        "--defer-full-search",
        action="store_true",
        help="Retry on a new frame before escalating to a full-field component search",
    )
    p.add_argument(
        "--bean-workers",
        type=int,
        choices=(1, 2, 3),
        default=1,
        help="Bounded parallelism for multiple beans on the same frame",
    )
    p.add_argument(
        "--parallel-views",
        action="store_true",
        help="Compute independent left and right views concurrently",
    )
    p.add_argument(
        "--rectangular-entry",
        action="store_true",
        help="Trial tracking a complete observed silhouette earlier",
    )
    p.add_argument("--release-ms", type=float, default=20)
    p.add_argument("--lead-ms", type=float, default=4)
    p.add_argument(
        "--station-journal",
        type=Path,
        help="Abort if the local station has an active job",
    )
    options = p.parse_args()
    if options.probe_recovery and (
        not (options.paced or options.model_clock)
        or options.kernel != "region"
        or options.audit
        or options.confirmed_only
    ):
        p.error(
            "--probe-recovery scores first-pair measurements from tentative hits and needs a replay clock"
        )
    if options.require_zero_misses and not options.paced:
        p.error("--require-zero-misses requires --paced")
    if (
        options.release_ms < 0
        or options.lead_ms < 0
        or (options.frames is not None and options.frames <= 0)
    ):
        p.error("Negative timing or nonpositive frame limits are invalid")
    if options.kernel == "full" and options.bean_workers != 1:
        p.error("The reference full-feature worker accepts only one bean at once")
    result = run(options)
    checks = {
        "nonempty_confirmed_population": result["confirmed"] > 0,
        "expected_confirmed_count": options.expected_confirmed is None
        or result["confirmed"] == options.expected_confirmed,
        "all_reference_identities_preserved": not any(
            result[k]
            for k in (
                "reference_tracks_without_confirmed_match",
                "reference_tracks_split",
                "confirmed_tracks_merged",
            )
        ),
        "every_confirmed_track_has_both_properties": result["confirmed_with_pair"]
        == result["confirmed"],
        "all_compared_values_match": result["reference_compared"] > 0
        and result["parity_differences"] == 0,
    }
    if options.paced:
        checks["every_confirmed_decision_on_time"] = (
            result["confirmed_timely"] == result["confirmed"]
        )
        checks["every_confirmed_decision_has_fresh_observation"] = (
            result["timely_with_observed_prediction_age_at_most_30ms"]
            == result["confirmed"]
        )
    result["checks"] = checks
    options.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(
        {
            k: result[k]
            for k in (
                "frames",
                "confirmed",
                "confirmed_with_pair",
                "confirmed_timely",
                "parity_differences",
                "parity_max_L_left_L_right_area",
            )
        }
    )
    if options.require_zero_misses and not all(checks.values()):
        raise SystemExit(1)
