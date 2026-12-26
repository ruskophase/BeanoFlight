"""Read-only discovery. Device presence and cached controller state are distinct."""

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen


def hardware_status():
    nodes = {}
    for path in sorted(Path("/sys/class/video4linux").glob("video*/name")):
        identity = path.read_text().strip()
        if "imx296" in identity:
            nodes[path.parent.name] = identity
    controller = {"connected": None, "detail": "Controller did not answer"}
    try:
        with urlopen("http://127.0.0.1:8000/api/state", timeout=0.75) as response:
            state = json.load(response)
        conn = state["connection"]
        controller = {
            "connected": conn.get("connected"),
            "last_seen": conn.get("last_seen"),
            "reported_firmware": conn.get("firmware"),
        }
        if conn.get("connected"):
            controller["reported_timing"] = {
                k: state.get(k) for k in ("triggers", "strobe", "high_speed")
            }
    except (OSError, ValueError, KeyError):
        pass
    return {
        "checked_utc": datetime.now(timezone.utc).isoformat(),
        "enumerated_cameras": nodes,
        "controller": controller,
        "frame_delivery": "See acquisition source",
        "electrical_limits": "Uncommissioned",
    }


if __name__ == "__main__":
    print(json.dumps(hardware_status(), indent=2))
