"""全部使用自带工程或最小夹具，外部样本仅由显式 CLI 运行。"""

import csv
import json
import shutil
import threading
import time
from pathlib import Path

import pytest
import shapely as sh
from conftest import head, pad, record, shunt

from kelvinscope.api import analyze
from kelvinscope.batch import read, save
from kelvinscope.batch.runner import sha
from kelvinscope.cli import main
from kelvinscope.connectivity import cut_index, subtract_cuts
from kelvinscope.detection import detect, ohms
from kelvinscope.geometry import GRID, parity_body
from kelvinscope.proof import digest

EX = Path(__file__).resolve().parents[2] / "examples"
BAR = EX / "fem/K01-Bar"


def sample(path=BAR, uid="甲", **kw):
    return {
        "sample_id": uid,
        "project_name": "同名",
        "split": "development",
        "category": "bar",
        "entry_relative_path": str(path),
    } | kw


def batch(tmp, rows, *args, code=0, folder="本地 结果"):
    manifest = tmp / "inventory.json"
    save(manifest, {"samples": rows})
    out = tmp / folder
    rc = main(["batch", "--manifest", str(manifest), "-o", str(out), *map(str, args)])
    assert rc == code
    return read(out / "样本测试结果.json") if code != 2 else None


def test_empty_and_holdout(tmp_path):
    assert not batch(tmp_path, [])["samples"]
    assert not batch(tmp_path, [sample(split="holdout")], "--resume")["samples"]
    batch(tmp_path, [sample(split="holdout")], "--sample", "甲", "--resume", code=2)
    batch(tmp_path, [sample(), sample()], code=2, folder="dup")
    batch(tmp_path, [sample()], "--timeout", "nan", code=2, folder="bad")


def test_bad_then_good_and_same_name(tmp_path):
    bad = tmp_path / "损坏" / "坏.eprj3"
    bad.parent.mkdir()
    bad.write_text("{")
    rows = [
        sample(bad),
        sample(tmp_path / "遗失", "乙"),
        sample(uid="丙", project_name="<svg/onload=alert(1)>"),
    ]
    data = batch(tmp_path, rows, "--workers", 2, "--stage", "A")
    assert [r["A"] for r in data["samples"]] == ["BLOCKED", "BLOCKED", "PASS"]
    assert data["samples"][2]["pcbs"][0]["stages"]["B"] == "NOT_RUN"
    out = tmp_path / "本地 结果"
    assert "<svg/onload" not in (out / "真实工程批量测试报告.html").read_text("utf8")
    with (out / "样本测试结果.csv").open(encoding="utf-8-sig") as f:
        assert len(list(csv.DictReader(f))) == 3
    assert data["metrics"]["工程读取"]["numerator"] == 1
    assert data["metrics"]["分流误报"]["value"] is None
    assert len({r["detail"] for r in data["samples"]}) == 3


def test_multi_filter_and_no_fabricated_case(tmp_path):
    rows = [sample(), sample(EX / "fem/KS-Layers", "测试", category="many")]
    x = batch(tmp_path, rows, "--sample", "测试", "--category", "many")["samples"]
    assert len(x) == 1 and len(x[0]["pcbs"]) == 7
    for b in x[0]["pcbs"]:
        assert b["stages"]["E"] == "BLOCKED" and b["missing"]
        assert "numeric" not in b
    assert any(d["code"] == "NO_POURED" for b in x[0]["pcbs"] for d in b["diagnostics"])


def test_timeout_and_resume(tmp_path):
    result = batch(tmp_path, [sample()], "--timeout", 0.001, code=1)
    assert result["samples"][0]["status"] == "TIMEOUT"
    assert result["metrics"]["超时"]["value"] == 100
    result = batch(tmp_path, [sample()], "--resume")
    assert result["samples"][0]["A"] == "PASS" and result["samples"][0]["previous"]


def test_active_cancel(tmp_path):
    stop = tmp_path / "stop"

    def cancel():
        for _ in range(250):
            if list(tmp_path.glob("本地 结果/*/tmp")):
                break
            time.sleep(0.01)
        stop.touch()

    timer = threading.Thread(target=cancel)
    timer.start()
    x = batch(
        tmp_path,
        [sample(EX / "fem/KS-Layers"), sample(uid="乙")],
        "--cancel-file",
        stop,
        code=130,
    )
    timer.join()
    assert x["cancelled"] and x["samples"][1]["status"] == "NOT_RUN"
    assert any(d["code"] == "CANCELLED" for d in x["samples"][0]["diagnostics"])
    stop.unlink()
    assert not batch(tmp_path, [sample()], "--resume")["cancelled"]


