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


def test_stage_c_substages_and_timeout_checkpoint(tmp_path):
    from types import SimpleNamespace

    from kelvinscope.batch.runner import fail, init
    from kelvinscope.connectivity import PHASES

    data = batch(tmp_path, [sample()], "--stage", "C", folder="substage")
    item = data["samples"][0]
    assert item["stage_a_scale"]["pcbs"] == 1
    assert item["stage_a_scale"]["pcb_records"] > 0
    pcb = item["pcbs"][0]
    assert list(pcb["c_phases"]) == list(PHASES)
    for ph in PHASES:
        assert pcb["c_phases"][ph]["seconds"] >= 0
        assert "peak_ws_mib" in pcb["c_phases"][ph]
    assert item["substage"] is None
    assert "substage" not in pcb

    # 模拟阶段 C 子阶段超时中断时，fail() 应保留具体子阶段而非笼统的 stage C。
    stalled = init(sample(), SimpleNamespace(stage="C", workers=1, timeout=1))
    stalled["pcbs"] = [{"stages": {"C": "NOT_RUN"}, "diagnostics": []}]
    stalled["active"] = 0
    stalled["stage"] = "C"
    stalled["substage"] = "C3_union_islands"
    fail(stalled, "TIMEOUT", "TIMEOUT", "超过单工程时限，保留已完成阶段")
    assert stalled["status"] == "TIMEOUT"
    diag = stalled["diagnostics"][-1]
    assert diag["stage"] == "C"
    assert diag["substage"] == "C3_union_islands"
    assert "[C/C3_union_islands]" in diag["message"]


def test_max_memory_mib_guardrail(tmp_path):
    batch(tmp_path, [sample()], "--max-memory-mib", "0", code=2, folder="bad0")
    batch(tmp_path, [sample()], "--max-memory-mib", "-5", code=2, folder="badneg")
    batch(tmp_path, [sample()], "--max-memory-mib", "nan", code=2, folder="badnan")

    # 极低阈值必触发 MEMORY_PRESSURE 告警，且不得静默标为 PASS（以原本 PASS 的阶段 A 验证升级）。
    low_data = batch(
        tmp_path, [sample()], "--stage", "A", "--max-memory-mib", "1", folder="lowmema"
    )
    low_a = low_data["samples"][0]
    assert low_a["status"] == "WARN"
    assert low_a["memory_pressure"]["limit_mib"] == 1.0
    assert low_a["memory_pressure"]["peak_mib"] > 1.0
    assert low_data["metrics"]["内存告警"]["numerator"] == 1
    assert low_data["metrics"]["内存告警"]["value"] == 100
    assert any(
        d["code"] == "MEMORY_PRESSURE" and d["level"] == "warning"
        for d in low_a["diagnostics"]
    )

    # 充足阈值在阶段 A 保持 PASS、阶段 C 不误报 MEMORY_PRESSURE。
    high_data = batch(
        tmp_path,
        [sample()],
        "--stage",
        "A",
        "--max-memory-mib",
        "100000",
        folder="highmema",
    )
    high_a = high_data["samples"][0]
    assert high_a["status"] == "PASS"
    assert high_data["metrics"]["内存告警"]["numerator"] == 0
    assert "memory_pressure" not in high_a
    assert not any(d["code"] == "MEMORY_PRESSURE" for d in high_a["diagnostics"])

    high_c = batch(
        tmp_path,
        [sample()],
        "--stage",
        "C",
        "--max-memory-mib",
        "100000",
        folder="highmemc",
    )["samples"][0]
    assert "memory_pressure" not in high_c
    assert not any(d["code"] == "MEMORY_PRESSURE" for d in high_c["diagnostics"])


