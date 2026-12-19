"""Local BeanoScope instrument server with an opt-in, bounded S3 sweep adapter."""

import argparse
import base64
import csv
import hashlib
import io
import ipaddress
import json
import math
import secrets
import signal
import socket
import struct
import threading
import time
import zlib
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
from optics import Settings, cell_statistics
from sources import CAMERAS, IMX296_SWEEP_MAX_FPS, Acquisition, Archive, Diagnostic, Simulation
from store import Store
from sweep import characteristics, prepare, reduce_exposures, simulate

BASE = Path(__file__).resolve().parent
VERSION = "1.0"
CODE_ID = hashlib.sha256(
    b"".join(
        p.read_bytes()
        for p in sorted(BASE.glob("*.py")) + sorted((BASE / "static").glob("*"))
    )
).hexdigest()
STATIC = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/scope.js": ("scope.js", "text/javascript"),
}


def clean(v):
    if isinstance(v, np.ndarray):
        return clean(v.tolist())
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def preview_png(pixels):
    """Encode the small linear display preview without touching quantitative data."""

    def chunk(name, data):
        return (
            struct.pack(">I", len(data))
            + name
            + data
            + struct.pack(">I", zlib.crc32(name + data))
        )

    rows = np.pad(pixels, ((0, 0), (1, 0))).tobytes()  # one PNG filter byte per row
    header = struct.pack(">IIBBBBB", pixels.shape[1], pixels.shape[0], 8, 0, 0, 0, 0)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 1))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


def label(data, key, default, limit):
    v = data.get(key, default)
    if not isinstance(v, str) or len(v) > limit:
        raise ValueError(f"Invalid {key}")
    return v.strip() or default


def equipment_record(body):
    value = body.get("equipment", {})
    if (
        not isinstance(value, dict)
        or len(value) > 30
        or any(
            len(k) > 40 or not isinstance(v, str) or len(v) > 150
            for k, v in value.items()
        )
    ):
        raise ValueError("Invalid equipment record")
    return value


