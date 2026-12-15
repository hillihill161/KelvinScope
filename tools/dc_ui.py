"""对生成的直流报告做断网浏览器回归。需要 Playwright 与 Edge。"""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1] / "outputs/dc"


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(offline=True, viewport={"width": 1370, "height": 864})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)
        for case in ("bar", "window", "far", "near", "open", "unfilled"):
            folder = ROOT / case
            page.goto((folder / "dc.html").as_uri())
            data = json.loads((folder / "dc.json").read_bytes())
            if data["status"] == "rejected":
                assert not page.locator("#success").is_visible()
                assert data["error"]["message"] in page.inner_text("#notice")
                assert "行" in page.inner_text("#notice")
            else:
                assert page.locator("#table tr").count() == 3
                assert page.locator("#resolution").input_value() == "2"
                if case == "window":
                    page.click("#j")
                if case in {"bar", "window", "far"}:
                    page.screenshot(
                        path=ROOT / "evidence" / (case + ".png"), full_page=True
                    )
                if case == "far":
                    assert "10.4 A" in page.inner_text("#sense")
                page.locator("#table tr").first.click()
                assert page.locator("#resolution").input_value() == "0"
                page.select_option("#resolution", "1")
                page.click("#wire")
                page.click("#j")
                assert "电流密度" in page.inner_text("#hint")
                cv = page.locator("#cv")
                bounds = cv.bounding_box()
                x, y = (
                    bounds["x"] + bounds["width"] * 0.5,
                    bounds["y"] + bounds["height"] * 0.5,
                )
                page.mouse.move(x, y)
                if case == "bar":
                    assert "mV" in page.inner_text("#read")
                    old = cv.screenshot()
                    page.mouse.wheel(0, -200)
                    page.mouse.down()
                    page.mouse.move(x + 50, y + 20, steps=3)
                    page.mouse.up()
                    assert cv.screenshot() != old
                    page.click("#home")
                page.click("#v")
            with page.expect_download() as event:
                page.click("#save")
            assert json.loads(event.value.path().read_bytes()) == data
            assert not errors, errors
            print(f"PASS offline {case} {data['status']}, download matches")
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto((ROOT / "bar/dc.html").as_uri())
        assert page.evaluate("document.documentElement.scrollWidth<=390")
        assert not errors, errors
        print("PASS narrow viewport, no JS errors")
        browser.close()


if __name__ == "__main__":
    main()
