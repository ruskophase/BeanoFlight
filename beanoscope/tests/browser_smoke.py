"""Optional end-to-end smoke test. Uses an isolated simulator and temporary database."""

import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def exercise(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def navigate(area):
        link = page.locator(f'nav a[href="#{area}"]')
        title = link.inner_text().splitlines()[-1].strip()
        link.click()
        expect(page.locator("h1")).to_have_text(title.lstrip("◫☼∿∥⊙◧◈⊞◷⚙").strip())

    def wait_window():
        expect(page.locator("#streamInfo")).to_contain_text("4 averaged", timeout=12000)

    def capture(name):
        page.locator("#snapshot").click()
        page.locator("#recordName").fill(name)
        page.locator("#modalSave").click()
        expect(page.locator("#notice")).to_contain_text("Saved reference")

    wait_window()
    capture("Both banks · test")
    page.select_option("#metric", "difference")
    page.locator("#map0").click(position={"x": 80, "y": 80})
    navigate("scope")
    page.locator("#startSweep").click()
    page.locator("#curveKeys label").first.wait_for(timeout=20000)
    expect(page.locator("#edges")).to_contain_text("rise")
    page.locator("#traceFile").set_input_files(
        {
            "name": "diode.csv",
            "mimeType": "text/csv",
            "buffer": b"time_us,diode_V\n0,0\n100,1\n200,0\n",
        }
    )
    expect(page.locator("#traceName")).to_contain_text("diode_V")
    page.locator("#play").click()
    expect(page.locator("#play")).to_have_text("Pause")
    page.locator("#play").click()
    navigate("exposure")
    page.locator("#predict").click()
    page.locator("#energyMap").wait_for()
    navigate("history")
    page.get_by_role("button", name="Inspect", exact=True).first.click()
    page.locator("#reprocess").click()
    page.locator("#modalSave").click()
    expect(page.locator("#detail h2")).to_contain_text("reprocessed")
    navigate("calibration")
    page.select_option("#set_bank", "off")
    page.locator("#apply").click()
    page.locator("#ambient").click()
    page.locator("#baselineCheck").check()
    page.locator("#modalSave").click()
    expect(page.locator("#notice")).to_contain_text("Saved ambient", timeout=12000)
    for bank in ("neutral", "cool"):
        navigate("live")
        page.select_option("#set_bank", bank)
        page.locator("#apply").click()
        wait_window()
        capture(bank + " bank")
        navigate("banks")

    def select_record(id, text):
        page.locator(id).select_option(label=text)

    select_record("#bank_a", "neutral bank")
    select_record("#bank_b", "cool bank")
    select_record("#bank_both", "Both banks · test")
    select_record("#bank_ambient", "ambient baseline")
    page.locator("#bankDiff").click()
    page.locator("#bankMaps canvas").first.wait_for()
    navigate("capacitor")
    expect(page.locator("#capResult")).to_contain_text("26,667")
    navigate("history")
    page.select_option("#filter", "reference")
    page.get_by_role("button", name="Inspect", exact=True).first.click()
    page.locator("#detail canvas").first.wait_for()
    navigate("settings")
    page.locator("#set_jitter").fill("1.5")
    page.locator("#apply").click()
    expect(page.locator("#notice")).to_contain_text("applied")
    navigate("colour")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert not errors, errors


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as tmp,
        subprocess.Popen(
            [str(ROOT / "run.sh"), "--data", tmp, "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as server,
    ):
        try:
            url = server.stdout.readline().strip().split()[-1]
            assert urlsplit(url).hostname == "127.0.0.1"
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=os.getenv("SCOPE_BROWSER_BIN"),
                    args=["--disable-dev-shm-usage"],
                )
                page = browser.new_page(viewport={"width": 1360, "height": 900})
                page.goto(url)
                exercise(page)
                browser.close()
            print("Browser workflows passed using a temporary simulator.")
        finally:
            server.terminate()
            server.wait(timeout=10)
