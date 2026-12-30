"""Exercise the shared radio control in Chromium using a hardware-free camera stand-in."""
import os
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from app import Http, Instrument
from sources import Simulation
from test_web_session import CameraStandIn


def exercise(browser, origin):
    context = browser.new_context()
    a = context.new_page()
    b = context.new_page()
    errors = []
    for page in (a, b):
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(origin + "/#live")
        expect(page.locator("#simulationMode")).to_be_checked()

    a.locator("#liveMode").click()
    a.locator("#cancelCamera").click()
    expect(a.locator("#simulationMode")).to_be_checked()

    def start(duration):
        a.locator("#liveMode").click()
        a.locator("#cameraDuration").fill(str(duration))
        a.locator("#isolation").check()
        a.locator("#startCamera").click()
        expect(a.locator("#source")).to_have_text("diagnostic RAW")
        expect(a.locator("#status0")).to_contain_text("CamL")
        expect(a.locator("#status1")).to_contain_text("CamR")
        expect(b.locator("#liveMode")).to_be_checked()

    start(60)
    b.locator("#simulationMode").click()
    expect(a.locator("#simulationMode")).to_be_checked()
    expect(b.locator("#sessionStatus")).to_contain_text("ended by operator")
    start(4)
    expect(a.locator("#sessionStatus")).to_contain_text("session finished", timeout=12000)
    expect(b.locator("#simulationMode")).to_be_checked()
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Http) as server:
        server.allowed_hosts = {"127.0.0.1"}
        server.instrument = Instrument(Simulation(), Path(tmp), lambda _: CameraStandIn())
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=os.getenv("SCOPE_BROWSER_BIN"),
                                            args=["--disable-dev-shm-usage"])
                exercise(browser, f"http://127.0.0.1:{server.server_port}")
                browser.close()
            print("Shared mode selection, both camera grids, stop and expiry passed.")
        finally:
            server.shutdown()
            worker.join()
            with server.instrument.lock:
                server.instrument.end_live("Test finished")
