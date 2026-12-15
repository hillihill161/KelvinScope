"""在已安装的 Edge 中以断网模式检查两份导出。"""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path("outputs").resolve()
with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(offline=True, viewport={"width": 1440, "height": 840})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(5000)

    def load(name):
        page.goto((root / name / "index.html").as_uri())
        assert page.locator("#pcb path").count() > 2

    load("555")
    page.screenshot(path=root / "evidence/board.png")
    page.locator("#search").fill("gnd")
    page.locator("#nets button").last.click()
    assert "GND" in page.inner_text("#detail")
    page.select_option("#layer", "2")
    page.locator("#islands button").first.click()
    assert "铜岛" in page.inner_text("#detail")
    page.click("#raw")
    assert page.locator("#raw.on").count() == 1
    page.click("#metal")
    page.fill("#ref", "J1")
    page.click("#find")
    assert "J1" in page.inner_text("#detail")
    page.locator("#matches button").first.click()
    assert "mm" in page.inner_text("#detail") and "PAD_NET" in page.inner_text(
        "#detail"
    )
    page.screenshot(path=root / "evidence/pad.png")
    print("PASS 555 network, layer, island, raw, component, pad")

    def box():
        return page.get_attribute("#pcb", "viewBox")

    before = box()
    page.mouse.move(620, 380)
    page.mouse.wheel(0, -150)
    page.wait_for_function(
        "x=>document.querySelector('#pcb').getAttribute('viewBox')!=x", arg=before
    )
    zoomed = box()
    page.mouse.down()
    page.mouse.move(720, 400, steps=4)
    page.mouse.up()
    assert box() != zoomed
    page.click("#fit")
    with page.expect_download() as transfer:
        page.click("#save")
    assert json.loads(transfer.value.path().read_bytes()) == json.loads(
        (root / "555/project.json").read_bytes()
    )
    print("PASS pan, zoom, fit, JSON download")
    load("controlled")
    assert page.locator("#boards option").count() == 7
    page.select_option("#boards", "4")
    page.locator("button.error", has_text="OPEN").first.click()
    assert "OPEN" in page.inner_text("#detail") and page.locator("#pcb circle").count()
    page.screenshot(path=root / "evidence/open.png")
    page.select_option("#boards", "5")
    page.locator("button.error", has_text="NO_POURED").click()
    assert "NO_POURED" in page.inner_text("#detail") and page.locator("#raw.on").count()
    page.select_option("#boards", "6")
    assert page.locator("#islands button").count() == 2
    page.locator("#islands button").last.click()
    assert "6.452" in page.inner_text("#detail")
    page.set_viewport_size({"width": 390, "height": 820})
    assert page.evaluate("document.documentElement.scrollWidth<=390")
    assert not errors, errors
    print(
        "PASS 7 boards, open gap, missing pour, isolated island, mobile width, no JS errors"
    )
    browser.close()
