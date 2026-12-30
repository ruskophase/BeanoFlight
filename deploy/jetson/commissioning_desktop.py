#!/usr/bin/env python3
"""On-demand virtual desktop and guarded camera-tool launchers for the Jetson."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import time


REPO = Path(__file__).resolve().parents[2]
WORKSPACE = REPO.parent
STATE = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "beano-commissioning"
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "beano-commissioning"
LABELS = {
    "simulator": "PinkPlane — Simulator",
    "pinkplane": "PinkPlane — Live cameras",
    "tuner": "Camera Tuner",
}


def tool_command(tool: str) -> tuple[list[str], Path]:
    if tool == "tuner":
        return [str(Path.home() / ".local/bin/camera-tuner")], WORKSPACE / "Camera_Tuner"
    directory = WORKSPACE / "pinkplane-align"
    command = [str(directory / ".venv/bin/pinkplane")]
    if tool == "simulator":
        command += ["--simulate", "--hole-min-diameter", "12", "--hole-max-diameter", "50"]
    else:
        calibration = WORKSPACE / "beano_dataset_tools/imx296_calibration"
        command += [
            "--frame-rate", "60",
            "--left-profile", str(calibration / "calibration_profiles/CamL/profile.json"),
            "--right-profile", str(calibration / "calibration_profiles/CamR/profile.json"),
            "--calibration-tool", str(calibration / "calibration_tool.py"),
        ]
    return command, directory


def prepare_web() -> int:
    """Keep the distro client intact and raise its legacy fixed JPEG quality."""
    os.umask(0o077)
    destination = RUNTIME / "web"
    shutil.copytree("/usr/share/novnc", destination, dirs_exist_ok=True)
    rfb = destination / "core/rfb.js"
    source = rfb.read_text()
    legacy = "encs.push(encodings.pseudoEncodingQualityLevel0 + 6);"
    if legacy in source:
        if source.count(legacy) != 1:
            raise RuntimeError("Unexpected packaged noVNC quality configuration")
        rfb.write_text(source.replace(legacy, "encs.push(encodings.pseudoEncodingQualityLevel0 + 9);"))
        print("Commissioning client uses JPEG quality 9; packaged noVNC files unchanged", flush=True)
    return 0


def show_error(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    messagebox.showerror("Beano commissioning", message, parent=root)
    root.destroy()


def run_tool(tool: str) -> int:
    """Keep both admission and single-tool locks until the camera child exits."""
    os.umask(0o077)
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    process = None
    stopping = False

    def stop(signum, _frame):
        nonlocal stopping
        stopping = True
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signum)
            except ProcessLookupError:
                pass

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with ExitStack() as stack:
            lock = stack.enter_context((RUNTIME / "tool.lock").open("a+"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another commissioning tool is open. Close its window first.") from None
            if tool != "simulator":
                from beanoflight.machine_jobs.camera_access import idle_camera_reservation

                config_path = Path(os.environ.get(
                    "BEANO_MACHINE_JOB_CONFIG", str(REPO / "var/machine-jobs/config.json")
                ))
                config = json.loads(config_path.read_text())
                stack.enter_context(idle_camera_reservation(Path(config["data_root"])))
                result = subprocess.run(
                    ["fuser", "-s", "/dev/video0", "/dev/video1"], check=False,
                )
                if result.returncode == 0:
                    raise ValueError("The cameras are already open in another application. Close it first.")
                if result.returncode != 1:
                    raise ValueError("Could not check whether the cameras are free.")
            command, directory = tool_command(tool)
            log_path = STATE / f"{tool}-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}.log"
            log = stack.enter_context(log_path.open("w"))
            if stopping:
                return 0
            process = subprocess.Popen(
                command, cwd=directory, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            print(f"Started {LABELS[tool]}; log: {log_path}", flush=True)
            code = process.wait()
        if code and not stopping:
            show_error(f"{LABELS[tool]} exited with status {code}.\n\nDetails: {log_path}")
        return max(0, code)
    except (OSError, ValueError) as exc:
        if not stopping:
            show_error(str(exc))
        return 1


def launcher() -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Beano commissioning — Jetson")
    root.geometry(f"1000x235+30+{max(20, root.winfo_screenheight() - 275)}")
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Beano commissioning", font=("Sans", 17, "bold")).pack(anchor="w")
    ttk.Label(
        frame,
        text="Camera images, calculations and saved files stay on the Jetson. Close one tool before opening another.",
    ).pack(anchor="w", pady=(5, 12))
    row = ttk.Frame(frame)
    row.pack(anchor="w")
    status = tk.StringVar(value="Ready. Choose a tool above.")
    current = None
    buttons = []

    def launch(tool):
        nonlocal current
        current = subprocess.Popen([
            str(REPO / ".venv/bin/python"), str(Path(__file__).resolve()), "tool", tool,
        ])
        status.set(f"{LABELS[tool]} is open. Close its window to release it.")
        for button in buttons:
            button.configure(state="disabled")

    for tool, label in LABELS.items():
        button = ttk.Button(row, text=label, command=lambda key=tool: launch(key))
        button.pack(side="left", padx=(0, 12))
        buttons.append(button)
    ttk.Label(frame, textvariable=status).pack(anchor="w", pady=(12, 5))
    ttk.Label(
        frame,
        text="PinkPlane uses 60 Hz camera capture. Set matching triggers and illumination in the Waveform Controller.\n"
             "Closing the browser keeps this session open. Close the camera tool before returning to sorting.",
    ).pack(anchor="w")

    def refresh():
        nonlocal current
        if current is not None and current.poll() is not None:
            current = None
            status.set("Ready. Choose a tool above.")
            for button in buttons:
                button.configure(state="normal")
        root.after(500, refresh)

    def close():
        if messagebox.askyesno(
            "Close commissioning desktop?",
            "This closes the tools and releases their camera reservation.\n"
            "Save any calibration work first. External triggers and lamps remain under their own controller.",
            parent=root,
        ):
            subprocess.Popen(["systemctl", "--user", "stop", "beano-commissioning.target"])

    root.protocol("WM_DELETE_WINDOW", close)
    refresh()
    root.mainloop()
    return 0


def desktop() -> int:
    os.umask(0o077)
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    authority = RUNTIME / "Xauthority"
    authority.touch(mode=0o600, exist_ok=True)
    display = os.environ.get("DISPLAY", ":7")
    env = dict(os.environ, DISPLAY=display, XAUTHORITY=str(authority))
    subprocess.run(
        ["xauth", "-f", str(authority), "-"],
        input=f"add {display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n",
        text=True, check=True, stdout=subprocess.DEVNULL,
    )
    children = []
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server = subprocess.Popen([
            "Xtigervnc", display, "-geometry", "1920x1080", "-depth", "24",
            "-localhost", "-rfbport", "5907", "-SecurityTypes", "None",
            "-FrameRate", "10", "-AlwaysShared", "-nolisten", "tcp", "-auth", str(authority),
        ], env=env)
        children.append(server)
        deadline = time.monotonic() + 15
        while True:
            if stopping:
                return 0
            if server.poll() is not None:
                raise RuntimeError("Virtual display failed to start")
            ready = subprocess.run(
                ["xdpyinfo"], env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=2,
            )
            if ready.returncode == 0:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("Virtual display did not become ready")
            time.sleep(0.2)
        subprocess.run(["xsetroot", "-solid", "#202630"], env=env, check=True)
        children.append(subprocess.Popen(["openbox", "--sm-disable"], env=env))
        children.append(subprocess.Popen([
            sys.executable, str(Path(__file__).resolve()), "launcher",
        ], env=env))
        print("Commissioning virtual display ready on :7 (1920×1080, up to 10 display updates/s)", flush=True)
        while not stopping:
            if any(child.poll() is not None for child in children):
                raise RuntimeError("A commissioning desktop component exited")
            time.sleep(0.5)
        return 0
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("desktop", "launcher", "tool", "prepare-web"))
    parser.add_argument("tool", nargs="?", choices=tuple(LABELS))
    args = parser.parse_args()
    if args.command == "prepare-web":
        return prepare_web()
    if args.command == "tool":
        if args.tool is None:
            parser.error("tool requires an application name")
        return run_tool(args.tool)
    return desktop() if args.command == "desktop" else launcher()


if __name__ == "__main__":
    raise SystemExit(main())
