"""用公开报告副本复验离线加载失败、恢复和请求时序。"""

import argparse
import contextlib
import copy
import functools
import json
import re
import shutil
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from tools.public_demo import run as public_demo


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


@contextlib.contextmanager
def serve(directory):
    handler = functools.partial(QuietHandler, directory=str(directory))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def duplicate_group(index):
    text = index.read_text("utf8")
    match = re.search(r'(<script type="application/json" id="payload">)(.*?)(</script>)', text, re.DOTALL)
    report, geometry = json.loads(match[2])
    report["groups"].append(copy.deepcopy(report["groups"][0]))
    for row in list(report["rows"]):
        report["rows"].append({**row, "group": 2})
    replacement = json.dumps([report, geometry], ensure_ascii=False)
    index.write_text(text[:match.start(2)] + replacement + text[match.end(2):], "utf8")
    for side in ("before", "after"):
        shutil.copyfile(index.parent / side / "field-0.js", index.parent / side / "field-1.js")


def check(output_root, examples, channel="msedge"):
    output_root = Path(output_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="ui-", dir=output_root))
    demo = public_demo(examples, out / "demo")
    source = demo / "compare"
    checks = []

    def record(item):
        checks.append(item)
        (out / "checks.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2), "utf8")

    def observe(page):
        page.add_init_script("""window.heatCalls=0;
        const fill=CanvasRenderingContext2D.prototype.fillRect;
        CanvasRenderingContext2D.prototype.fillRect=function(...args){window.heatCalls++;return fill.apply(this,args)};
        """)

    def wait_requests(page, pending, count):
        deadline = time.monotonic() + 10
        while len(pending) != count and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert len(pending) == count, (len(pending), count)
    failures = {
        "missing-before": {"before": None},
        "missing-after": {"after": None},
        "missing-both": {"before": None, "after": None},
        "null-layers": {"before": "{pitch:1,layers:null}"},
        "array-layers": {"before": "{pitch:1,layers:[]}"},
        "empty-layers": {"before": "{pitch:1,layers:{}}"},
        "empty-rows": {"before": "{pitch:1,layers:{1:[]}}"},
        "invalid-pitch": {"before": "{pitch:0,layers:{}}"},
        "infinite-pitch": {"before": "{pitch:Infinity,layers:{}}"},
        "invalid-layer": {"before": "{pitch:1,layers:{999:[]}}"},
        "invalid-rows": {"before": "{pitch:1,layers:{1:null}}"},
        "short-row": {"before": "{pitch:1,layers:{1:[[0,0,1]]}}"},
        "nonfinite-row": {"before": "{pitch:1,layers:{1:[[0,0,NaN,0,0,0]]}}"},
        "fractional-index": {"before": "{pitch:1,layers:{1:[[0.5,0,1,0,0,0]]}}"},
        "no-callback": {"before": "void 0"},
    }
    with sync_playwright() as pw, serve(out) as address:
        browser = pw.chromium.launch(channel=channel, headless=True)
        for name, changes in failures.items():
            folder = out / name
            shutil.copytree(source, folder)
            originals = {}
            for side, payload in changes.items():
                path = folder / side / "field-0.js"
                originals[path] = path.read_bytes()
                if payload is None:
                    path.unlink()
                else:
                    path.write_text(f"window.showField({payload});" if payload != "void 0" else payload, "utf8")
            page = browser.new_page(viewport={"width": 1280, "height": 980})
            observe(page)
            errors = []
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            page.goto(f"{address}/{name}/index.html", wait_until="load")
            page.select_option("#field", "1")
            page.wait_for_function("!document.querySelector('#retryFields').hidden")
            page.wait_for_function("document.querySelectorAll('script[src]').length === 0")
            message = page.inner_text("#scale")
            assert page.evaluate("window.heatCalls") == 0
            for side in changes:
                assert f"{side}/field-0.js" in message, message
            for action in ("zoom", "layer", "resize", "mode", "quantity"):
                if action == "zoom":
                    page.click("#in")
                elif action == "layer":
                    page.select_option("#layer", index=0)
                elif action == "resize":
                    page.set_viewport_size({"width": 390, "height": 844})
                elif action == "mode":
                    page.select_option("#mode", "1")
                else:
                    page.select_option("#field", "2")
                assert page.inner_text("#scale") == message
                assert page.evaluate("window.heatCalls") == 0
            if name in ("missing-before", "missing-after", "missing-both", "short-row"):
                page.screenshot(path=str(out / (name + ".png")), full_page=True)
            for path, data in originals.items():
                path.write_bytes(data)
            page.click("#retryFields")
            page.wait_for_selector("#scale i")
            assert page.locator("#retryFields").is_hidden()
            assert page.evaluate("window.heatCalls") > 0
            assert not errors, errors
            record({"test": name, "error": message, "recovered": True, "page_errors": errors})
            page.close()
        # 挂起不同组的请求，先返回后发组，再返回过期组。
        folder = out / "request-order"
        shutil.copytree(source, folder)
        duplicate_group(folder / "index.html")
        page = browser.new_page()
        observe(page)
        errors = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        pending = []
        page.route(re.compile(r"/field-\d+\.js(?:\?.*)?$"), lambda route: pending.append(route))
        page.goto(f"{address}/request-order/index.html", wait_until="load")
        page.select_option("#field", "1")
        wait_requests(page, pending, 2)
        page.select_option("#contact", "1")
        wait_requests(page, pending, 4)
        body = (folder / "after/field-1.js").read_text("utf8")
        pending[3].fulfill(status=200, content_type="text/javascript", body=body)
        page.wait_for_function("document.querySelectorAll('script[src]').length === 3")
        assert "载入" in page.inner_text("#scale")
        assert page.evaluate("window.heatCalls") == 0
        pending[2].fulfill(status=200, content_type="text/javascript", body=body)
        page.wait_for_selector("#scale i")
        recovered = page.inner_text("#scale")
        for route in pending[:2]:
            route.fulfill(status=200, content_type="text/javascript", body="window.showField({pitch:0,layers:null})")
        page.wait_for_function("document.querySelectorAll('script[src]').length === 0")
        assert page.inner_text("#scale") == recovered
        assert page.locator("#retryFields").is_hidden()
        # 同一组主动重试后，旧请求的失败也不能污染新结果。
        pending.clear()
        page.evaluate("document.querySelector('#retryFields').click()")
        wait_requests(page, pending, 2)
        page.evaluate("document.querySelector('#retryFields').click()")
        wait_requests(page, pending, 4)
        for route in pending[2:]:
            route.fulfill(status=200, content_type="text/javascript", body=body)
        page.wait_for_selector("#scale i")
        recovered = page.inner_text("#scale")
        for route in pending[:2]:
            route.abort()
        page.wait_for_function("document.querySelectorAll('script[src]').length === 0")
        assert page.inner_text("#scale") == recovered and not errors
        record({"test": "request-order-and-stale-retry", "recovered": True, "page_errors": errors})
        page.close()
        # 验证真实 file URL 可在无网络上下文加载。
        page = browser.new_page(offline=True)
        page.goto((source / "index.html").as_uri(), wait_until="load")
        page.select_option("#field", "1")
        page.wait_for_selector("#scale i")
        record({"test": "offline-file", "recovered": True})
        page.select_option("#cases", "1")
        assert page.evaluate("current()[1].actual_a") != 0
        # Presentation-only fixtures. Do not change the original demo or use
        # injected values as evidence for a numerical result.
        from kelvinscope.dc.comparison import metrics

        for name, ep, er, expected in (
            ("gap-negative", 80.05, 15, "比预测低 65.050 mA"),
            ("gap-positive", 15, 80.05, "比预测高 65.050 mA"),
            ("gap-zero", 15, 15, "与预测相同"),
            ("unchanged", 15, 20, "取样路径未改"),
            ("review", 15, 10, "未收敛"),
            ("missing-result", 15, 10, "数据无效"),
        ):
            values = metrics(20, ep, er, 0.001)
            values["stable"] = name != "review"
            values["pickup_changed"] = name != "unchanged"
            values["prediction_scope"] = "candidate" if values["pickup_changed"] else "reference_only"
            if name == "missing-result":
                values["Er_ma"] = None
            if not values["stable"]:
                values["verdict"] = "未收敛"
            page.evaluate("""v => {
                document.querySelector('#name').textContent='显示测试 · 人工构造的误差数据';
                const r=current()[Number(document.querySelector('#cases').value)];
                Object.assign(r,v);
                group().stable=v.stable;
                const channel=group().channels[Number(document.querySelector('#chan').value)];
                for (const key of ['E0_ma','Ep_ma','Er_ma']) {
                    channel.maxima[key]={ma:r[key],case:r.case};
                }
                channel.max_noise_ma=r.mesh_ma;
                refresh();
            }""", values)
            text = page.inner_text("#text")
            assert expected in text and "高 -" not in text and "减少 -" not in text, text
            assert "NaN" not in page.inner_text("#cards")
            if name == "gap-positive":
                assert "恶化" in text and "复算绝对误差增加" in text
            if name == "missing-result":
                assert "—" in page.inner_text("#cards")
            if name == "review":
                assert not page.locator("#cards .good").count()
            page.screenshot(path=str(out / (name + ".png")),
                            clip={"x": 0, "y": 0, "width": 1280, "height": 350})
            record({"test": name, "text": text, "synthetic": True})
        browser.close()
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="公开对照报告浏览器回归")
    parser.add_argument("--output-root", type=Path, default=Path("runs/ui-check"))
    parser.add_argument("--examples", type=Path, default=Path(__file__).resolve().parents[1] / "examples")
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    print(check(args.output_root, args.examples, args.channel))
