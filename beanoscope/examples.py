"""Seed reproducible examples into the same store as the WebGUI. No device access."""

import argparse
import time
from dataclasses import asdict, replace
from pathlib import Path

from app import BASE, Instrument
from optics import Settings
from sources import Archive, Simulation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=BASE / "data")
    parser.add_argument(
        "--archive",
        type=Path,
        help="Optionally add an actual paired RAW snapshot from a local FastCap bundle",
    )
    a = parser.parse_args()
    sim = Instrument(Simulation(), a.data)

    def exists(name):
        return any(i["name"] == name for i in sim.store.list(name))

    for cap in (10000, 33000):
        name = f"Simulated capacitor comparison · {cap:,} µF"
        if exists(name):
            continue
        sim.configure(asdict(replace(Settings(), capacitance=cap)))
        sim.start(
            {
                "name": name,
                "equipment": {
                    "label": "Synthetic dual-bank grey target",
                    "temperature": "Same synthetic drift",
                    "voltage": "Model only",
                    "wiring": "Same model",
                },
                "notes": "Seed 296. Optical droop is a simulation assumption. No electrical measurements.",
                "sweep": {"smooth": 5, "frames": 4, "repeats": 2},
            }
        )
        sim.worker.join()
        if sim.task["state"] != "complete":
            raise RuntimeError(sim.task)
        print(name, sim.task["id"])
    if a.archive:
        src = Archive(a.archive.resolve())
        bench = Instrument(src, a.data)
        name = f"Archived RAW illumination · {src.root.name[:16]}"
        if not exists(name):
            for _ in range(bench.acq.s.average):
                bench.acq.sample()
                time.sleep(0.21)
            key = bench.capture(
                {
                    "name": name,
                    "notes": "First four matched archive pairs. Sorting scene, not a grey-target calibration.",
                }
            )["id"]
            print(name, key)
        src.close()


if __name__ == "__main__":
    main()
