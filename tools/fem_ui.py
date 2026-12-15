"""在断网 Edge 中实测分层直流报告。"""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1] / "outputs/fem"


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(offline=True, viewport={"width": 1420, "height": 920})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(15000)
        for key in ("l4", "diagonal", "curve", "bend", "555"):
            path = ROOT / key
            page.goto((path / "dc.html").as_uri())
            d = json.loads((path / "dc.json").read_bytes())
            assert page.locator("#levels tbody tr").count() == len(d["levels"]), errors
            assert page.locator("#vias tbody tr").count() == len(
                d["levels"][-1]["barrels"]
            )
            if key == "l4":
                page.screenshot(path=ROOT / "evidence/l4.png", full_page=True)
                assert "5.718" in page.inner_text("#layers")
                page.select_option("#layer", "16")
                assert page.inner_text("#badge").startswith("L16")
                page.locator("#vias tbody tr").nth(1).click()
                assert page.input_value("#layer") == "15"
                page.click("#home")
                with page.expect_download() as download:
                    page.click("#save")
                assert json.loads(download.value.path().read_bytes()) == d
            if key == "555":
                page.select_option("#layer", "2")
            page.click("#density")
            if key in ("bend", "curve", "555"):
                page.screenshot(path=ROOT / f"evidence/{key}.png")
            page.click("#mesh")
            page.select_option("#step", "0")
            assert page.locator("#levels .sel").count() == 1
            bounds = page.locator("#plot").bounding_box()
            page.mouse.move(
                bounds["x"] + bounds["width"] * 0.5,
                bounds["y"] + bounds["height"] * 0.5,
            )
            page.mouse.wheel(0, -100)
            page.click("#home")
            assert not errors, errors
            print("PASS", key, "layers, mesh, field, zoom")
        page.set_viewport_size({"width": 390, "height": 840})
        page.goto((ROOT / "l4/dc.html").as_uri())
        assert page.evaluate("document.documentElement.scrollWidth<=390")
        assert not errors, errors
        browser.close()
        print("PASS JSON + narrow viewport + no JS errors")


if __name__ == "__main__":
    main()