class Instrument:
    def __init__(self, source, root, camera_factory=None, optical_config=None, allow_lamps=False, sweep_cameras=None):
        self.acq = Acquisition(source, Settings())
        self.store = Store(root)
        self.lock = threading.RLock()
        self.ref = None
        self.refid = None
        self.refsig = None
        self.baseline = None
        self.baseline_token = None
        self.baseid = None
        self.basesig = None
        self.task = {"state": "idle"}
        self.abort = threading.Event()
        self.worker = None
        self.session = secrets.token_hex(24)
        self.optical_config = optical_config
        self.sweep_cameras = sweep_cameras
        self.allow_lamps = allow_lamps
        self.prepared = None
        self.active_optical = None
        self.browser_deadline = 0
        self.camera_factory = camera_factory
        self.generation = 0
        self.mode_message = ""
        self.live_deadline = None
        self.monitor_stop = None
        self.sim_settings = self.acq.s

    def mode(self):
        return {
            "switchable": self.camera_factory is not None,
            "s3_sweeps": self.optical_config is not None,
            "illuminated_sweeps": self.allow_lamps,
            "sweep_camera": {
                "name": self.sweep_cameras.profile["name"] if self.sweep_cameras else "Installed IMX296 pair",
                "max_fps": self.sweep_cameras.max_fps if self.sweep_cameras else IMX296_SWEEP_MAX_FPS,
                "shutter_delay": self.sweep_cameras.profile["shutter_delay"] if self.sweep_cameras else 0,
                "shutter_extra": self.sweep_cameras.profile["shutter_extra"] if self.sweep_cameras else 14.26,
            },
            "source_generation": self.generation,
            "source": self.acq.source.kind,
            "message": self.mode_message,
            "remaining_s": max(0, math.ceil(self.live_deadline - time.monotonic()))
            if self.live_deadline is not None else None,
        }

    def change_source(self, acq):
        self.prepared = None
        self.acq = acq
        self.generation += 1
        self.ref = self.refid = self.refsig = None
        self.baseline = self.baseid = self.basesig = self.baseline_token = None
        self.task = {"state": "idle"}

    def end_live(self, reason):
        if self.live_deadline is None:
            return
        self.monitor_stop.set()
        self.live_deadline = None
        try:
            self.acq.source.close()
        except Exception as exc:
            reason = f"Camera restoration needs attention: {exc}"
        self.change_source(Acquisition(Simulation(), self.sim_settings))
        self.mode_message = reason

    def watch_live(self, source, stop):
        # The reservation expires even if all browsers disconnect or stop polling.
        while not stop.wait(.4):
            with self.lock:
                if self.acq.source is not source:
                    return
                code = source.child.poll()
                if code is not None or self.acq.error or time.monotonic() >= self.live_deadline:
                    reason = self.acq.error or (
                        "Live camera capture ended. Check camera triggers before starting again."
                        if code not in (0, None) else "Live camera session finished."
                    )
                    self.end_live(reason)
                    return

    def switch_mode(self, body):
        if self.camera_factory is None:
            raise ValueError("This instrument has a fixed acquisition source.")
        mode = body.get("mode")
        if mode == "simulation":
            self.end_live("Live camera session ended by operator.")
        elif mode == "live":
            if self.live_deadline is not None:
                return self.settings()
            if self.worker and self.worker.is_alive():
                raise ValueError("Finish the current simulated sweep before opening the cameras.")
            if body.get("isolated") is not True:
                raise ValueError("Confirm physical isolation of the feeder and valves.")
            duration = body.get("duration", 60)
            if type(duration) is not int or not 3 <= duration <= 600:
                raise ValueError("Choose a camera session of 3 to 600 seconds.")
            self.sim_settings = self.acq.s
            try:
                source = self.camera_factory(duration)
                try:
                    acq = Acquisition(source, Settings(average=2))
                except Exception:
                    source.close()
                    raise
            except Exception as exc:
                raise ValueError(f"Could not start the cameras: {exc}") from exc
            self.change_source(acq)
            self.mode_message = ""
            self.live_deadline = time.monotonic() + duration
            self.monitor_stop = threading.Event()
            threading.Thread(target=self.watch_live, args=(source, self.monitor_stop), daemon=True).start()
        else:
            raise ValueError("Choose Live or Simulation.")
        return self.settings()

    def metadata(self):
        s = asdict(self.acq.s)
        if self.acq.source.kind != "simulation":
            s = {k: s[k] for k in ("cols", "rows", "roi", "average")}
        return {
            "version": VERSION,
            "source_code_sha256": CODE_ID,
            "settings": s,
            "source": self.acq.source.kind,
            "cameras": self.acq.source.info,
            "signature": self.acq.signature(),
            "scope_can_drive_outputs": False,
            "external_output_state": None,
        }

    def settings(self):
        return dict(
            **self.metadata(),
            csrf=self.session,
            mode=self.mode(),
            job=self.task,
            reference=self.refid,
            baseline=self.baseid,
        )

    def live(self):
        frames = self.acq.sample()
        sig = self.acq.signature()
        response = {}
        for k, f in frames.items():
            out = dict(f, preview=preview_png(f["preview"]))
            if self.ref is not None and self.refsig == sig:
                out["difference"] = np.where(
                    f["sat"][..., None] > 0, np.nan, f["grid"] - self.ref[k]
                )
            if self.baseline is not None and self.basesig == sig:
                out["corrected"] = np.where(
                    f["sat"][..., None] > 0, np.nan, f["grid"] - self.baseline[k]
                )
                if f["variation"] is not None:
                    noise = f["variation"][..., 1]
                    out["snr_green"] = np.divide(
                        out["corrected"][..., 1],
                        noise,
                        out=np.full_like(noise, np.nan),
                        where=noise > 0,
                    )
            response[k] = out
        return {
            "source": self.acq.source.kind,
            "cameras": response,
            "mode": self.mode(),
            "job": self.task,
            "reference": self.refid if self.refsig == sig else None,
            "baseline": self.baseid if self.basesig == sig else None,
        }

    def configure(self, body):
        s = Settings.parse(body)
        if self.acq.source.kind != "simulation":
            change = {k for k, v in asdict(s).items() if v != getattr(self.acq.s, k)}
            if change - {"roi", "average", "rows", "cols"}:
                raise ValueError("Real camera settings are fixed for this session")
        self.baseline_token = None
        self.acq.reset(s)
        return self.settings()

    def begin_baseline(self, body):
        kind = body.get("kind")
        if kind not in ("dark", "ambient") or body.get("confirmed") is not True:
            raise ValueError("Confirm the physical baseline condition first")
        if self.acq.source.kind == "recorded RAW":
            raise ValueError(
                "A replay cannot establish fresh dark or ambient conditions"
            )
        self.acq.reset(self.acq.s)
        self.baseline_token = (kind, secrets.token_hex(16))
        return {"token": self.baseline_token[1]}

    def capture(self, body):
        role = body.get("kind", "reference")
        if role not in ("reference", "ambient", "dark"):
            raise ValueError("Invalid capture type")
        if self.acq.source.kind == "simulation" and (
            (role == "ambient" and self.acq.s.bank != "off")
            or (role == "dark" and self.acq.s.bank != "covered")
        ):
            raise ValueError(
                "Select Banks off for ambient or Lens covered for dark first"
            )
        if role != "reference" and body.get("confirmed") is not True:
            raise ValueError("Confirm the baseline acquisition condition")
        if (
            role != "reference"
            and self.acq.source.kind != "simulation"
            and (
                self.acq.source.kind == "recorded RAW"
                or self.baseline_token != (role, body.get("token"))
            )
        ):
            raise ValueError("Start a fresh baseline after confirming conditions")
        frames = self.acq.sample()
        if len(frames) != 2 or any(
            f["stale"] or f["window"] < self.acq.s.average for f in frames.values()
        ):
            raise ValueError(
                "Wait for a full, fresh averaging window from both cameras"
            )
        if self.acq.source.kind == "diagnostic RAW" and any(
            abs(left[3] - right[3]) > 5000
            for left, right in zip(self.acq.windows["CamL"], self.acq.windows["CamR"])
        ):
            raise ValueError(
                "Camera timestamps exceed the 5 µs pairing gate; wait for a paired reading"
            )
        meta = self.metadata()
        meta["equipment"] = equipment_record(body)
        meta["frames"] = {
            k: {
                n: f[n]
                for n in (
                    "sequence",
                    "timestamp_ns",
                    "window",
                    "skipped_sequences",
                    "metrics",
                )
            }
            for k, f in frames.items()
        }
        arrays = {k: f["grid"] for k, f in frames.items()}
        for k, f in frames.items():
            arrays[k + "_saturation"] = f["sat"]
            arrays[k + "_preview"] = f["preview"]
            s = self.acq.s
            summary = [
                [
                    cell_statistics(self.acq.raw[k], s.rows, s.cols, i, j)
                    for j in range(s.cols)
                ]
                for i in range(s.rows)
            ]
            for name in ("mean", "median", "p05", "p95", "sd", "pixel_count"):
                arrays[k + "_last_" + name] = np.array(
                    [[stat[name] for stat in row] for row in summary]
                )
            arrays[k + "_frame_ids"] = np.array(
                [(v[2], v[3]) for v in self.acq.windows[k]], dtype=np.int64
            )
            if f["variation"] is not None:
                arrays[k + "_sd"] = f["variation"]
        key = self.store.save(
            role,
            label(body, "name", role.title(), 120),
            label(body, "notes", "", 3000),
            meta,
            arrays,
        )
        self.use(key)
        if role != "reference":
            self.baseline_token = None
        return {"id": key}

    def use(self, key):
        item = self.store.get(key)
        m = item["metadata"]
        if item["kind"] == "sweep" or m["signature"] != self.acq.signature():
            raise ValueError(
                "Source, fixed capture settings or measurement grid differ from this experiment"
            )
        with self.store.arrays(key) as a:
            grids = {
                k: np.where(a[k + "_saturation"][..., None] > 0, np.nan, a[k])
                for k in CAMERAS
            }
        if item["kind"] == "reference":
            self.ref, self.refid, self.refsig = grids, key, m["signature"]
        else:
            self.baseline, self.baseid, self.basesig = grids, key, m["signature"]
        return {"id": key}

    def optical_status(self):
        from urllib.error import HTTPError
        from urllib.request import urlopen

        if not self.optical_config:
            return {
                "supported": False,
                "message": "S3 acquisition is not configured on this host.",
            }
        url = json.loads(self.optical_config.read_text())["controller_url"].rstrip("/")
        try:
            with urlopen(url + "/api/optics/status", timeout=2) as r:
                status = json.load(r)
            if status.get("connected") is False:
                status["message"] = (
                    "S3 disconnected. Check its USB connection in the Waveform Controller."
                )
            elif not status["supported"]:
                status["message"] = (
                    "S3 optical firmware is required. Installed: "
                    + str(status.get("firmware"))
                )
            elif status["busy"]:
                status["message"] = (
                    "Release control in the owning application before arming."
                )
            return status
        except HTTPError as exc:
            if exc.code == 404:
                try:
                    with urlopen(url + "/api/state", timeout=2) as r:
                        connection = json.load(r)["connection"]
                    return {
                        "supported": False,
                        "connected": connection["connected"],
                        "firmware": connection.get("firmware"),
                        "message": "Waveform Controller optical adapter update pending. "
                        + (
                            "S3 connected"
                            if connection["connected"]
                            else "S3 disconnected"
                        )
                        + " · last reported firmware "
                        + str(connection.get("firmware") or "unknown"),
                    }
                except (OSError, KeyError, ValueError):
                    pass
            return {
                "supported": False,
                "message": "Unable to read Waveform Controller optical status.",
            }
        except (OSError, KeyError, ValueError):
            return {
                "supported": False,
                "message": "The Waveform Controller optical interface is unavailable.",
            }

    def prepare_optical(self, body):
        from physical_sweep import plan, station_limits

        if self.optical_config is None or self.acq.source.kind != "simulation":
            raise ValueError(
                "End external live viewing and release the Waveform Controller first."
            )
        if self.worker and self.worker.is_alive():
            raise ValueError("An experiment is already running.")
        if body.get("purpose") not in ("camera_only", "electrical", "illuminated"):
            raise ValueError("Choose the physical test configuration.")
        if body["purpose"] == "illuminated" and not self.allow_lamps:
            raise ValueError(
                "Commission electrical timing before enabling illuminated sweeps at this station."
            )
        status = self.optical_status()
        if not status["supported"] or status.get("connected") is False or status["busy"]:
            raise ValueError(status.get("message") or "The optical controller is unavailable or busy.")
        if self.sweep_cameras:
            body = {**{k: self.sweep_cameras.profile[k] for k in ("shutter_delay", "shutter_extra")}, **body}
        settings, p, times, duration, period = plan(body, station_limits(status, self.sweep_cameras))
        label(body, "name", "S3 optical timing sweep", 120)
        equipment_record(body)
        token = secrets.token_hex(24)
        self.prepared = (token, time.monotonic() + 90, body)
        return {
            "token": token,
            "points": len(times),
            "bursts": (len(times) + 1) * p["repeats"],
            "period_us": period,
            "lamp_us": 0 if body["purpose"] == "camera_only" else settings.pulse,
            "lamp_hz": 0 if body["purpose"] == "camera_only" else 1e6 * p["lamp_multiplier"] / period,
            "lamp_edges_per_burst": 0 if body["purpose"] == "camera_only" else (p["frames"] + 1) * p["lamp_multiplier"],
            "estimated_exposure_us": duration,
        }

    def start_optical(self, body):
        from physical_sweep import acquire

        if (
            not self.prepared
            or self.prepared[0] != body.get("token")
            or time.monotonic() > self.prepared[1]
        ):
            raise ValueError("Prepare a fresh physical sweep.")
        if body.get("armed") is not True or self.acq.source.kind != "simulation":
            raise ValueError("Physical setup confirmation is required.")
        if self.worker and self.worker.is_alive():
            raise ValueError("An experiment is already running.")
        token, _, request = self.prepared
        self.prepared = None
        self.active_optical = token
        self.browser_deadline = time.monotonic() + 10
        deadline = time.monotonic() + 600
        self.abort.clear()

        def cancelled():
            return self.abort.is_set() or time.monotonic() > min(
                deadline, self.browser_deadline
            )

        def progress(done, total):
            self.task = {
                "state": "acquiring",
                "source": "S3",
                "done": done,
                "total": total,
            }

        def run():
            try:
                meta, arrays = acquire(
                    self.optical_config, request, cancelled, progress, **({"rig": self.sweep_cameras} if self.sweep_cameras else {})
                )
                if cancelled():
                    raise InterruptedError()
                meta.update(
                    version=VERSION,
                    source_code_sha256=CODE_ID,
                    equipment=equipment_record(request),
                )
                name = label(request, "name", "S3 optical timing sweep", 120)
                key = self.store.save(
                    "sweep", name, label(request, "notes", "", 3000), meta, arrays
                )
                self.task = {"state": "complete", "id": key, "source": "S3"}
            except InterruptedError:
                self.task = {"state": "stopped", "source": "S3"}
            except Exception as exc:
                self.task = {"state": "failed", "error": str(exc), "source": "S3"}
            finally:
                self.active_optical = None

        progress(0, 0)
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        return self.task

    def start(self, body):
        if self.acq.source.kind != "simulation":
            raise ValueError(
                "Physical timing sweeps require commissioned trigger IDs and bounded lamp sequences"
            )
        if self.worker and self.worker.is_alive():
            raise ValueError("An experiment is already running")
        s = Settings.parse(asdict(self.acq.s) | {"exposure": body.get("exposure", 500), "hz": body.get("hz", self.acq.s.hz)})
        p, t, _T = prepare(s, body.get("sweep", {}))
        name = label(body, "name", "Optical timing sweep", 120)
        notes = label(body, "notes", "", 3000)
        equipment = equipment_record(body)
        self.abort.clear()
        self.task = {
            "state": "acquiring",
            "done": 0,
            "total": len(t) * p["frames"] * p["repeats"],
        }

        def run():
            try:

                def progress(a, b):
                    self.task = {"state": "acquiring", "done": a, "total": b}

                m, arrays = simulate(s, p, progress, self.abort.is_set)
                if self.abort.is_set():
                    raise InterruptedError()
                m.update(
                    version=VERSION,
                    source_code_sha256=CODE_ID,
                    equipment=equipment,
                    camera_model="synthetic grid-integrating Bayer regions",
                    firmware=None,
                )
                self.task = {"state": "saving"}
                key = self.store.save("sweep", name, notes, m, arrays)
                self.task = {"state": "complete", "id": key}
            except InterruptedError:
                self.task = {"state": "stopped"}
            except Exception as exc:  # noqa: BLE001 -- publish terminal worker failures
                self.task = {"state": "failed", "error": str(exc)}

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        return self.task

    def reprocess(self, body):
        key = body["id"]
        item = self.store.get(key)
        if item["kind"] != "sweep":
            raise ValueError("Select a sweep to reprocess")
        width = body.get("smooth")
        if type(width) is not int or width not in (1, 3, 5, 7, 9):
            raise ValueError("Invalid slope-fit window")
        m = item["metadata"]
        p = m["sweep"] | {"smooth": width}
        with self.store.arrays(key) as old:
            arrays = {
                k: old[k]
                for k in (
                    "time",
                    "requested_time",
                    "raw",
                    "baseline",
                    "saturated",
                    "event_ids",
                    "jitter_truth_us",
                    "burst_frame_records",
                ) if k in old
            }
        arrays.update(
            reduce_exposures(
                arrays["time"],
                arrays["raw"],
                arrays["baseline"],
                arrays["saturated"],
                p,
            )
        )
        m.update(
            sweep=p,
            reprocessed_from=key,
            analysis_version=VERSION,
            analysis_code_sha256=CODE_ID,
        )
        return {
            "id": self.store.save(
                "sweep",
                label(body, "name", item["name"] + " (reprocessed)", 150),
                item["notes"],
                m,
                arrays,
            )
        }


