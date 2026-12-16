"""断网打开差分分析报告，核对交互与 JSON。"""

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def check(folder):
    raw = (folder / "dc.json").read_bytes()
    result = json.loads(raw)
    level = result["levels"][-1]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(offline=True, viewport={"width": 1340, "height": 890})
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto((folder / "dc.html").resolve().as_uri())
        assert not errors, errors
        page.screenshot(path=folder / "board.png")
        assert page.locator("#checks tbody tr").count() == len(result["levels"])
        assert page.locator("#matrix tbody tr").count() == len(result["order"])
        for i, row in enumerate(level["cases"]):
            for j, r in enumerate(row["readings"]):
                cells = (
                    page.locator("#results tbody tr")
                    .nth(i * len(result["order"]) + j)
                    .locator("td")
                    .all_inner_texts()
                )
                assert cells[1] == result["order"][j]
                for col, key, mul in [
                    (2, "actual_a", 1),
                    (3, "ideal_raw_v", 1000),
                    (4, "extra_plus_v", 1e6),
                    (5, "extra_minus_v", 1e6),
                    (6, "measured_v", 1000),
                    (7, "indicated_a", 1),
                    (8, "error_ma", 1),
                    (9, "absolute_error_ma", 1),
                ]:
                    assert abs(float(cells[col]) - r[key] * mul) < 0.00051
                assert (cells[-1] == "") == (r["actual_a"] == 0)
        print("PASS readings", len(level["cases"]), result["order"])
        for j, c in enumerate(result["model"]["channels"]):
            page.select_option("#channel", str(j))
            assert c["name"] in page.inner_text("#chain")
            page.select_option("#layer", "1")
            page.click('[data-mode="board"]')
            page.click("#locate")
            for p in (c["sense_plus"], c["sense_minus"]):
                # 页面上的真实焊盘中心映射到画布 CSS 像素。
                x, y = page.evaluate("([x,y])=>[tx+x*scale,ty-y*scale]", p["center_mm"])
                page.locator("#pcb").click(position={"x": x, "y": y})
                assert p["id"] in page.inner_text("#detail"), page.inner_text("#detail")
            component = next(
                x
                for x in result["view"]["components"]
                if x["ref"] == c["sense_plus"]["ref"]
            )
            x, y = page.evaluate(
                "([x,y])=>[tx+x*scale,ty-y*scale]", component["center_mm"]
            )
            page.locator("#pcb").click(position={"x": x, "y": y})
            assert component["part"] in page.inner_text("#detail")
            page.click('[data-mode="v"]')
            assert "mV" in page.inner_text("#legend")
            v = page.locator("#pcb").screenshot()
            (folder / f"potential-{j}.png").write_bytes(v)
            page.select_option("#cases", "1")
            assert v != page.locator("#pcb").screenshot()
            page.select_option("#cases", "0")
            page.click('[data-mode="j"]')
            assert "A·mm" in page.inner_text("#legend")
            assert page.locator("#pcb").screenshot() != v
            if "attribution" in level:
                page.select_option("#cases", str(j))
                page.click('[data-mode="e"]')
                page.select_option("#layer", "0")
                assert "误差贡献" in page.inner_text("#legend")
                integral = page.evaluate("""() => heat.reduce((sum,{p,values}) =>
                    sum+p.triangles.reduce((s,[a,b,c],i)=>{
                        const [x,y,z]=[p.xy_mm[a],p.xy_mm[b],p.xy_mm[c]];
                        const area=Math.abs((y[0]-x[0])*(z[1]-x[1])-(z[0]-x[0])*(y[1]-x[1]))/2;
                        return s+values[i]*area
                    },0),0)""")
                copper = sum(
                    level["attribution"]["copper_ma_per_a"][j][col] * current
                    for col, current in enumerate(level["cases"][j]["actual_a"])
                )
                assert abs(integral - copper) < 1e-7
                assert page.locator("#questions article").count() == 5
                assert page.locator("#questions a").count() == 5
                page.locator("#attribution tbody tr").first.click()
                assert "有符号误差贡献" in page.inner_text("#detail")
                assert page.evaluate("mode") == "e"
                page.screenshot(path=folder / f"error-{j}.png")
                page.click('[data-mode="j"]')
            for k, layer in enumerate(result["board"]["stack"], 1):
                page.select_option("#layer", str(k))
                absent = not any(
                    f["layer"] == layer
                    and f["net"] in [c["sense_plus"]["net"], c["sense_minus"]["net"]]
                    for f in result["field"]
                )
                assert ("未求解" in page.inner_text("#legend")) == absent
            page.screenshot(path=folder / f"density-{j}.png")
            page.locator("#vias tbody tr").first.click()
            assert "孔电流" in page.inner_text("#detail")
            print("PASS", c["name"], "pads, component, heat, layers, via")
        page.click("#fit")
        prev = page.evaluate("scale")
        page.click("#zoom")
        assert page.evaluate("scale") > prev
        before = page.evaluate("tx")
        rect = page.locator("#pcb").bounding_box()
        x, y = rect["x"] + 120, rect["y"] + 100
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 42, y + 10)
        page.mouse.up()
        assert abs(page.evaluate("tx") - before - 42) < 1
        with page.expect_download() as download:
            page.click("#download")
        assert download.value.path().read_bytes() == raw
        page.set_viewport_size({"width": 390, "height": 844})
        page.click("#fit")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.screenshot(path=folder / "mobile.png")
        if "attribution" in level:
            page.goto((folder / "dc.html").resolve().as_uri() + "#channel=1&case=1&mode=e")
            page.reload()
            assert page.evaluate("[ch,ci,mode]") == [1, 1, "e"]
            assert "误差贡献" in page.inner_text("#legend")
        assert not errors, errors
        print("PASS pan, zoom, JSON bytes, offline 1340/390, no JS errors", folder)
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    for folder in parser.parse_args().folders:
        check(folder)
