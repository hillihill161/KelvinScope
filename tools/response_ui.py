"""用本机 Edge 在断网模式验证阶段 02 的自包含 HTML 和导出数据。"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def verify(folder):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(offline=True, viewport={"width": 1280, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)
        page.goto((folder / "index.html").resolve().as_uri())
        assert page.locator("tbody tr").count() == 14
        for link in page.locator("a").all():
            assert (folder / link.get_attribute("href")).is_file()
        print("PASS independent comparison, 14 cases and all links")
        for key in ("dual", "asymmetric", "open", "unfilled", "bad-port"):
            out = folder / key
            data = json.loads((out / "dc.json").read_bytes())
            page.goto((out / "dc.html").resolve().as_uri())
            if data["status"] == "rejected":
                assert not page.locator("#success").is_visible()
                notice = page.inner_text("#notice")
                assert data["error"]["message"] in notice
                if key != "bad-port":
                    assert "行 " in notice
                else:
                    assert "通道 A" in notice
            else:
                last = data["levels"][-1]
                assert page.locator("#mesh tbody tr").count() == len(data["levels"])
                assert page.locator("#cases tbody tr").count() == len(last["cases"])
                assert page.locator("#caseName").input_value() == "1"
                assert "0.2 mΩ" in page.inner_text("#focus")
                if key == "dual":
                    assert "A 路读数 0.2 A" in page.inner_text("#focus")
                    assert "1 mV" in page.inner_text("#focus")
                    assert "+40 mA/A" in page.inner_text("#couplings")
                else:
                    assert "A 路读数 -0.2 A" in page.inner_text("#focus")
                    assert "-25 mA/A" in page.inner_text("#couplings")
                page.screenshot(path=out / "desktop.png", full_page=True)
                heat = page.locator("#matrix button")
                assert heat.count() == 4
                assert heat.nth(0).evaluate("b=>b.style.background") != heat.nth(
                    1
                ).evaluate("b=>b.style.background")
                heat.nth(1).click()
                assert page.locator("#caseName").input_value() == str(
                    len(last["cases"]) + 1
                )
                assert "A 路" in page.inner_text("#focus")
                for i, case in enumerate(last["cases"]):
                    page.select_option("#caseName", str(i))
                    for j, reading in enumerate(case["readings"]):
                        cells = (
                            page.locator("#detail tbody tr")
                            .nth(j)
                            .locator("td")
                            .all_inner_texts()
                        )
                        assert cells[0] == reading["name"]
                        assert abs(float(cells[2]) - reading["indicated_a"]) < 1e-9
                        assert abs(float(cells[3]) - reading["absolute_error_a"]) < 1e-9
                        assert (cells[4] == "—") == (reading["actual_a"] == 0)
                page.locator("#cases button").nth(3).click()
                assert page.locator("#caseName").input_value() == "3"
                current = page.locator("#j").screenshot()
                potential = page.locator("#v").screenshot()
                page.select_option("#caseName", "4")
                assert current != page.locator("#j").screenshot()
                assert potential != page.locator("#v").screenshot()
                page.select_option("#caseName", "0")
                assert "峰值 0 " in page.inner_text("#jread")
            with page.expect_download() as download:
                page.click("#save")
            assert json.loads(download.value.path().read_bytes()) == data
            page.set_viewport_size({"width": 390, "height": 844})
            page.reload()
            assert page.evaluate("document.documentElement.scrollWidth<=390")
            if key == "dual":
                page.screenshot(path=out / "narrow.png")
            page.set_viewport_size({"width": 1280, "height": 900})
            assert not errors, errors
            print(f"PASS {key} offline, 1280/390 px, JSON, no JS errors")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    verify(parser.parse_args().results)