def selection(row, col, rows, cols):
    if (row, col) == (-1, -1):
        return None
    if not (0 <= row < rows and 0 <= col < cols):
        raise ValueError("Selected cell outside grid")
    return row, col


def curve(store, key, cam, row, col, channel):
    item = store.get(key)
    if item["kind"] != "sweep" or cam not in (0, 1) or channel not in (0, 1, 2):
        raise ValueError("Choose a sweep, camera and channel")
    result = {}
    with store.arrays(key) as a:
        t = a["time"]
        result["time"] = t
        for name in ("energy", "energy_se", "slope", "slope_se", "smooth", "smooth_se"):
            if name not in a:
                continue
            field = a[name][:, cam, :, :, channel]
            cell = selection(row, col, *field.shape[1:])
            if cell is not None:
                result[name] = field[:, row, col]
            # Common frame jitter/drift correlates regions; use conservative upper SE bound.
            else:
                result[name] = field.mean(axis=(1, 2))
        if "smooth" in result:
            result["metrics"] = characteristics(
                t, result["smooth"], item["metadata"]["settings"]["pulse"]
            )
    return result


class Http(BaseHTTPRequestHandler):
    server_version = "BeanoScope/1"

    def log_message(self, fmt, *args):
        if args and " /api/live " in str(args[0]):
            return
        super().log_message(fmt, *args)

    def deliver(self, blob, mime, status=200, attachment=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
        )
        if attachment:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{attachment}"'
            )
        self.end_headers()
        self.wfile.write(blob)

    def json(self, result, status=200):
        self.deliver(
            json.dumps(clean(result), allow_nan=False, separators=(",", ":")).encode(),
            "application/json",
            status,
        )

    def route(self, post):
        u = urlsplit(self.path)
        p = u.path
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        inst = self.server.instrument
        store = inst.store
        if not post:
            if p in STATIC:
                name, mime = STATIC[p]
                return self.deliver((BASE / "static" / name).read_bytes(), mime)
            if p == "/api/optical/status":
                return self.json(inst.optical_status())
            if p == "/api/hardware":
                from status import hardware_status

                return self.json(hardware_status())
            if p in ("/api/settings", "/api/mode"):
                with inst.lock:
                    result = inst.settings() if p == "/api/settings" else inst.mode()
                return self.json(result)
            if p == "/api/live":
                with inst.lock:
                    result = inst.live()
                return self.json(result)
            if p == "/api/cell":
                k = q.get("cam", "CamL")
                with inst.lock:
                    if k not in inst.acq.raw:
                        raise ValueError("No current camera frame")
                    s = inst.acq.s
                    result = cell_statistics(
                        inst.acq.raw[k], s.rows, s.cols, int(q["row"]), int(q["col"])
                    )
                    result["sequence"] = inst.acq.last[k][0]
                return self.json(result)
            if p == "/api/job":
                return self.json(inst.task)
            if p == "/api/history":
                return self.json(store.list(q.get("q", "")))
            key = q.get("id", "")
            if p == "/api/experiment":
                return self.json(store.get(key))
            if p == "/api/npz":
                store.get(key)
                return self.deliver(
                    (store.root / (key + ".npz")).read_bytes(),
                    "application/octet-stream",
                    attachment=key + ".npz",
                )
            if p in ("/api/curve", "/api/csv"):
                r = curve(
                    store,
                    key,
                    *[
                        int(q.get(k, d))
                        for k, d in [
                            ("cam", 0),
                            ("row", -1),
                            ("col", -1),
                            ("channel", 1),
                        ]
                    ],
                )
                if p == "/api/curve":
                    return self.json(r)
                b = io.StringIO()
                w = csv.writer(b)
                keys = [k for k in r if k != "metrics"]
                w.writerow(["time_us" if k == "time" else k for k in keys])
                w.writerows(zip(*(r[k] for k in keys)))
                return self.deliver(
                    b.getvalue().encode(), "text/csv", attachment="waveform.csv"
                )
            if p == "/api/map":
                with store.arrays(key) as a:
                    name = q.get("field", "smooth")
                    if name not in ("smooth", "energy", "slope") or name not in a:
                        raise ValueError("Map unavailable")
                    field = a[name]
                    i = int(q.get("i", 0))
                    ch = int(q.get("channel", 1))
                    if not (0 <= i < len(field) and 0 <= ch < 3):
                        raise ValueError("Invalid map index")
                    return self.json(
                        {"grid": field[i, :, :, :, ch], "time": float(a["time"][i])}
                    )
            if p == "/api/banks":
                ids = [q[n] for n in ("a", "b", "both", "ambient")]
                if len(set(ids)) != 4:
                    raise ValueError("Select four different measurements")
                items = [store.get(key) for key in ids]
                if [i["kind"] for i in items] != [
                    "reference",
                    "reference",
                    "reference",
                    "ambient",
                ]:
                    raise ValueError(
                        "Choose three illumination references and an ambient baseline"
                    )
                if len({i["metadata"]["signature"] for i in items}) != 1:
                    raise ValueError("Fixed camera settings, field or source differ")
                if items[0]["metadata"]["source"] == "simulation" and [
                    i["metadata"]["settings"]["bank"] for i in items
                ] not in (
                    ["neutral", "cool", "both", "off"],
                    ["cool", "neutral", "both", "off"],
                ):
                    raise ValueError(
                        "Choose one neutral, one cool and one combined reference"
                    )
                arrays = []
                for key in ids:
                    with store.arrays(key) as a:
                        arrays.append(
                            np.stack(
                                [
                                    np.where(
                                        a[k + "_saturation"][..., None] > 0,
                                        np.nan,
                                        a[k],
                                    )
                                    for k in CAMERAS
                                ]
                            )
                        )
                residual = arrays[2] - (arrays[0] + arrays[1] - arrays[3])
                return self.json(
                    {
                        "residual": residual,
                        "unit": "DN",
                        "source": items[0]["metadata"]["source"],
                    }
                )
            if p == "/api/snapshot":
                item = store.get(key)
                if item["kind"] == "sweep":
                    raise ValueError("Select a spatial measurement")
                with store.arrays(key) as a:
                    return self.json(
                        {
                            k: {
                                "grid": a[k],
                                "sat": a[k + "_saturation"],
                                "preview": preview_png(a[k + "_preview"]),
                            }
                            for k in CAMERAS
                        }
                    )
            return self.json({"error": "Unknown resource"}, 404)
        if (
            self.headers.get("X-Scope-Token") != inst.session
            or self.headers.get_content_type() != "application/json"
        ):
            return self.json({"error": "Open the instrument page and retry"}, 403)
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            return self.json({"error": "Different origin"}, 403)
        n = int(self.headers.get("Content-Length", "0"))
        if not 0 < n <= 16384:
            raise ValueError("Invalid request size")
        body = json.loads(self.rfile.read(n))
        if not isinstance(body, dict):
            raise TypeError("Expected a JSON object")
        with inst.lock:
            if inst.camera_factory and self.headers.get("X-Scope-Generation") != str(inst.generation):
                return self.json({"error": "Camera mode changed. Refresh this page and retry."}, 409)
            if p == "/api/mode":
                result = inst.switch_mode(body)
            elif p == "/api/settings":
                result = inst.configure(body)
            elif p == "/api/baseline/start":
                result = inst.begin_baseline(body)
            elif p == "/api/capture":
                result = inst.capture(body)
            elif p == "/api/reprocess":
                result = inst.reprocess(body)
            elif p == "/api/use":
                result = inst.use(body["id"])
            elif p == "/api/optical/prepare":
                result = inst.prepare_optical(body)
            elif p == "/api/optical/start":
                result = inst.start_optical(body)
            elif p == "/api/optical/stop":
                token = body.get("token")
                if inst.active_optical and (token is None or token == inst.active_optical):
                    inst.abort.set()
                    result = {"state":"stop requested"}
                else:
                    result = {"state":"no matching physical sweep"}
            elif p == "/api/optical/attending":
                if not inst.active_optical or inst.active_optical != body.get("token"):
                    raise ValueError("Physical sweep is no longer active")
                if time.monotonic() >= inst.browser_deadline:
                    inst.abort.set()
                    raise ValueError("Operator heartbeat expired")
                inst.browser_deadline = time.monotonic()+10
                result = {"attended":True}
            elif p == "/api/sweep":
                result = inst.start(body)
            elif p == "/api/stop":
                inst.abort.set()
                result = {"state": "stop requested"}
            elif p == "/api/edit":
                store.edit(
                    body["id"],
                    label(body, "name", "Experiment", 120),
                    label(body, "notes", "", 3000),
                )
                result = {"saved": True}
            else:
                return self.json({"error": "Unknown resource"}, 404)
        self.json(result)

    def dispatch(self, post=False):
        try:
            host = urlsplit("//" + self.headers.get("Host", "")).hostname
            if host not in self.server.allowed_hosts:
                return self.json({"error": "Unrecognised instrument address"}, 403)
            self.route(post)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except KeyError as exc:
            self.json({"error": str(exc)}, 404)
        except (ValueError, TypeError, OSError) as exc:
            self.json({"error": str(exc)}, 422)

    do_GET = dispatch

    def do_POST(self):
        self.dispatch(True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bind", default="127.0.0.1", help="Loopback or a specific private LAN address"
    )
    parser.add_argument("--port", type=int, default=8094)
    parser.add_argument("--data", type=Path, default=BASE / "data")
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--archive", type=Path, help="Replay a FastCap recording")
    g.add_argument("--live", nargs=2, type=Path, metavar=("LEFT_SHM", "RIGHT_SHM"))
    g.add_argument(
        "--cameras",
        action="store_true",
        help="Open a bounded isolated native camera acquisition",
    )
    g.add_argument("--web-cameras", action="store_true", help="Start in simulation and allow bounded camera sessions from the WebGUI")
    parser.add_argument("--illuminated-sweeps", action="store_true",
                        help="Enable explicitly armed illuminated S3 sweeps after electrical commissioning")
    parser.add_argument("--sweep-camera-profile", type=Path,
                        help="Commissioned V4L2 stereo mode for S3 optical sweeps")
    parser.add_argument("--pack", type=Path)
    parser.add_argument(
        "--machine-config",
        type=Path,
        default=BASE.parent / "var/machine-jobs/config.json",
    )
    parser.add_argument("--valves-and-feed-isolated", action="store_true")
    parser.add_argument("--duration", type=int, default=300)
    parser.add_argument(
        "--acquisition-note",
        default="",
        help="Fixed external timing, lens and approved lamp configuration",
    )
    a = parser.parse_args()
    ip = ipaddress.ip_address(a.bind)
    if ip.version != 4 or not ip.is_private or ip.is_unspecified or ip.is_multicast:
        parser.error("Bind a specific local IPv4 address")
    if a.cameras or a.live:
        if not a.pack or not a.acquisition_note or not a.valves_and_feed_isolated:
            parser.error(
                "Diagnostic mode requires a camera pack, acquisition note and physical isolation confirmation"
            )
        if a.cameras:
            from diagnostic import NativeDiagnostic

            src = NativeDiagnostic(
                a.pack, a.machine_config, a.valves_and_feed_isolated, a.duration
            )
        else:
            src = Diagnostic(
                a.pack, a.live, a.machine_config, a.valves_and_feed_isolated
            )
        src.info["operator_acquisition_record"] = a.acquisition_note
    elif a.archive:
        src = Archive(a.archive.resolve())
    else:
        src = Simulation()
    try:
        camera_factory = None
        if a.web_cameras:
            from diagnostic import open_waveform_session
            from functools import partial
            camera_factory = partial(open_waveform_session, a.machine_config)
        sweep_cameras = None
        if a.sweep_camera_profile:
            from sweep_cameras import SweepCameras
            if not a.web_cameras:
                parser.error("--sweep-camera-profile requires --web-cameras")
            sweep_cameras = SweepCameras(a.sweep_camera_profile)
        inst = Instrument(src, a.data, camera_factory, a.machine_config if a.web_cameras else None,
                          allow_lamps=a.web_cameras and a.illuminated_sweeps, sweep_cameras=sweep_cameras)
        with ThreadingHTTPServer((a.bind, a.port), Http) as server:
            server.instrument = inst
            server.allowed_hosts = {a.bind, "localhost", socket.gethostname()}
            signal.signal(
                signal.SIGTERM,
                lambda *unused: (_ for _ in ()).throw(KeyboardInterrupt()),
            )
            print(
                f"BeanoScope · {src.kind} · http://{a.bind}:{server.server_port}",
                flush=True,
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                with inst.lock:
                    inst.camera_factory = None
                    inst.end_live("Instrument stopped.")
                inst.abort.set()
                if inst.worker:
                    inst.worker.join()
    finally:
        src.close()


if __name__ == "__main__":
    main()
