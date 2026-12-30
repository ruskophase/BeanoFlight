import argparse
import json
from pathlib import Path

from .audit import audit
from .regulation import CARRIER_HZ, DEFAULT_TARGET_G, MAX_PWM, MIN_PWM
from .report import report
from .rms_trial import run_rms
from .run import run, schedule

p = argparse.ArgumentParser(
    description="Bean throughput experiments. Use plan for offline preparation, pose for an idle sensor check, and run --arm for feed."
)
sub = p.add_subparsers(dest="action", required=True)
for name in ("plan", "run"):
    s = sub.add_parser(name)
    s.add_argument("stage", choices=("pilot", "direction", "fine", "repeat"))
    s.add_argument(
        "--direction",
        choices=["CW", "CCW"],
        default="CW",
        help="from behind, looking towards the eccentric",
    )
    s.add_argument("--candidates", type=float, nargs="*", default=[])
    s.add_argument("--seed", type=int, default=1)
    if name == "run":
        for flag in ("calibration", "output", "station"):
            s.add_argument("--" + flag, type=Path, required=True)
        for flag in ("operator", "loading"):
            s.add_argument("--" + flag, required=True)
        s.add_argument("--arm", action="store_true")
        s.add_argument("--settle", type=float, default=2)
        s.add_argument("--observe", type=float, default=8)
s = sub.add_parser(
    "rms-trial",
    help="Timed CCW trial with adjustable RMS target, PWM carrier and duty limits",
)
s.add_argument(
    "--target-g",
    type=float,
    default=DEFAULT_TARGET_G,
    help="target three-axis dynamic RMS acceleration in g (default 2.8)",
)
s.add_argument(
    "--duration",
    type=int,
    default=30,
    metavar="SECONDS",
    help="feed duration in whole seconds (default 30, minimum 20 for the comparison window)",
)
s.add_argument(
    "--carrier-hz", type=int, default=CARRIER_HZ, help="vibration PWM carrier in Hz"
)
s.add_argument(
    "--pwm-range",
    type=float,
    nargs=2,
    metavar=("MIN", "MAX"),
    default=(MIN_PWM, MAX_PWM),
    help="running duty limits in percent (default 27 35)",
)
s.add_argument(
    "--initial-pwm",
    type=float,
    help="starting duty in percent within the running limits",
)
s.add_argument(
    "--conveyor-sps",
    type=int,
    default=20,
    help="initial forward conveyor speed (default 20 steps/s)",
)
for flag in ("calibration", "output", "station"):
    s.add_argument("--" + flag, type=Path, required=True)
s.add_argument("--arm", action="store_true")
s = sub.add_parser("audit")
s.add_argument("recording", type=Path)
s.add_argument("start", type=int)
s.add_argument("length", type=int)
s.add_argument("output", type=Path)
s = sub.add_parser("report")
s.add_argument("runs", type=Path, nargs="+")
s.add_argument("--output", type=Path, required=True)
s.add_argument("--near", type=float, default=0.95)
s = sub.add_parser(
    "pose", help="acquire one J9 window with all drive and optical outputs idle"
)
s.add_argument("--station", required=True, type=Path)
s.add_argument("--output", required=True, type=Path)
s = sub.add_parser(
    "fit-mount", help="estimate signed axes from three measured gravity poses"
)
for flag in ("rest", "right-up", "out-up"):
    s.add_argument("--" + flag, required=True, type=Path)
for flag in ("right-angle", "out-angle"):
    s.add_argument("--" + flag, required=True, type=float)
a = p.parse_args()
if a.action == "plan":
    steps = schedule(a.stage, a.candidates, a.seed)
    print(
        f"{a.direction} from behind | 2000 Hz | conveyor forward 20 steps/s | {len(steps)} settings"
    )
    for i, (leg, duty) in enumerate(steps, 1):
        print(f"{i:02}  {leg:9s}  {duty:4.1f}%")
elif a.action == "fit-mount":
    from .sensors import fit_mount

    print(
        json.dumps(
            fit_mount(
                *(json.loads(p.read_text()) for p in (a.rest, a.right_up, a.out_up)),
                a.right_angle,
                a.out_angle,
            ),
            indent=2,
        )
    )
elif a.action == "pose":
    import uuid

    from .run import Controller, verify_idle
    from .sensors import imu_window

    station = json.loads(a.station.read_text())
    ctl = Controller(station["controller_url"], str(uuid.uuid4()))
    verify_idle(ctl, station)
    a.output.mkdir(parents=True, exist_ok=False)
    try:
        ctl.acquire()
        s = imu_window(ctl, a.output, "pose", None)
        print(
            "Stationary mean XYZ (g)",
            s["mean_sensor_g"],
            "dynamic RMS (g)",
            s["vector_ac_rms_g"],
        )
    finally:
        ctl.close()
elif a.action == "rms-trial":
    print(run_rms(a))
elif a.action == "audit":
    audit(a.recording, a.start, a.length, a.output)
elif a.action == "report":
    report(a.runs, a.output, a.near)
else:
    print(run(a))
