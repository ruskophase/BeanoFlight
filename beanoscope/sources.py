"""Source adapters. Opening a reader never sends a serial or controller command."""

import fcntl
import hashlib
import itertools
import json
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path

import numpy as np
from beanofastcap.calibration import decode_payload
from optics import crop_edges, grid_frame, metrics, sim_mosaic

CAMERAS = ("CamL", "CamR")
IMX296_SWEEP_MAX_FPS = 60  # Installed 1456 × 1088 RG10 mode on both cameras


class Simulation:
    kind = "simulation"

    def __init__(self):
        self.index = 0
        self.signature = None
        self.info = {
            "camera_model": "Synthetic Bayer array",
            "cfa": "RGGB",
            "resolution": [256, 192],
            "decoded_white_level": 4095,
            "gain": 1,
            "black_dn": 32,
            "actual_sensor_exposure_us": None,
        }

    def read(self, s):
        crop_edges((192, 256), s)
        if self.signature != s:
            self.signature = s
            self.index = 0
            self.rng = np.random.default_rng(s.seed)
        self.index += 1
        frames = {}
        for cam, key in enumerate(CAMERAS):
            if self.rng.random() >= s.drop:
                frames[key] = (
                    grid_frame(
                        sim_mosaic(s, cam, self.rng, self.index), "RGGB", 4095, s
                    ),
                    self.index,
                    round(self.index * 1e9 / s.hz),
                )
        return frames

    def close(self):
        pass


class RawSource:
    def __init__(self, pack):
        self.profiles = {
            k: json.loads((pack / k / "profile.json").read_text()) for k in CAMERAS
        }
        self.info = {
            k: {
                "camera": v.get("camera"),
                "profile_id": v.get("profile_id"),
                "revision": v.get("revision"),
                "capture_profile": v["capture"],
                "black_level_profile_dn": v["calibration"].get("dark_level_median"),
            }
            for k, v in self.profiles.items()
        }

    def frame(self, key, payload, s):
        prof = self.profiles[key]
        cap = prof["capture"]
        return grid_frame(
            decode_payload(payload, prof), cap["cfa"], cap["decoded_white_level"], s
        )


class Archive(RawSource):
    kind = "recorded RAW"

    def __init__(self, root):
        from beanofastcap.pairing import pair_frames, read_metadata
        from beanofastcap.postprocess import _read_frame_payload

        super().__init__(root / "calibration")
        self.root = root
        self.read_payload = _read_frame_payload
        recording = json.loads((root / "recording.json").read_text())
        streams = [read_metadata(root / "metadata" / f"{k}.csv", k) for k in CAMERAS]
        for key, stream in zip(CAMERAS, streams):
            if any(
                b.sequence <= a.sequence or b.timestamp_ns <= a.timestamp_ns
                for a, b in itertools.pairwise(stream)
            ):
                raise ValueError(
                    f"{key} archive contains duplicate or restarted frame identities"
                )
        gate = recording["plan"]["pair_threshold_us"]
        pairs = pair_frames(*streams, gate)
        self.pairs = pairs.pairs
        if not self.pairs:
            raise ValueError("Archive contains no timestamp-matched camera pairs")
        ctrlfile = root / "controller-start.json"
        state = json.loads(ctrlfile.read_text()) if ctrlfile.exists() else {}
        controller = {k: state.get(k) for k in ("triggers", "strobe", "connection")}
        self.info.update(
            bundle=root.name,
            plan=recording["plan"],
            camera_readbacks=recording["readiness"].get("camera_states"),
            pairing_gate_us=gate,
            unpaired=[len(a) - len(self.pairs) for a in streams],
            trigger_association="stereo timestamps only",
            recorded_controller=controller,
        )
        self.i = 0

    def read(self, s):
        if self.i >= len(self.pairs):
            return {}
        p = self.pairs[self.i]
        self.i += 1
        return {
            k: (
                self.frame(k, self.read_payload(self.root, f), s),
                f.sequence,
                f.timestamp_ns,
            )
            for k, f in zip(CAMERAS, (p.left, p.right))
        }

    def close(self):
        pass