def test_large_board_auto_serial_downgrade(tmp_path, monkeypatch):
    batch(tmp_path, [sample()], "--large-pcb-mib", "-1", code=2, folder="badmib")
    batch(tmp_path, [sample()], "--large-pcb-records", "-1", code=2, folder="badrec")

    # 端到端验证低阈值触发大板自动降并发，并写入 scheduling 与 CONCURRENCY_DOWNGRADED。
    rows = [sample(BAR, "S1"), sample(EX / "fem/KS-Layers", "S2")]
    data = batch(
        tmp_path,
        rows,
        "--stage",
        "B",
        "--workers",
        "2",
        "--large-pcb-records",
        "500",
        folder="downgrade",
    )
    by_id = {r["sample_id"]: r for r in data["samples"]}
    assert by_id["S2"]["scheduling"]["downgraded"] is True
    assert by_id["S2"]["scheduling"]["effective_workers"] == 1
    assert data["metrics"]["自动降并发"]["numerator"] == 1
    assert data["metrics"]["自动降并发"]["denominator"] == 2
    assert any(
        d["code"] == "CONCURRENCY_DOWNGRADED" for d in by_id["S2"]["diagnostics"]
    )

    # 验证调度层在运行降级大板时严格排空且并发度不超过 1。
    from types import SimpleNamespace

    from kelvinscope.batch import runner

    manifest = tmp_path / "sched.json"
    save(
        manifest,
        {"samples": [sample(BAR, "A1"), sample(EX / "fem/KS-Layers", "BIG"), sample(BAR, "A2")]},
    )
    out = tmp_path / "sched-out"
    live = set()
    max_during_big = 0
    max_normal = 0

    class FakeProc:
        def __init__(self, sid, ticks):
            self.sid = sid
            self.ticks = ticks
            self.exitcode = 0
            self.sentinel = None

        def is_alive(self):
            self.ticks -= 1
            return self.ticks > 0

        def join(self, *_):
            pass

        def close(self):
            pass

    def fake_launch(job, args, folder, scheduling=None):
        nonlocal max_during_big, max_normal
        sid = job[0]["sample_id"]
        live.add(sid)
        if "BIG" in live:
            max_during_big = max(max_during_big, len(live))
        else:
            max_normal = max(max_normal, len(live))
        item = runner.init(job[0], args)
        item["status"] = "PASS"
        item["A"] = "PASS"
        if scheduling:
            item["scheduling"] = scheduling
        dest = folder / sid
        dest.mkdir(parents=True, exist_ok=True)
        return (item, FakeProc(sid, 3), time.monotonic(), dest, folder / f"id-{sid}.json", sid, job[2], job[3])

    def fake_finish(task, reason=None):
        item = task[0]
        live.discard(item["sample_id"])
        item["seconds"] = 0.01
        return item

    monkeypatch.setattr(runner, "launch", fake_launch)
    monkeypatch.setattr(runner, "finish", fake_finish)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    rc = runner.run(
        SimpleNamespace(
            manifest=manifest,
            output=out,
            sample=None,
            category=None,
            stage="B",
            workers=2,
            timeout=60,
            max_memory_mib=None,
            large_pcb_mib=20.0,
            large_pcb_records=500,
            resume=False,
            cancel_file=None,
            evidence=None,
            baseline=None,
        )
    )
    assert rc == 0
    assert max_during_big == 1
    result = read(out / "样本测试结果.json")
    big_row = next(r for r in result["samples"] if r["sample_id"] == "BIG")
    assert big_row["scheduling"]["downgraded"] is True
    assert big_row["scheduling"]["effective_workers"] == 1