def test_resume_new_hash_and_readonly(tmp_path):
    p = shutil.copytree(BAR, tmp_path / "工程 副本")
    source = next(p.glob("*.eprj3"))
    original = sha(source)
    batch(tmp_path, [sample(p)], code=2, folder="工程 副本/禁止")
    assert not (p / "禁止").exists()
    first = batch(tmp_path, [sample(p)])["samples"][0]
    again = batch(tmp_path, [sample(p)], "--resume")["samples"][0]
    assert first == again and original == sha(source) and first["unchanged"]
    source.write_bytes(source.read_bytes() + b"\n")
    next_run = batch(tmp_path, [sample(p)], "--resume")["samples"][0]
    assert next_run["changed"] and next_run["detail"] != first["detail"]
    assert (tmp_path / "本地 结果" / first["detail"]).exists()


def test_numeric_separate_from_labels(tmp_path):
    project = analyze(BAR)
    uid = project["pcbs"][0]["uuid"]
    item = {
        "sample_id": "甲",
        "pcb": uid,
        "input_sha256": digest(project["project"]["files"]),
    }
    config = read(EX / "dc/bar.json")
    case = dict(
        **item,
        mode="assumption",
        config=config,
        basis=dict.fromkeys(
            ["material", "ports", "contact", "excitation", "direction"], "受控参考"
        ),
        evidence=["合成试片"],
    )
    label = dict(
        **item,
        source="automatic",
        review="confirmed",
        confirmed={"shunts_complete": True, "shunts": []},
        evidence=["自动"],
    )
    save(tmp_path / "e.json", {"甲": {uid: {"case": "c.json", "label": "l.json"}}})
    save(tmp_path / "c.json", case)
    save(tmp_path / "l.json", label)
    data = batch(tmp_path, [sample()], "--evidence", tmp_path / "e.json")
    b = data["samples"][0]["pcbs"][0]
    assert b["numeric"]["status"] == "verified" and b["stages"]["E"] == "WARN"
    assert data["metrics"]["定量可执行"]["value"] == 0
    assert "shunt_review" not in b and any(
        d["code"] == "LABEL_REVIEW" for d in b["diagnostics"]
    )
    save(tmp_path / "c.json", case | {"input_sha256": "old"})
    b = batch(tmp_path, [sample()], "--resume", "--evidence", tmp_path / "e.json")[
        "samples"
    ][0]["pcbs"][0]
    assert b["stages"]["E"] == "BLOCKED" and "numeric" not in b


def test_unsupported_and_cache(factory, tmp_path):
    f = factory(
        [
            head(),
            record("MAGIC", "x", {"netName": "N", "layerId": 1}),
            record(
                "POUR",
                "border",
                {
                    "layerId": 1,
                    "netName": "N",
                    "pourType": {"pourType": "SOLID", "fineness": 4},
                    "path": [["R", 0, 100, 100, 100, 0, 0]],
                },
            ),
            record(
                "POURED", ["POURED", "border"], {"invalid": True, "pourFill": [{}]}, 3
            ),
        ]
    )
    b = batch(tmp_path, [sample(f)])["samples"][0]["pcbs"][0]
    assert b["stages"]["B"] == "UNSUPPORTED"
    assert b["geometry"]["accepted"] == 0
    assert {"BAD_PRIMITIVE", "BAD_POURED"} <= {d["code"] for d in b["diagnostics"]}


def test_exception_isolated(tmp_path):
    # 模拟不可预期的子进程故障，保留调用栈和阶段。
    from kelvinscope.batch import runner

    def boom(*_):
        raise RuntimeError("simulated worker failure")

    from unittest.mock import patch

    item = {"stage": "A", "diagnostics": [], "pcbs": [], "status": "NOT_RUN"}
    with (
        patch("kelvinscope.batch.stages.evaluate", boom),
        patch("signal.signal"),
        patch.dict("os.environ"),
    ):
        runner.worker(BAR, {}, item, tmp_path)
    assert read(tmp_path / "progress.json")["A"] == "ERROR"
    assert "simulated worker failure" in item["diagnostics"][0]["message"]


@pytest.mark.parametrize(
    "s,v",
    [
        ("0.10R 1%", 0.1),
        ("20 mΩ ±0.5%", 0.02),
        ("R005+/-1%", 0.005),
        ("5MΩ 5%", 5e6),
        ("10R1%", None),
        ("1R 2R", None),
        ("10mΩ 150%", None),
    ],
)
def test_tolerance(s, v):
    assert ohms(s) == v


@pytest.mark.parametrize(
    "description",
    [
        "电流分流监控器",
        "current sense amplifier",
        "采样率:860Hz",
        "分流和总线电压监测器",
        "带I2C接口的12位、8通道采样模数转换器",
        "12-bit sampling analog-to-digital converter",
    ],
)
def test_active_devices_not_shunts(description):
    c = {
        "id": "chip",
        "ref": "U33",
        "attributes": {"Description": description},
        "footprint": "TSSOP",
        "value": None,
    }
    board = {"components": [c], "pads": []}
    detect(board, {})
    assert not board["shunts"]
    c.update(
        ref="RS1",
        footprint="RES-SMD",
        attributes={"Description": "四端 Kelvin 采样电阻"},
    )
    detect(board, {})
    assert len(board["shunts"]) == 1