class Diagnostic(RawSource):
    kind = "diagnostic RAW"

    def __init__(self, pack, paths, config, isolated, *, web_session=False):
        from beanoflight.live_source import SharedRawRegion

        if not isolated:
            raise ValueError(
                "Live diagnostics require confirmed physical valve and feeder isolation"
            )
        super().__init__(pack)
        self.lock = None
        self.regions = {}
        try:
            # Open the existing lock file only. A misspelled data root must fail closed.
            root = Path(json.loads(config.read_text())["data_root"])
            if web_session:
                from beanoflight.machine_jobs.camera_access import idle_camera_reservation

                self.lock = idle_camera_reservation(root)
            else:
                self.lock = (root / "service.lock").open("r+")
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            paths = self.prepare_paths(paths)
            self.paths = dict(zip(CAMERAS, paths))
            self.inodes = {}
            for k, path in self.paths.items():
                self.inodes[k] = path.stat().st_ino
                r = SharedRawRegion(path, timeout_seconds=0.5)
                self.regions[k] = r
                cap = self.profiles[k]["capture"]
                if (r.width, r.height, r.stride) != (
                    cap["width"],
                    cap["height"],
                    cap["bytes_per_line"],
                ):
                    raise ValueError(f"{k} RAW geometry differs from camera profile")
            if (
                self.inodes["CamL"] == self.inodes["CamR"]
                and paths[0].stat().st_dev == paths[1].stat().st_dev
            ):
                raise ValueError("Both camera paths point to the same producer")
            self.seq = {}
            self.timestamps = {}
            # Ignore any existing snapshot until that producer delivers another frame.
            for k, r in self.regions.items():
                f = r.latest_after(None)
                if f:
                    self.seq[k] = f.sequence
                    self.timestamps[k] = f.timestamp_ns
            self.info.update(
                trigger_association="Unavailable; fixed-setting spatial measurements only",
                exposure_and_gain="See operator acquisition record; profile controls are nominal",
                sorter_lock="held",
            )
        except BaseException:
            self.close()
            raise

    def prepare_paths(self, paths):
        return paths

    def read(self, s):
        # Copy both seqlocked slots before spending a frame period reducing either image.
        snapshots = {}
        for k, r in self.regions.items():
            if self.paths[k].stat().st_ino != self.inodes[k]:
                raise ValueError(
                    f"{k} producer changed: restart diagnostic acquisition"
                )
            f = r.latest_after(self.seq.get(k))
            if f is None:
                continue
            if f.sequence <= self.seq.get(
                k, -1
            ) or f.timestamp_ns <= self.timestamps.get(k, -1):
                raise ValueError(
                    f"{k} sequence or clock restarted; restart diagnostic acquisition"
                )
            snapshots[k] = f
            self.seq[k] = f.sequence
            self.timestamps[k] = f.timestamp_ns
        return {
            k: (self.frame(k, f.payload, s), f.sequence, f.timestamp_ns)
            for k, f in snapshots.items()
        }

    def close(self):
        for r in self.regions.values():
            r.close()
        if self.lock:
            self.lock.close()


class Acquisition:
    """One shared producer cursor and averaging window for all browser clients."""

    def __init__(self, source, s):
        self.source = source
        self.reset(s)

    def reset(self, s):
        shape = (192, 256) if self.source.kind == "simulation" else None
        for k in CAMERAS:
            cap = {} if shape else self.source.profiles[k]["capture"]
            crop_edges(shape or (cap["height"], cap["width"]), s)
        self.s = s
        self.windows = {k: deque(maxlen=s.average) for k in CAMERAS}
        self.last = {}
        self.gaps = {k: 0 for k in CAMERAS}
        self.updated = 0.0
        self.recent = {}
        self.preview = {}
        self.error = None
        self.raw = {}
        self.fps = {}

    def sample(self):
        now = time.monotonic()
        if self.error:
            raise ValueError(self.error)
        if now - self.updated >= 0.20:
            try:
                new = self.source.read(self.s)
            except Exception as exc:
                self.error = f"Acquisition stopped: {exc}"
                raise ValueError(self.error) from exc
            self.updated = now
            for k, ((grid, sat, preview, raw), seq, ts) in new.items():
                prev = self.last.get(k)
                if prev:
                    if now - prev[2] > 1.5:
                        self.windows[k].clear()
                    self.gaps[k] += max(0, seq - prev[0] - 1)
                    self.fps[k] = (
                        (seq - prev[0]) * 1e9 / (ts - prev[1]) if ts > prev[1] else None
                    )
                self.last[k] = (seq, ts, now)
                self.windows[k].append((grid, sat, seq, ts))
                m = np.array([v[0] for v in self.windows[k]])
                variation = m.std(axis=0, ddof=1) if len(m) > 1 else None
                self.recent[k] = (
                    m.mean(axis=0),
                    np.mean([v[1] for v in self.windows[k]], axis=0),
                    variation,
                )
                self.preview[k] = preview
                self.raw[k] = raw
        return {
            k: {
                "grid": grid,
                "sat": sat,
                "variation": var,
                "preview": self.preview[k],
                "metrics": metrics(grid, sat, var),
                "sequence": self.last[k][0],
                "timestamp_ns": self.last[k][1],
                "age_s": round(now - self.last[k][2], 2),
                "stale": now - self.last[k][2] > 1.5,
                "window": len(self.windows[k]),
                "source_rate_hz": self.fps.get(k),
                "skipped_sequences": self.gaps[k],
            }
            for k, (grid, sat, var) in self.recent.items()
        }

    def signature(self):
        # Bank positioning and lamp setup are the variables under comparison.
        s = asdict(self.s)
        cfg = {k: s[k] for k in ("cols", "rows", "roi", "average")}
        if self.source.kind == "simulation":
            cfg.update(
                {
                    k: s[k]
                    for k in (
                        "exposure",
                        "offset",
                        "hz",
                        "pulse",
                        "ambient",
                        "shutter_extra",
                        "shutter_delay",
                    )
                }
            )
        encoded = json.dumps([self.source.kind, self.source.info, cfg], sort_keys=True)
        return hashlib.sha256(encoded.encode()).hexdigest()
