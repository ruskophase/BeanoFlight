"""Browser check for preparing, confirming and stopping a hardware-free physical session."""

import os
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright
from app import Http, Instrument
from sources import Simulation
from sweep_cameras import SweepCameras


def exercise(page, instrument):
    started, stopped = threading.Event(), threading.Event()

    def fake_acquire(config, body, cancelled, progress, rig=None):
        assert body["purpose"] == "illuminated"
        assert body["hz"] == 60 and body["pulse"] == 200 and body["sweep"]["lamp_multiplier"] == 3
        started.set()
        progress(1, 4)
        while not cancelled():
            stopped.wait(0.03)
        stopped.set()
        raise InterruptedError()

    with patch("physical_sweep.acquire", side_effect=fake_acquire):
        expect(page.locator("#simulationMode")).to_be_checked()
        expect(page.locator("#physicalSweepPanel")).to_be_hidden()
        page.locator("#simRate").fill("60")
        page.locator("#simLampMultiplier").select_option("3")
        page.locator("#startSweep").click()
        expect(page.locator("#progress")).to_have_text("complete")
        saved = instrument.store.list()[0]["id"]
        meta = instrument.store.get(saved)["metadata"]
        assert meta["settings"]["hz"] == 60 and meta["illumination"]["scheduled_hz"] == 180
        page.locator("#frames").fill("3")
        page.locator("#liveMode").check()
        expect(page.locator("#liveMode")).to_be_checked()
        expect(page.locator("#startSweep")).to_be_hidden()
        expect(page.locator("#timing")).to_be_hidden()
        expect(page.locator("#cameraDialog")).to_be_hidden()
        expect(page.locator("#opticalPurpose")).to_have_value("illuminated")
        expect(page.locator("#cameraMode")).to_have_value("persistent")
        expect(page.locator("#frames")).to_have_value("3")
        expect(page.locator("#simRate")).to_be_hidden()
        status = instrument.optical_status.return_value
        caps = status["scope_limits"]
        original_caps = caps.copy()
        caps.update(max_lamp_hz=180, duty_permille=36)
        page.locator("#checkOptics").click()
        expect(page.locator("#physicalRateLimits")).to_contain_text("lamp 180 Hz")
        page.locator("#physicalHz").fill("60")
        page.locator("#frames").fill("8")
        page.locator("#physicalLampMultiplier").select_option("4")
        expect(page.locator("#frames")).to_have_value("3")
        for width in ("200", "1"):
            page.locator("#physicalPulse").fill(width)
            expect(page.locator("#prepareOptics")).to_be_disabled()
            expect(page.locator("#physicalRateLimits")).to_contain_text("240 Hz illumination exceeds the S3 lamp limit of 180 Hz at any pulse width")
        page.locator("#physicalHz").fill("45")
        expect(page.locator("#prepareOptics")).to_be_enabled()
        caps.update(max_lamp_hz=360, duty_permille=72)
        page.locator("#checkOptics").click()
        expect(page.locator("#physicalRateLimits")).to_contain_text("lamp 360 Hz")
        page.locator("#physicalHz").fill("60")
        page.locator("#physicalPulse").fill("200")
        expect(page.locator("#prepareOptics")).to_be_enabled()
        page.locator("#physicalLampMultiplier").select_option("6")
        expect(page.locator("#frames")).to_have_value("1")
        expect(page.locator("#prepareOptics")).to_be_enabled()
        page.locator("#physicalLampMultiplier").select_option("1")
        caps.update(original_caps)
        page.locator("#checkOptics").click()
        expect(page.locator("#physicalRateLimits")).to_contain_text("lamp 500 Hz")
        page.locator("#physicalHz").fill("500")
        expect(page.locator("#prepareOptics")).to_be_disabled()
        page.locator("#physicalPulse").fill("18")
        expect(page.locator("#prepareOptics")).to_be_enabled()
        instrument.camera_factory.assert_not_called()
        expect(page.locator("#opticStatus")).to_contain_text("firmware available")
        page.locator("#prepareOptics").click()
        expect(page.locator("#modal")).to_be_visible()
        page.locator("#modal").get_by_role("button", name="Cancel", exact=True).click()
        expect(page.locator("#modal")).to_be_hidden()
        assert not started.is_set()
        page.locator("#simulationMode").check()
        expect(page.locator("#physicalSweepPanel")).to_be_hidden()
        expect(page.locator("#startSweep")).to_be_visible()
        page.locator("#liveMode").check()
        page.locator("#physicalHz").fill("60")
        page.locator("#physicalPulse").fill("200")
        page.locator("#physicalLampMultiplier").select_option("3")
        page.locator("#frames").fill("5")
        expect(page.locator("#prepareOptics")).to_be_disabled()
        page.locator("#frames").fill("4")
        page.locator("#prepareOptics").click()
        expect(page.locator("#modal")).to_contain_text("15 lamp pulses")
        page.locator("#confirmOptics").check()
        page.get_by_role("button", name="Arm and run", exact=True).click()
        expect(page.locator("#progress")).to_contain_text("hardware bursts")
        assert started.is_set()
        previous = instrument.browser_deadline
        page.wait_for_function(
            'document.getElementById("source").textContent === "S3 optical sweep"'
        )
        page.wait_for_timeout(1700)
        assert instrument.browser_deadline > previous
        page.locator("#simulationMode").click()
        expect(page.locator("#simulationMode")).to_be_checked()
        expect(page.locator("#progress")).to_have_text("stopped")
        expect(page.locator("#physicalSweepPanel")).to_be_hidden()
        assert stopped.is_set()
        assert [item["id"] for item in instrument.store.list()] == [saved]


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as root,
        ThreadingHTTPServer(("127.0.0.1", 0), Http) as server,
    ):
        server.instrument = Instrument(
            Simulation(),
            Path(root),
            camera_factory=Mock(),
            optical_config=Path(root),
            allow_lamps=True,
            sweep_cameras=SweepCameras(
                Path(__file__).resolve().parents[1] / "examples/v4l2-pair.example.json"
            ),
        )
        server.allowed_hosts = {"127.0.0.1"}
        server.instrument.optical_status = Mock(
            return_value={
                "supported": True,
                "busy": False,
                "firmware": "test stand-in",
                "scope_limits": {
                    "max_camera_hz": 500,
                    "max_lamp_hz": 500,
                    "duty_permille": 36,
                    "max_lamp_multiplier": 8,
                },
            }
        )
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=os.getenv("SCOPE_BROWSER_BIN"),
                    args=["--disable-dev-shm-usage"],
                )
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{server.server_port}/#scope")
                exercise(page, server.instrument)
                browser.close()
            print(
                "Optical arming, cancellation, attendance and stop passed in Chromium."
            )
        finally:
            server.instrument.abort.set()
            server.shutdown()
            worker.join()
