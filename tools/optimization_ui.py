"""断网浏览器验收。核对每份报告嵌入的数据、每组工况表与点位交互。"""

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.check_optimization import check_files


def check(browser, folder):
    data = check_files(folder)
    errors = []
    page = browser.new_page(offline=True, viewport={"width": 1340, "height": 1020})
    page.set_default_timeout(15000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "request",
        lambda q: (
            errors.append(q.url) if q.url.startswith(("http:", "https:")) else None
        ),
    )
    page.goto((folder / "index.html").resolve().as_uri())
    assert not errors, errors
    if data["status"] == "rejected":
        assert "拒绝优化" in page.locator("h1").inner_text()
        assert not page.locator("canvas").count()
        page.close()
        print(folder, "rejected PASS")
        return
    canvas = page.locator("canvas")
    for i, c in enumerate(data["channels"]):
        page.locator("#channels button").nth(i).click()
        assert c["channel"] in page.locator("#title").inner_text()
        for g, group in enumerate(data["groups"]):
            page.select_option("#group", str(g))
            for rank, q in enumerate(c["top"]):
                page.locator("#ranking tbody tr").nth(rank).click()
                assert page.locator("#ranking .chosen").get_attribute("data-i") == str(
                    rank
                )
                text = page.locator("#coords").inner_text()
                for k in ("plus", "minus"):
                    for x in q[k]["xy_mm"]:
                        assert f"{x:.4f}" in text
                cells = page.locator("#cases tbody tr").evaluate_all(
                    "rs=>rs.map(r=>Array.from(r.cells,x=>x.textContent))"
                )
                assert len(cells) == len(data["settings"]["cases_a"])
                for j, row in enumerate(q["metrics"][g]["cases"]):
                    assert (
                        abs(
                            float(cells[j][6])
                            - c["baseline"][g]["cases"][j]["error_ma"]
                        )
                        <= 0.000501
                    )
                    assert abs(float(cells[j][7]) - row["error_ma"]) <= 0.000501
                    assert abs(float(cells[j][5]) - row["indicated_a"]) <= 0.000000501
                    if row["actual_a"] == 0:
                        assert cells[j][8] == "—"
        page.select_option("#group", "0")
        idx = next(
            j for j, x in enumerate(c["baseline"][0]["cases"]) if x["actual_a"] > 0
        )
        page.select_option("#case", str(idx))
        page.locator("#ranking button").first.click()
        page.locator("#local").click()
        page.screenshot(path=folder / f"channel-{i + 1}.png")
        page.locator("#focus").click()
        page.locator(".figure").screenshot(path=folder / f"focus-{i + 1}.png")
        bounds = canvas.bounding_box()
        points = []
        for k, side in zip(("plus", "minus"), c["sides"]):
            if not side["fixed"]:
                p = c["top"][0][k]
                points.extend([p["xy_mm"], side["original"]["xy_mm"]])
                if p["escape_mm"]:
                    points.append(p["escape_mm"])
        xs, ys = zip(*points)
        z = min(
            bounds["width"] / (max(xs) - min(xs) + 1.7),
            bounds["height"] / (max(ys) - min(ys) + 1.7),
        )
        x = bounds["x"] + bounds["width"] / 2 + (xs[0] - (max(xs) + min(xs)) / 2) * z
        y = bounds["y"] + bounds["height"] / 2 - (ys[0] - (max(ys) + min(ys)) / 2) * z
        page.mouse.move(x, y)
        assert page.locator("#tip").is_visible()
        assert "电位" in page.locator("#tip").inner_text()
        page.select_option("#case", str(len(data["settings"]["cases_a"]) - 1))
        assert page.locator("#cases .chosen").get_attribute("data-i") == str(
            len(data["settings"]["cases_a"]) - 1
        )
        page.select_option("#case", str(idx))
    page.locator("#whole").click()
    page.locator(".figure").screenshot(path=folder / "board.png")
    page.locator("#route").click()
    before = canvas.screenshot()
    page.locator("#zin").click()
    assert before != canvas.screenshot()
    before = canvas.screenshot()
    bounds = canvas.bounding_box()
    x, y = bounds["x"] + 180, bounds["y"] + 140
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 65, y + 30)
    page.mouse.up()
    assert before != canvas.screenshot()
    for k in range(len(data["board"]["stack"]) + 1):
        page.select_option("#layer", str(k))
    page.select_option("#layer", "1")
    for name in ("heat", "mask"):
        page.locator("#" + name).uncheck()
        page.locator("#" + name).check()
    page.set_viewport_size({"width": 390, "height": 900})
    page.locator("#local").click()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=folder / "mobile.png")
    assert not errors, errors
    page.close()
    print(
        folder,
        "offline PASS",
        len(data["channels"]),
        len(data["groups"]),
        len(data["settings"]["cases_a"]),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("folders", nargs="+", type=Path)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for folder in cli.parse_args().folders:
            check(browser, folder)
        browser.close()