def test_real_subprocess_stage_c_timeout_preserves_substage(
    factory, tmp_path, monkeypatch
):
    from kelvinscope.batch import runner
    from kelvinscope.connectivity import PHASES

    # 构造单连通簇密集重叠圆焊盘与钻孔，使真实子进程在 C2/C3 阶段停留足够时间以触发精准超时。
    rows = [head(), record("NET", "N1", {"name": "N1"})]
    for i in range(420):
        x = (i % 21) * 12
        y = (i // 21) * 12
        rows.append(
            pad(
                f"p{i}",
                x=x,
                y=y,
                n="N1",
                layer=1,
                plated=True,
                hole={"type": "ROUND", "diameter": 6},
                defaultPad={"padType": "ROUND", "width": 20, "height": 20},
            )
        )
    proj = factory(rows)
    out = tmp_path / "real-timeout"
    real_monotonic = time.monotonic
    real_sleep = time.sleep
    triggered = False

    def fake_monotonic():
        nonlocal triggered
        if not triggered and out.exists():
            for prog in out.glob("*/progress.json"):
                try:
                    st = read(prog)
                except (OSError, ValueError):
                    continue
                if st.get("stage") == "C" and st.get("substage") in PHASES:
                    triggered = True
                    break
        return real_monotonic() + (1000.0 if triggered else 0.0)

    monkeypatch.setattr(runner.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(runner.time, "sleep", lambda _: real_sleep(0.005))
    res = batch(tmp_path, [sample(proj)], "--stage", "C", "--timeout", "60", code=1, folder="real-timeout")
    assert triggered
    item = res["samples"][0]
    assert item["status"] == "TIMEOUT"
    assert item["stage"] == "C"
    assert item["substage"] in PHASES
    timeout_diag = next(d for d in item["diagnostics"] if d["code"] == "TIMEOUT")
    assert timeout_diag["stage"] == "C"
    assert timeout_diag["substage"] == item["substage"]
    assert f"[C/{item['substage']}]" in timeout_diag["message"]


def test_stage_d_non_shunt_conflict_and_stratified_review(tmp_path):
    from kelvinscope.batch.report import report
    from kelvinscope.batch.stages import recognition

    # 1. 带阻值冲突 + 霍尔非电阻传感 + 无外部双网表 -> Stage D 必为 NEEDS_REVIEW，且 HTML/CSV/JSON 完整展示
    board = {
        "uuid": "pcb-stage-d",
        "name": "P1",
        "components": [
            {
                "id": "r31",
                "ref": "R31",
                "part": "LMJ25NF2P0R002",
                "value": "25mΩ",
                "footprint": "R2512",
                "attributes": {
                    "Manufacturer Part": "LMJ25NF2P0R002",
                    "Description": "合金电阻",
                },
                "pin_names": {"1": "1", "2": "2"},
                "source": {"file": "pcb/P1.epcb2", "line": 10},
            },
            {
                "id": "u_hall",
                "ref": "U99",
                "part": "ISO_HALL_20A",
                "value": None,
                "footprint": "SOP-8",
                "attributes": {"Description": "磁隔离霍尔电流传感器"},
                "pin_names": {"1": "IP+", "2": "IP-", "7": "OUT", "5": "GND"},
                "source": {"file": "pcb/P1.epcb2", "line": 11},
            },
        ],
        "pads": [
            {"id": "p1", "component": "r31", "ref": "R31", "num": "1", "net": "N1", "layers": [1], "islands": [0], "center_mm": [0, 0], "source": {"file": "pcb/P1.epcb2", "line": 12}},
            {"id": "p2", "component": "r31", "ref": "R31", "num": "2", "net": "N2", "layers": [1], "islands": [1], "center_mm": [2, 0], "source": {"file": "pcb/P1.epcb2", "line": 13}},
        ],
        "islands": [
            {"id": 0, "layer": 1, "net": "N1", "region": 0},
            {"id": 1, "layer": 1, "net": "N2", "region": 1},
        ],
        "counts": {"components": 2, "pads": 2},
        "stack": [1],
        "diagnostics": [],
        "source": {"file": "pcb/P1.epcb2", "line": 1},
        "blocked": False,
    }
    row = {"uuid": "pcb-stage-d", "name": "P1", "diagnostics": board["diagnostics"], "stages": {"A": "PASS", "B": "PASS", "C": "PASS", "D": "NOT_RUN", "E": "NOT_RUN"}, "seconds": {"B": 0.1, "C": 0.1, "D": 0.1}}
    item = {
        "sample_id": "S_D",
        "category": "measurement",
        "name": "StageDTest",
        "status": "NEEDS_REVIEW",
        "A": "PASS",
        "expected_pcbs": ["pcb-stage-d"],
        "project_sha256": "abc123",
        "input_sha256": "abc123",
        "seconds": 0.3,
        "peak_bytes": 100 * 2**20,
        "temp_bytes": 0,
        "diagnostics": [],
        "pcbs": [row],
        "version": "0.8.0",
    }
    state = recognition(board, row, item, {}, {"files": {"a.eprj3": "1"}})
    row["stages"]["D"] = state
    assert state == "NEEDS_REVIEW"
    assert row["automatic"]["verification_level"] == "project_only"
    assert row["automatic"]["dual_netlist"] is False
    assert len(row["automatic"]["value_conflicts"]) == 1
    assert len(row["automatic"]["non_shunt_sensors"]) == 1
    assert any(d["code"] == "VALUE_PART_CONFLICT" for d in row["diagnostics"])
    assert any(d["code"] == "NON_SHUNT_SENSING" for d in row["diagnostics"])

    out = tmp_path / "rep"
    out.mkdir()
    report(out, [item], None, False)
    html_text = (out / "真实工程批量测试报告.html").read_text("utf-8")
    csv_text = (out / "样本测试结果.csv").read_text("utf-8-sig")
    assert "VALUE_PART_CONFLICT" in html_text
    assert "NON_SHUNT_SENSING" in html_text
    assert "verification_level" in csv_text and "non_shunt_sensors" in csv_text

