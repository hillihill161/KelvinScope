"""最小日志夹具，专门用于读取器边界测试，不作为编辑器可投产工程。"""

import json
import os

import pytest


def pytest_addoption(parser):
    parser.addoption("--private-data", help="历史私有数据的显式根目录")
    parser.addoption("--fail-on-skip", action="store_true", help="任何跳过均判定失败")


def pytest_configure(config):
    if config.getoption("--private-data"):
        os.environ["KELVINSCOPE_PRIVATE_DATA"] = config.getoption("--private-data")


def pytest_sessionfinish(session, exitstatus):
    if session.config.getoption("--fail-on-skip"):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter and reporter.stats.get("skipped"):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def record(t, i, data, ticket=1):
    head = {"type": t, "ticket": ticket}
    if i is not None:
        head["id"] = json.dumps(i) if isinstance(i, list) else i
    return (
        json.dumps(head, ensure_ascii=False)
        + "||"
        + ("" if data is None else json.dumps(data, ensure_ascii=False))
    )


def head(k="PCB", u="p", client="client"):
    return record(
        "DOCHEAD",
        None,
        {"docType": k, "uuid": u, "client": client, "editVersion": "4.1.126"},
    )


def line(i="line", net="N", layer=1, start=(0, 0), end=(100, 0), **args):
    return record(
        "LINE",
        i,
        dict(
            layerId=layer,
            netName=net,
            startX=start[0],
            startY=start[1],
            endX=end[0],
            endY=end[1],
            width=8,
            **args,
        ),
    )


def pad(i, x=0, y=0, n="N", layer=1, **updates):
    data = {
        "centerX": x,
        "centerY": y,
        "netName": n,
        "layerId": layer,
        "num": i,
        "padAngle": 0,
        "plated": False,
        "hole": None,
        "defaultPad": {"padType": "RECT", "width": 20, "height": 20},
    }
    data.update(updates)
    return record("PAD", i, data)


def fill(i, path, layer=1, net="N"):
    return record(
        "FILL",
        i,
        {"layerId": layer, "netName": net, "fillStyle": "SOLID", "path": path},
    )


def shunt(angle=0, side=1, value="R005"):
    return [
        head("FOOTPRINT", "fp"),
        record("META", "META", {"title": "R2512"}),
        pad("a", -40, 10, n="", num="1", padAngle=30),
        pad("b", 40, 10, n="", num="2"),
        head("DEVICE", "dev"),
        record(
            "META",
            "META",
            {
                "title": "Sense",
                "attributes": {
                    "Footprint": "fp",
                    "Value": value,
                    "Supplier Part": "C42",
                },
            },
        ),
        head(),
        record(
            "COMPONENT",
            "c",
            {
                "x": 150,
                "y": 120,
                "angle": angle,
                "layerId": side,
                "attrs": {"Device": "dev"},
            },
        ),
        record("ATTR", "d", {"parentId": "c", "key": "Designator", "value": "RS8"}),
        record("PAD_NET", ["PAD_NET", "c", "1", "a"], {"padNet": "BUS"}),
        record("PAD_NET", ["PAD_NET", "c", "2", "b"], {"padNet": "GND"}),
    ]


@pytest.fixture
def factory(tmp_path):
    folder = tmp_path / "任意 名称"
    (folder / "pcb").mkdir(parents=True)

    def make(records, ids=("p",)):
        entry = folder / "reader.eprj3"
        entry.write_text(
            json.dumps(
                {
                    "format": "folder",
                    "profile": {"pcbs": {x: {"title": x.upper()} for x in ids}},
                }
            ),
            encoding="utf8",
        )
        (folder / "pcb" / "random.epcb2").write_text(
            "|\n".join(records), encoding="utf8"
        )
        return entry

    return make