def test_layer_identity(factory):
    f = factory(
        [
            head(),
            record("LAYER", ["LAYER", 16], {"layerType": "SIGNAL"}),
            pad("a", layer=1),
        ]
    )
    b = analyze(f)["pcbs"][0]
    assert b["stack"] == [1, 16, 2] and not b["blocked"]
    f = factory(
        [head(), record("LAYER", ["LAYER", 16], {"layerType": "SIGNAL", "layerId": 15})]
    )
    assert analyze(f)["pcbs"][0]["blocked"]


@pytest.mark.parametrize(
    "target,kind,ok",
    [(9, "TOP_ASSEMBLY", True), (9, "SIGNAL", False), (1, "TOP", False)],
)
def test_auxiliary_mapping_keeps_pads(factory, target, kind, ok):
    rows = shunt(side=2, angle=90)
    pos = next(i for i, s in enumerate(rows) if '"type": "COMPONENT"' in s)
    h, payload = rows[pos].split("||")
    rows[pos] = (
        h
        + "||"
        + json.dumps(json.loads(payload) | {"layerIdReplacements": {"3": target}})
    )
    rows += [
        record("LAYER", ["LAYER", 3], {"layerType": "TOP_SILK"}),
        record("LAYER", ["LAYER", target], {"layerType": kind}),
    ]
    b = analyze(factory(rows))["pcbs"][0]
    assert bool(b["pads"]) is ok
    if ok:
        assert len(b["pads"]) == 2 and all(p["layers"] == [2] for p in b["pads"])
    else:
        assert b["blocked"]


def test_indexed_drilling_matches_global_difference():
    cuts = [
        {"geometry": sh.Point(x, 0).buffer(1), "layers": [1, 2]}
        for x in range(0, 300, 3)
    ]
    cuts.append({"geometry": sh.box(0.2, -2, 1.5, 2), "layers": [1]})
    index = cut_index({"stack": [1, 2], "cuts": cuts})
    assert index[1] is not index[2]
    for layer in [1, 2]:
        holes = sh.set_precision(
            sh.union_all([c["geometry"] for c in cuts if layer in c["layers"]]), GRID
        )
        for x in (-2, 0, 12.321, 500):
            g = sh.set_precision(sh.box(x, -1, x + 14, 1), GRID)
            assert subtract_cuts(g, index[layer]).equals(g.difference(holes))


def test_dense_pour_parity():
    shapes = [sh.box(0, 0, 400, 8), sh.box(1, 1, 390, 7), sh.box(2, 2, 380, 6)]
    shapes.extend(sh.box(i, 3, i + 1, 4) for i in range(4, 374, 4))
    expected = sh.Polygon()
    for p in shapes:
        expected = expected.symmetric_difference(p)
    assert parity_body(shapes[::-1]).equals(expected)
    with pytest.raises(ValueError, match="相交"):
        parity_body(shapes + [sh.box(-1, -1, 2, 2)])


def test_progress_busy_resumes_and_keeps_previous(tmp_path, monkeypatch):
    import os

    target = tmp_path / "progress.json"
    save(target, {"n": 1})
    initial = os.replace
    calls = []

    def busy(source, dest):
        calls.append(read(target))
        if len(calls) < 3:
            raise PermissionError("busy")
        initial(source, dest)

    monkeypatch.setattr(os, "replace", busy)
    save(target, {"n": 2})
    assert read(target) == {"n": 2} and calls == [{"n": 1}] * 3

    def locked(*_):
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    with pytest.raises(PermissionError):
        save(target, {"n": 3})
    assert read(target) == {"n": 2} and list(tmp_path.iterdir()) == [target]


def test_truncated_records_cannot_pass_A(factory, tmp_path):
    f = factory([head(), "{bad payload", pad("end")])
    item = batch(tmp_path, [sample(f)])["samples"][0]
    assert item["A"] == "BLOCKED"
    assert any(
        d["code"] == "BAD_RECORD" and d["source"]["line"] == 2
        for d in item["diagnostics"]
    )


def test_reject_nonfolder_before_import(tmp_path):
    root = tmp_path / "other"
    root.mkdir()
    f = root / "old.eprj2"
    f.write_bytes(b"bad")
    assert batch(tmp_path, [sample(f)])["samples"][0]["A"] == "UNSUPPORTED"


def test_report_bins_show_disjoint_ranges():
    from types import SimpleNamespace

    from kelvinscope.batch.report import render
    from kelvinscope.batch.runner import init

    rows = [
        init(sample(uid=str(i)), SimpleNamespace(stage="A", workers=1, timeout=300))
        for i in range(3)
    ]
    for r, seconds in zip(rows, [1, 2, 2.1], strict=True):
        r["seconds"] = seconds
    from kelvinscope.batch.report import flat

    page = render(rows, {}, None, list(flat(rows)), False)
    assert page.index("≤ 2</span>") < page.index("(2, 5]</span>")
    assert '≤ 2</span><i style="width:100.00%"></i><strong>2</strong>' in page
