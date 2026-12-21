"""真实 Qt 控件、任务子进程和离线案例。各次运行只写 tmp_path。"""

import csv
import os
import shutil
import socket
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from kelvinscope.gui import field
from kelvinscope.gui.editor import select_pad
from kelvinscope.gui.service import destination, read, sha
from kelvinscope.gui.style import theme
from kelvinscope.gui.window import DEMO_GROUPS, DEMOS, Window, examples

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[2]
BAR = ROOT / "examples/fem/K01-Bar"
DUAL = ROOT / "examples/fem/KS-Layers"
REV = ROOT / "examples/revision"
KELVIN_SHUNT = ROOT / "examples/showcase/kelvin-shunt-demo"
DUAL_CROSSTALK = ROOT / "examples/showcase/dual-shunt-crosstalk"
B41 = ROOT / "examples/showcase/b41-ina219"


@pytest.fixture(scope="module")
def app():
    before = os.environ.get("QT_QPA_PLATFORM")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance() or QApplication([])
    theme(app)
    yield app
    if before is None:
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = before


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", str(tmp_path / "missing-cli.exe"))
    win = Window(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    win.show()
    app.processEvents()
    yield win
    win.allow_close = True
    win.close()
    wait_for(
        lambda: not win.process
        and not win.close_when_idle
        and not win.canvas.pool.activeThreadCount(),
        10,
    )
    win.deleteLater()
    app.processEvents()


def wait_for(fn, timeout=100):
    until = time.monotonic() + timeout
    while not fn():
        assert time.monotonic() < until, "Qt 任务超时"
        QTest.qWait(15)
    QApplication.processEvents()


def done(win, fail=False):
    wait_for(lambda: win.process is None)
    assert bool(win.last_error) == fail, win.log.toPlainText()[-1800:]


def run_demo(win, target):
    win.demo(target)
    done(win)
    assert "solve" in win.results
    wait_for(lambda: not win.canvas.loading)
    wait_for(
        lambda: win.canvas.image is not None
        or (
            not win.canvas.loading
            and not win.canvas.timer.isActive()
            and not win.canvas.pool.activeThreadCount()
            and not win.canvas.infotext.startswith("正在")
        )
    )
    assert win.canvas.image, win.canvas.infotext


def test_window_and_docks(window):
    w = window
    assert w.stack.currentIndex() == 0 and examples().is_dir()
    w.open_path(BAR)
    done(w)
    for width, height in [(1366, 768), (1920, 1080)]:
        w.resize(width, height)
        w.reset_layout()
        QApplication.processEvents()
        assert w.width() == width and w.height() == height
        assert w.canvas.width() > 600 and w.canvas.height() > 250
        assert not w.grab().isNull()
    for i, dock in enumerate((w.left, w.right, w.bottom)):
        w.toggle(i)
        assert dock.isHidden()
    w.reset_layout()
    assert w.bottom.isVisible()
    w.show_home()
    assert not w.board and not any(w.canvas.paths.values()) and not w.watcher.files()


@pytest.mark.parametrize("file", [True, False])
def test_chinese_drop_readonly(window, tmp_path, file):
    path = shutil.copytree(BAR, tmp_path / "你好 PCB")
    entry = next(path.glob("*.eprj3"))
    before = {p: sha(p) for p in path.rglob("*") if p.is_file()}
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(entry if file else path))])
    args = (Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    drag = QDragEnterEvent(QPointF(30, 30), *args)
    window.dragEnterEvent(drag)
    assert drag.isAccepted()
    window.dropEvent(QDropEvent(QPointF(30, 30), *args))
    done(window)
    assert Path(window.state["path"]) == entry
    with pytest.raises(ValueError):
        destination(window.state, path / "x.kscope")
    assert before == {p: sha(p) for p in path.rglob("*") if p.is_file()}


def test_canvas_pick_edit_and_reject(window):
    w = window
    run_demo(w, "revision")
    w.edit()
    e = w.editor
    e.tabs.setCurrentIndex(2)
    e.ports.setCurrentCell(0, 2)
    e.canvas_pick()
    cv = w.canvas
    pad = select_pad(w.board, w.state["config"]["channels"][0]["sources"][0])
    xy = QPointF(*pad["center_mm"])
    pt = cv.transform().map(xy)
    cv.zoom(pt, 1.7)
    assert (cv.world(pt) - xy).manhattanLength() < 1e-8
    QTest.mouseClick(cv, Qt.LeftButton, pos=pt.toPoint())
    assert e.isVisible() and w.pick is None
    assert e.collect()["channels"][0]["sources"][0]["id"] == pad["id"]
    e.inputs["rho"].setText("-1")
    e.apply()
    assert "输入错误" in e.error.text() and w.results
    e.inputs["rho"].setText("1.76e-8")
    e.apply()
    assert not w.results and "失效" in w.status.text()
    assert not cv.visible({"role": "boundary", "layer": 1})
    assert not cv.visible({"role": "constraint", "layer": 1})


def test_matrix_network_layers(window):
    w = window
    run_demo(w, "dual")
    w.matrix_pick(0, 2)
    assert w.canvas.excite == 1 and w.canvas.ch == 0 and w.canvas.nets
    w.network(0, 0)
    w.isolate.setChecked(True)
    assert w.canvas.isolate and len(w.canvas.nets) == 1
    w.solo(True)
    assert sum(v[0] for v in w.canvas.layers.values()) == 1
    w.solo(False)
    assert all(v[0] for v in w.canvas.layers.values())
    w.case.setCurrentIndex(0)
    assert "—" in w.properties[2].toPlainText()
    w.unfocus()
    assert not w.canvas.nets


def test_cancel_late_result_and_recovery(window):
    w = window
    run_demo(w, "bar")
    old = w.results
    w.calculate("solve")
    gen = w.generation
    proc = w.process
    assert proc.waitForStarted(5000)
    w.cancel()
    assert w.process is None and w.results is old
    w.ask_unsaved = lambda operation: "discard"
    w.demo("dual")
    w.finish(gen, 0)
    assert w.process is not None
    done(w)
    assert w.results["solve"]["order"] == ["A", "B"]


def test_bad_job_keeps_results(window, tmp_path):
    w = window
    run_demo(w, "bar")
    old = w.results
    w.ask_unsaved = lambda operation: "discard"
    w.open_path(tmp_path / "失效工程.eprj3")
    done(w, True)
    assert w.results is old and w.diag.rowCount()
    w.start("solve", dict(w.state, config=dict(w.state["config"], rho_ohm_m=-1)))
    done(w, True)
    assert w.results is old and w.bottom.currentIndex() == 0
    w.calculate("solve")
    done(w)


def test_multi_board_blocked(window):
    w = window
    w.open_path(DUAL, pcb="K03-open")
    done(w)
    assert w.board["blocked"] and w.pcb.count() > 1
    assert w.bottom.currentWidget() is w.preparation
    assert w.readiness["status"] == "已阻断"
    assert "真实物理断路" in w.preparation.item(0, 2).text()
    assert w.readiness["items"][0]["diagnostic"] in w.board["diagnostics"]
    w.preparation.cellClicked.emit(0, 0)
    assert w.canvas.nets == {w.readiness["items"][0]["diagnostic"]["net"]}
    w.calculate("solve")
    assert not w.process and "阻断" in w.status.text()
    w.severity.setCurrentIndex(1)
    assert w.filtered and all(d["level"] == "error" for d in w.filtered)
    w.locate_error(0, 0)
    w.open_path(DUAL, pcb="K03-unfilled")
    done(w)
    assert w.readiness["status"] == "已阻断"
    assert any("缺失铜面" in r["subject"] for r in w.readiness["items"])
    assert any("证据不足" in r["evidence"] for r in w.readiness["items"])


def test_preparation_updates_before_solve(window):
    w = window
    w.open_path(BAR)
    done(w)
    assert w.readiness["status"] == "需确认"
    cfg = read(ROOT / "examples/dc/bar.json")
    w.configure(cfg, "用户确认")
    assert w.readiness["status"] == "可继续计算"
    assert not w.process and not w.results
    assert "readiness" not in w.state
    w.board["stages"] = {"D": "NEEDS_REVIEW"}
    w.refresh_preparation()
    assert "需确认" in w.bottom.tabText(w.preparation_tab)
    w.board["stages"]["B"] = "BLOCKED"
    w.refresh_preparation()
    assert "已阻断" in w.bottom.tabText(w.preparation_tab)
    del w.board["stages"]
    w.configure(dict(cfg, sink=cfg["source"]), "重合端口")
    assert w.readiness["status"] == "已阻断"
    assert any("SHORT" in r["evidence"] for r in w.readiness["items"])
    assert not w.results


def test_preparation_unknown_version_never_auto_starts(window, tmp_path):
    folder = shutil.copytree(BAR, tmp_path / "uncalibrated")
    pcb = next((folder / "pcb").glob("*.epcb2"))
    pcb.write_bytes(pcb.read_bytes().replace(b"4.1.126", b"4.1.128"))
    w = window
    w.open_path(folder, config=read(ROOT / "examples/dc/bar.json"), demo="bar")
    done(w)
    assert any(d["code"] == "OTHER_VERSION" for d in w.board["diagnostics"])
    assert w.readiness["status"] == "已阻断" and not w.results
    assert "4.1.128" in w.preparation.item(0, 2).text()


def unverified_project(factory):
    from conftest import head, pad, record

    rect = [["R", 0, 100, 100, 100, 0, 0]]
    return factory(
        [
            head(),
            record("BOARD", "board", {"path": rect}),
            pad("a", 20, 50),
            pad("b", 80, 50),
            record(
                "POUR",
                "plane",
                {
                    "layerId": 1,
                    "netName": "N",
                    "path": rect,
                    "pourType": {"pourType": "SOLID", "fineness": 4},
                },
                10,
            ),
            record(
                "POURED",
                ["POURED", "plane"],
                {
                    "pourFill": [
                        {
                            "fill": True,
                            "strokeWidth": 0,
                            "path": [[2, 2, "L", 98, 2, 98, 98, 2, 98, 2, 2]],
                        }
                    ]
                },
                5,
            ),
        ]
    )


def test_preparation_open_from_unverified_cache(window, factory, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "isolated"))
    entry = unverified_project(factory)

    def snapshot():
        return {p: sha(p) for p in entry.parent.rglob("*") if p.is_file()}

    original = snapshot()
    w = window
    w.open_path(entry)
    done(w)
    assert w.board["blocked"] and w.readiness["status"] == "已阻断"
    i = next(
        i for i, r in enumerate(w.readiness["items"]) if r["subject"] == "OPEN · N"
    )
    assert w.preparation.item(i, 0).text() == "需复核"
    assert "衍生 OPEN" in w.preparation.item(i, 2).text()
    assert "plane" in w.preparation.item(i, 2).text()
    assert w.revalidate_button.isVisible() and not w.revalidate_button.isEnabled()
    assert "未安装" in w.revalidate_button.toolTip() and "未安装" in w.revalidate_hint.text()
    w.calculate("solve")
    assert not w.process and snapshot() == original


@pytest.mark.parametrize("fault", ["", "empty", "drc", "gerber", "cancel"])
def test_revalidation_wizard(window, factory, tmp_path, monkeypatch, fault):
    from PySide6.QtCore import QProcess
    from PySide6.QtWidgets import QFileDialog

    from kelvinscope.gui import window as desktop
    from kelvinscope.proof import METHOD, digest

    # 只在测试进程启动命令中注入替身。真实子进程仍运行 service 的完整任务协议。
    bootstrap = """
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tests/unit"))
from revalidation_stub import EditorStub
from kelvinscope import revalidation
stub = EditorStub(sys.argv.pop(1), sys.argv.pop(1))
revalidation.cli = stub.cli
revalidation.compare_cam = stub.compare_cam
runpy.run_module("kelvinscope.gui.service", run_name="__main__")
"""

    class OfflineProcess(QProcess):
        def start(self, exe, args):
            if read(Path(args[-1]) / "job.json")["kind"] in ("probe", "revalidate"):
                args = [*args[:args.index("-m")], "-c", bootstrap, str(tmp_path), fault, args[-1]]
            super().start(exe, args)

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "isolated"))
    monkeypatch.setattr(desktop, "QProcess", OfflineProcess)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    entry = unverified_project(factory)
    original = {p: sha(p) for p in entry.parent.rglob("*") if p.is_file()}
    w = window
    w.open_path(entry)
    done(w)
    assert w.readiness["status"] == "已阻断" and w.revalidate_button.isEnabled()
    w.revalidate_button.click()
    assert w.process and w.job == "revalidate"
    if fault == "cancel":
        wait_for(lambda: "重铺并保存隔离副本" in w.log.toPlainText())
        w.cancel()
    done(w, fail=fault not in ("", "cancel"))
    assert Path(w.state["path"]) == entry and w.readiness["status"] == "已阻断"
    assert not w.state.get("proof") and w.board["blocked"]
    if fault:
        assert not w.delivery and not list(tmp_path.rglob("pour-proof.json"))
        if fault != "cancel":
            error = read(next(tmp_path.rglob("pour-proof-failure.json")))
            assert not error["proof_generated"] and error["stage"] in w.last_error
    else:
        assert w.load_copy_button.isVisible() and "复验通过" in w.status.text()
        w.load_copy_button.click()
        done(w)
        assert Path(w.state["path"]) != entry
        proof_path = Path(w.state["proof"])
        proof = read(proof_path)
        assert proof_path.parent / "project" == Path(w.state["path"]).parent
        assert proof["method"] == METHOD
        assert proof["input_sha256"] == digest(w.state["stamps"][0]["files"]) != proof["source_input_sha256"]
        assert w.readiness["status"] in ("可继续计算", "需确认")
        assert not w.board["blocked"] and not w.readiness["needs_revalidation"]
        assert w.board["pour_proof"]["sha256"] == sha(proof_path)
        assert not w.results and w.session_path == ""
    assert original == {p: sha(p) for p in entry.parent.rglob("*") if p.is_file()}


def test_save_reopen_history_and_input_change(window, tmp_path):
    w = window
    path = shutil.copytree(BAR, tmp_path / "分析 输入")
    cfg = read(ROOT / "examples/dc/bar.json")
    w.open_path(path, config=cfg, confirmed=True)
    done(w)
    w.calculate("solve")
    done(w)
    w.toggle(1)
    archive = tmp_path / "独立 项目.kscope"
    w.start("save", target=archive)
    done(w)
    w.start("save", target=archive)
    done(w)
    digest = sha(archive)
    assert archive.stat().st_size > 0
    w.show_home()
    w.open_path(archive)
    done(w)
    assert w.results and w.right.isHidden()
    entry = next(path.glob("*.eprj3"))
    entry.write_bytes(entry.read_bytes() + b"\n")
    wait_for(lambda: w.state.get("changed"), 10)
    assert not w.results
    assert w.readiness["status"] == "已阻断"
    w.ask_unsaved = lambda operation: "discard"
    w.open_path(archive)
    done(w)
    assert not w.results and "结果待复核" in w.status.text()
    assert w.readiness["status"] == "需确认"
    assert sha(archive) == digest
    w.start("save", target=archive)
    done(w, True)
    assert "另存" in w.last_error and sha(archive) == digest


def test_sources_readable_and_consistent(window, tmp_path):
    from kelvinscope.dc import solve_project

    w = window
    run_demo(w, "bar")
    rows = w.readiness["items"]
    row = next(i for i, r in enumerate(rows) if r["subject"] == "铜厚")
    assert w.preparation.item(row, 0).text() == "模型假设"
    assert w.preparation.item(row, 2).text() == "35 µm"
    for i, r in enumerate(rows):
        if "source_item" in r:
            assert w.preparation.rowHeight(i) < 48
            assert not set("{}[]") & set(r["evidence"])
    w.locate_preparation(row, 0)
    details = w.properties[0].toPlainText()
    assert "原始值" in details and "转换依据" in details and "片电阻" in details
    assert "{" not in details + w.properties[1].toPlainText()
    target = tmp_path / "report"
    w.start("export", target=target)
    done(w)
    summary = w.readiness["source_summary"]
    assert solve_project(BAR, w.state["config"])["source_summary"] == summary
    assert read(target / "analysis.json")["source_summary"] == summary
    for filename in ("dc.json", "view.json"):
        assert read(target / "solve" / filename)["source_summary"] == summary
    assert read(target / "solve/source-summary.json") == summary
    for filename in ("index.html", "solve/dc.html"):
        page = (target / filename).read_text("utf8").split('class="source-summary"')[1]
        assert "35 µm" in page and "模型假设" in page and "原始值" in page
        assert "&quot;layer&quot;" not in page


def test_ctrl_s_migrates_only_to_new_file(window, tmp_path, monkeypatch):
    import hashlib
    import json
    import zipfile

    from PySide6.QtWidgets import QFileDialog

    from kelvinscope.gui import service

    w = window
    run_demo(w, "bar")
    original = tmp_path / "seed.kscope"
    w.start("save", target=original)
    done(w)
    w.show_home()
    old = tmp_path / "旧会话.kscope"
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(old, "x") as dst:
        files = json.loads(src.read("sha256.json"))
        meta = json.loads(src.read("session.json"))
        meta["format"] = service.LEGACY_SESSION_FORMAT
        meta["state"].pop("provenance")
        raw = json.dumps(meta).encode()
        files["session.json"] = hashlib.sha256(raw).hexdigest()
        for name in files:
            dst.writestr(name, raw if name == "session.json" else src.read(name))
        dst.writestr("sha256.json", json.dumps(files))
    before = sha(old)
    w.open_path(old)
    done(w)
    assert "另存" in w.status.text() and w.state["migration_pending"]
    new = tmp_path / "新会话.kscope"
    for dest in ("", str(old), str(new)):
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_, dest=dest: (dest, ""))
        w.save()
        done(w)
        assert sha(old) == before
        if not new.exists():
            assert w.dirty and w.state["migration_pending"]
    assert w.session_path == str(new) and not w.dirty and not w.state.get("migration_pending")
    assert w.save()
    done(w)
    with zipfile.ZipFile(new) as archive:
        saved = json.loads(archive.read("session.json"))
        assert saved["format"] == service.SESSION_FORMAT
        assert saved["state"]["config"] == meta["state"]["config"]
        for name, checksum in files.items():
            if name != "session.json":
                assert hashlib.sha256(archive.read(name)).hexdigest() == checksum
    assert sha(old) == before


def test_grid_noise_is_highlighted_and_unrecommended(window):
    cfg = read(REV / "config.json")
    cfg["cases_a"] = [{"X": 0}]
    window.open_path(REV / "before", config=cfg, confirmed=True)
    done(window)
    window.calculate("optimize")
    done(window)
    channel = window.results["optimize"]["channels"][0]
    assert not channel["recommended"] and channel["grid_stability"]["status"] == "indistinguishable_from_grid_noise"
    item = window.ranks.item(0, 1)
    assert item.text() == "当前网格无法可靠区分"
    assert item.background().style() != Qt.NoBrush
    assert "当前网格无法可靠区分" in window.properties[3].toPlainText()
    assert_grid_display(window)


def test_revision_recommendation_export_and_restore(window, tmp_path):
    w = window
    run_demo(w, "revision")
    w.calculate("optimize")
    done(w)
    assert w.ranks.rowCount() and w.canvas.mode == 8
    w.candidate(0)
    w.calculate("compare")
    done(w)
    assert w.canvas.diff and w.compare_table.rowCount() == 3
    row = w.compared[1]
    assert 0 < row["Ep_ma"] < row["Er_ma"] < row["E0_ma"]
    for mode in (9, 10, 11):
        w.mode.setCurrentIndex(mode)
        assert not w.canvas.grab().isNull()
    old = w.results
    w.start("compare", dict(w.state, after=str(tmp_path / "absent")))
    done(w, True)
    assert w.results is old and Path(w.state["after"]) == REV / "after"
    target = tmp_path / "导出 报告"
    w.start("export", target=target)
    done(w)
    for key in (
        "PCB.png",
        "compare.png",
        "index.html",
        "solve/dc.html",
        "compare/index.html",
        "analysis.json",
        "optimize/recommended.json",
    ):
        assert (target / key).stat().st_size > 0
    for kind, filename in (("solve", "dc.json"), ("optimize", "optimization.json"), ("compare", "comparison.json")):
        run = read(target / kind / filename)
        assert run["source_summary"] == read(target / kind / "source-summary.json")
        assert run["source_summary"] == read(target / kind / "view.json")["source_summary"]
    assert run["revised_source_summary"] != run["source_summary"]
    for summary_key in ("source_summary", "revised_source_summary"):
        items = {r["key"]: r for r in run[summary_key]["parameters"]}
        assert items["mesh"]["value"]["steps_mm"][-1] == 0.08
    with (target / "工况.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    assert (
        len(rows) == 4
        and rows[1][6] == ""
        and float(rows[2][5]) == pytest.approx(row["E0_ma"])
    )
    archive = tmp_path / "工作区.kscope"
    w.start("save", target=archive)
    done(w)
    w.show_home()
    w.open_path(archive)
    done(w)
    assert len(w.results) == 3 and w.canvas.mode == 11 and w.canvas.diff
    assert w.compared[1] == row


@pytest.mark.parametrize("key", ["bar", "dual", "revision"])
def test_cli_gui_numeric_identity(window, tmp_path, key):
    from kelvinscope.cli import main

    w = window
    spec = next(item for item in DEMOS if item["key"] == key)
    run_demo(w, key)
    cfg = ROOT / "examples" / spec["config"]
    direct = read(cfg)
    direct.pop("optimization", None)
    import json

    config = tmp_path / "direct.json"
    config.write_text(json.dumps(direct), "utf8")
    target = tmp_path / "cli"
    assert main(
        ["solve", w.state["path"], "--config", str(config), "-o", str(target)]
    ) in (0, 1)
    cli = read(target / "dc.json")
    gui = read(Path(w.dirs["solve"]) / "dc.json")
    assert cli["status"] == gui["status"]
    assert cli["levels"] == gui["levels"]
    assert cli.get("fields", cli.get("field")) == gui.get("fields", gui.get("field"))


def _assert_nested_close(a, b, rtol=1e-9, atol=1e-11):
    assert type(a) is type(b)
    if isinstance(a, dict):
        assert a.keys() == b.keys()
        for k in a:
            _assert_nested_close(a[k], b[k], rtol=rtol, atol=atol)
    elif isinstance(a, list):
        assert len(a) == len(b)
        for x, y in zip(a, b, strict=True):
            _assert_nested_close(x, y, rtol=rtol, atol=atol)
    elif isinstance(a, float):
        assert a == pytest.approx(b, rel=rtol, abs=atol)
    else:
        assert a == b


@pytest.mark.parametrize("key", ["kelvin_shunt", "dual_crosstalk", "b41_ina219"])
def test_showcase_cli_gui_numeric_identity(window, tmp_path, key):
    from kelvinscope.cli import main

    w = window
    spec = next(item for item in DEMOS if item["key"] == key)
    run_demo(w, key)
    cfg = ROOT / "examples" / spec["config"]
    direct = read(cfg)
    direct.pop("optimization", None)
    import json

    config = tmp_path / "direct.json"
    config.write_text(json.dumps(direct), "utf8")
    target = tmp_path / "cli"
    args = ["solve", w.state["path"], "--config", str(config), "-o", str(target)]
    if w.state.get("proof"):
        args += ["--pour-proof", w.state["proof"]]
    assert main(args) in (0, 1)
    cli = read(target / "dc.json")
    gui = read(Path(w.dirs["solve"]) / "dc.json")
    assert cli["status"] == gui["status"]
    _assert_nested_close(cli["levels"], gui["levels"])
    _assert_nested_close(
        cli.get("fields", cli.get("field")),
        gui.get("fields", gui.get("field")),
        rtol=1e-12,
        atol=1e-12,
    )


def test_high_dpi_native_window(tmp_path):
    code = """from PySide6.QtWidgets import QApplication
from kelvinscope.gui.window import DEMOS, Window, QSettings
app=QApplication([])
w=Window(QSettings("display.ini",QSettings.IniFormat))
w.resize(1366,768)
w.show()
app.processEvents()
assert w.devicePixelRatio()>=2 and w.grab().width()>=2732
assert len(w.demo_buttons)==len(DEMOS)
assert w.welcome_box.width()<=w.welcome_scroll.viewport().width()
assert w.welcome_scroll.verticalScrollBar().maximum()==0
w.resize(683,384)
app.processEvents()
assert w.welcome_box.width()<=w.welcome_scroll.viewport().width()
w.close()"""
    subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=tmp_path,
        check=True,
        timeout=60,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="2"),
    )


def test_offline_analysis(window, tmp_path, monkeypatch):
    # Cover child interpreters as well as the Qt process. A file proves that
    # sitecustomize was actually loaded for both parsing and solving.
    flag = tmp_path / "network.txt"
    hook = tmp_path / "sitecustomize.py"
    hook.write_text(
        """import socket,os
def deny(*a,**kw):
    raise RuntimeError("network disabled")
socket.socket.connect=socket.socket.connect_ex=socket.create_connection=socket.getaddrinfo=deny
with open(os.environ["KS_OFFLINE_TRACE"],"a") as f:f.write("blocked\\\\n")
""",
        "utf8",
    )
    monkeypatch.setenv("KS_OFFLINE_TRACE", str(flag))
    monkeypatch.setenv(
        "PYTHONPATH", str(tmp_path) + os.pathsep + os.environ.get("PYTHONPATH", "")
    )

    def deny(*a, **kw):
        raise AssertionError("network attempt")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    run_demo(window, "bar")
    assert flag.read_text().count("blocked") >= 2


def test_signed_field_and_precise_hit():
    pts = np.array([[[0.0, 0.0], [2, 0], [0, 2]], [[1.0, 2.0], [2, 1], [2, 2]]])
    v = np.array([-0.75, 0.25])
    limits = field.scale([(1, pts, v, None)], 2, None)
    assert limits == (-0.75, 0.75)
    assert field.hit(pts, (0.25, 0.25), field.bounds(pts)).tolist() == [0]
    assert not field.hit(pts, (1.25, 1.25)).size
    image = field.raster(pts, v, 2, limits, 20, 20, 0, 20, 10)
    assert image[17, 2, 2] > image[17, 2, 0]
    assert image[1, 18, 0] > image[1, 18, 2]
    assert image[7, 12, 3] == 0


def test_four_layer_fem_and_via_views(window):
    w = window
    cfg = read(ROOT / "examples/fem/l4.json")
    w.open_path(DUAL, config=cfg, confirmed=True)
    done(w)
    assert len(w.canvas.layers) == 4
    w.calculate("solve")
    done(w)
    wait_for(
        lambda: (
            bool(w.canvas.image)
            or bool(w.canvas.infotext and "正在" not in w.canvas.infotext)
        )
    )
    assert w.canvas.image and w.vias()
    for m in (12, 13):
        w.mode.setCurrentIndex(m)
        assert not w.canvas.grab().isNull()
    w.select(w.board["vias"][0])
    assert "孔径" in w.properties[0].toPlainText()


def test_manual_differential_from_blank_controls(window):
    from PySide6.QtWidgets import QTableWidgetItem

    w = window
    w.open_path(REV / "before")
    done(w)
    w.edit()
    e = w.editor
    e.apply()
    assert "指定阻值" in e.error.text()
    for i, value in enumerate(("电流一", "0.005", "1", "1", "plus")):
        e.channels.item(0, i).setText(value)
    e.cases.setItem(0, 0, QTableWidgetItem("5"))
    e.inputs["steps"].setText("0.25, 0.15, 0.10")
    spec = read(REV / "config.json")["channels"][0]
    for row in range(e.ports.rowCount()):
        role = e.ports.item(row, 1).data(Qt.UserRole)
        if role in spec:
            pad = select_pad(
                w.board, spec[role][0] if role == "sources" else spec[role]
            )
            e.assign(pad, row)
    e.apply()
    assert w.state["confirmed"], e.error.text()
    w.calculate("solve")
    done(w)
    assert w.results["solve"]["levels"][-1]["cases"][0]["readings"][0]["actual_a"] == 5


def test_contact_switch_invalidates_field(window):
    w = window
    run_demo(w, "revision")
    cfg = deepcopy(w.state["config"])
    cfg["optimization"]["contacts"] = {"小接触": {"X": {"shunt_out": [0, 0, 0.1, 0.1]}}}
    w.configure(cfg, "test")
    w.calculate("solve")
    done(w)
    w.contact.setCurrentIndex(1)
    assert not w.canvas.image and "solve" not in w.results
    w.calculate("solve")
    done(w)
    assert w.results["solve"]["settings"]["channels"][0]["shunt_out"]["contact_mm"] == [
        0,
        0,
        0.1,
        0.1,
    ]
    assert w.state["source_summary"] == w.results["solve"]["source_summary"]
    contacts = next(r for r in w.state["source_summary"]["parameters"] if r["key"] == "contact_area")
    assert contacts["records"][1]["value"] == [0, 0, 0.1, 0.1]
    assert contacts["records"][1]["contact"] == "小接触"


def test_modified_session_is_rejected(window, tmp_path):
    import zipfile

    w = window
    run_demo(w, "bar")
    w.ask_unsaved = lambda operation: "discard"
    target = tmp_path / "a.kscope"
    w.start("save", target=target)
    done(w)
    bad = tmp_path / "bad.kscope"
    with zipfile.ZipFile(target) as src, zipfile.ZipFile(bad, "x") as out:
        for name in src.namelist():
            out.writestr(name, b"{}" if name == "solve/view.json" else src.read(name))
    old = w.results
    w.open_path(bad)
    done(w, True)
    assert "摘要损坏" in w.last_error and w.results is old


def test_diff_uses_area_delta_not_whole_rewritten_pour(tmp_path):
    from kelvinscope.gui.service import cache_diff, write

    square = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
    }
    primitive = {"layer": 1, "geometry": square}
    write(
        tmp_path / "geometry_diff.json",
        {
            "layers": [{"layer": 1, "common": square, "added": None, "removed": None}],
            "changes": [
                {"type": "POURED", "before": primitive, "after": primitive},
                {"type": "ARC", "before": primitive, "after": None},
            ],
        },
    )
    cache_diff(tmp_path)
    assert [v[1] for v in read(tmp_path / "diff-index.json")] == [
        "common",
        "added",
        "removed",
        "before",
    ]


def test_only_optimize_selected_channel(window):
    w = window
    cfg = read(ROOT / "examples/dc/differential.json")
    w.open_path(DUAL, config=cfg, confirmed=True)
    done(w)
    w.edit()
    e = w.editor
    e.tabs.setCurrentIndex(1)
    e.channels.setCurrentCell(1, 0)
    e.only_channel()
    fixed = e.collect()["optimization"]["fixed"]
    assert fixed == {cfg["channels"][0]["name"]: ["plus", "minus"]}
    e.reject()
    assert w.state["config"] == cfg

def test_switch_default_contact_without_explicit_state(window):
    run_demo(window, "dual")
    window.state.pop("contact", None)
    window.channel.blockSignals(True)
    window.channel.setCurrentIndex(1)
    window.channel.blockSignals(False)
    window.switch_values()
    assert window.canvas.ch == 1 and "solve" in window.results
    assert not window.state.get("changed")


def test_same_bounds_board_switch_clears_stale_layer_cache(window):
    w = window
    w.open_path(REV / "before")
    done(w)
    wait_for(lambda: not w.canvas.loading)
    w.canvas.grab()
    before_img = w.canvas.cache[1][2].copy()
    assert before_img.constBits().tobytes().count(0) < before_img.sizeInBytes()

    w.open_path(REV / "after")
    w.canvas.grab()  # paint during/before geometry_loaded must not cache empty layer
    done(w)
    wait_for(lambda: not w.canvas.loading)
    w.canvas.grab()
    after_img = w.canvas.cache[1][2].copy()
    assert after_img.constBits().tobytes().count(0) < after_img.sizeInBytes()
    assert after_img != before_img


def test_welcome_groups_menu_and_layout(window):
    w = window
    assert w.stack.currentIndex() == 0
    expected_keys = [
        "kelvin_shunt",
        "dual_crosstalk",
        "b41_ina219",
        "bar",
        "dual",
        "revision",
    ]
    assert [spec["key"] for spec in DEMOS] == expected_keys
    assert list(w.demo_buttons) == expected_keys
    assert list(w.demo_actions) == expected_keys
    for spec in DEMOS:
        btn = w.demo_buttons[spec["key"]]
        act = w.demo_actions[spec["key"]]
        assert spec["title"] in btn.text()
        assert act.text() == spec["title"]
        assert act.isEnabled()
        assert btn.objectName() == (
            "demo_featured" if spec["group"] == "showcase" else "demo"
        )

    menu_actions = w.demo_menu.actions()
    headers = [a.text() for a in menu_actions if not a.isSeparator() and not a.isEnabled()]
    assert headers == [title for _, title in DEMO_GROUPS]
    enabled_titles = [
        a.text() for a in menu_actions if not a.isSeparator() and a.isEnabled()
    ]
    assert enabled_titles == [spec["title"] for spec in DEMOS]
    assert any(a.isSeparator() for a in menu_actions)

    for bad in (True, False, -1, len(DEMOS), "nonexistent"):
        w.last_error = ""
        w.demo(bad)
        assert w.last_error and w.stack.currentIndex() == 0 and w.process is None

    for width, height in [(1366, 768), (1920, 1080)]:
        w.resize(width, height)
        QApplication.processEvents()
        vp = w.welcome_scroll.viewport()
        assert w.welcome_scroll.verticalScrollBar().maximum() == 0
        assert w.welcome_scroll.horizontalScrollBar().maximum() == 0
        prev_bottom = -1
        for key in expected_keys:
            btn = w.demo_buttons[key]
            assert btn.isVisible()
            assert btn.width() >= btn.sizeHint().width()
            assert btn.height() >= btn.sizeHint().height()
            top_left = btn.mapTo(vp, QPoint(0, 0))
            bottom_right = btn.mapTo(vp, QPoint(btn.width() - 1, btn.height() - 1))
            assert 0 <= top_left.x() and bottom_right.x() < vp.width()
            assert 0 <= top_left.y() and bottom_right.y() < vp.height()
            assert top_left.y() > prev_bottom
            prev_bottom = bottom_right.y()


def assert_grid_display(w):
    import json

    folder = Path(w.dirs["optimize"])
    raw = read(folder / "optimization.json")
    page = (folder / "index.html").read_text("utf8")
    embedded = json.loads(page.split('id="data">')[1].split("</script>")[0])
    headers = [w.ranks.horizontalHeaderItem(j).text() for j in range(w.ranks.columnCount())]
    assert headers[1:6] == ["可靠性状态", "最坏 mA", "预测改善 mA", "网格波动 mA", "接触/偏移余量 mA"]
    for i, c in enumerate(w.results["optimize"]["channels"]):
        g = c["grid_stability"]
        assert g == raw["channels"][i]["grid_stability"] == embedded["channels"][i]["grid_stability"]
        assert g["groups"] and g["target_changes"]["baseline"]
        assert g["fine_top_k"] == raw["channels"][i].get("pair_order", [])[:5]
        if c["top"]:
            assert g["target_changes"]["best"] and g["coarse_top_k"]
            assert g["status"] == c["top"][0]["reliability_status"]
        if c["recommended"]:
            assert g["predicted_improvement_a"] > g["grid_fluctuation_a"]
        if i == w.canvas.ch:
            for j, q in enumerate(c["top"]):
                assert w.ranks.item(j, 1).text() == q["reliability_label"]
                for col, key in [(3, "improvement_ma"), (4, "mesh_ma"), (5, "margin_ma")]:
                    assert w.ranks.item(j, col).text() == f"{q[key]:.6g}"


def test_showcase_kelvin_shunt_demo_flow(window, tmp_path):
    w = window
    w.demo_buttons["kelvin_shunt"].click()
    wait_for(lambda: "solve" in w.results and w.process is None, timeout=120)
    assert not w.last_error, w.log.toPlainText()[-1800:]
    wait_for(lambda: not w.canvas.loading and w.canvas.image is not None)
    assert w.state["demo"] == "kelvin_shunt"
    assert w.board["blocked"] is False
    assert Path(w.state["after"]).resolve() == (KELVIN_SHUNT / "after").resolve()
    assert len(w.state["stamps"]) == 2
    watched = {Path(p).resolve() for p in w.watcher.files()}
    assert (KELVIN_SHUNT / "after/kelvin-shunt-demo.eprj3").resolve() in watched
    assert w.results["solve"]["status"] == "stable"
    assert w.results["solve"]["order"] == ["I_MAIN"]

    w.calculate("optimize")
    done(w)
    assert_grid_display(w)
    assert w.ranks.rowCount() > 0 and w.canvas.mode == 8
    w.candidate(0)

    w.calculate("compare")
    done(w)
    assert w.canvas.diff and w.compare_table.rowCount() == 3
    assert w.results["compare"]["stable"] is True
    assert w.results["compare"]["unrelated"] == []
    assert w.compared[0]["actual_gain_pct"] is None
    row = w.compared[1]
    assert row["E0_ma"] > 1000 and row["Er_ma"] < 10 and row["actual_gain_pct"] > 99.0

    archive = tmp_path / "kelvin-shunt.kscope"
    w.start("save", target=archive)
    done(w)
    w.show_home()
    w.open_path(archive)
    done(w)
    assert len(w.results) == 3 and w.canvas.diff
    assert Path(w.state["after"]).resolve() == (KELVIN_SHUNT / "after").resolve()
    assert w.compared[1] == row


def test_showcase_dual_shunt_crosstalk_demo_flow(window, tmp_path):
    w = window
    w.demo_buttons["dual_crosstalk"].click()
    wait_for(lambda: "solve" in w.results and w.process is None, timeout=120)
    assert not w.last_error, w.log.toPlainText()[-1800:]
    wait_for(lambda: not w.canvas.loading and w.canvas.image is not None)
    assert w.state["demo"] == "dual_crosstalk"
    assert w.board["blocked"] is False
    assert Path(w.state["after"]).resolve() == (DUAL_CROSSTALK / "after").resolve()
    assert len(w.state["stamps"]) == 2
    watched = {Path(p).resolve() for p in w.watcher.files()}
    assert (DUAL_CROSSTALK / "after/dual-shunt-crosstalk.eprj3").resolve() in watched
    assert w.results["solve"]["status"] == "stable"
    assert w.results["solve"]["order"] == ["CH_A", "CH_B"]
    mat_before = w.results["solve"]["levels"][-1]["matrix"]
    assert mat_before[0][1] > 0.05 and mat_before[1][0] > 0.05
    assert w.matrix.rowCount() == 2 and w.matrix.columnCount() == 3

    # 点击非对角串扰项 (CH_B -> CH_A) 核对矩阵与画布高亮联动
    w.matrix_pick(0, 2)
    assert w.canvas.mode == 3
    assert w.canvas.ch == 0 and w.canvas.excite == 1
    assert {"INA", "INB", "PGND_RET"} <= w.canvas.nets

    w.calculate("optimize")
    done(w)
    assert_grid_display(w)
    assert w.ranks.rowCount() > 0 and w.canvas.mode == 8
    w.candidate(0)

    w.calculate("compare")
    done(w)
    assert w.canvas.diff and w.compare_table.rowCount() == 7
    assert len(w.results["compare"]["rows"]) == 14
    assert w.results["compare"]["stable"] is True
    assert w.results["compare"]["unrelated"] == []
    by_key = {(r["case"], r["channel"]): r for r in w.results["compare"]["rows"]}
    zero_a = by_key[(3, "CH_A")]
    zero_b = by_key[(2, "CH_B")]
    for zrow in (zero_a, zero_b):
        assert zrow["actual_gain_pct"] is None
        assert zrow["E0_ma"] >= 150.0 and zrow["Er_ma"] < 0.05
    for ch in ("CH_A", "CH_B"):
        full = by_key[(6, ch)]
        assert full["E0_ma"] > 1000.0 and full["Er_ma"] < 10.0 and full["actual_gain_pct"] > 99.0
    w.channel.setCurrentIndex(1)
    assert w.compare_table.rowCount() == 7

    archive = tmp_path / "dual-crosstalk.kscope"
    w.start("save", target=archive)
    done(w)
    w.show_home()
    w.open_path(archive)
    done(w)
    assert len(w.results) == 3 and w.canvas.diff
    assert Path(w.state["after"]).resolve() == (DUAL_CROSSTALK / "after").resolve()
    assert {(r["case"], r["channel"]): r for r in w.results["compare"]["rows"]}[
        (3, "CH_A")
    ] == zero_a


def test_showcase_b41_ina219_demo_with_pour_proof(window, tmp_path):
    w = window
    ticks = 0
    heartbeat = QTimer(w)
    heartbeat.setInterval(20)

    def on_tick():
        nonlocal ticks
        if w.process is not None:
            ticks += 1

    heartbeat.timeout.connect(on_tick)
    heartbeat.start()
    try:
        w.demo_buttons["b41_ina219"].click()
        wait_for(lambda: "solve" in w.results and w.process is None, timeout=120)
    finally:
        heartbeat.stop()

    assert not w.last_error, w.log.toPlainText()[-1800:]
    assert ticks >= 10, f"后台求解期间主线程事件循环响应不足: ticks={ticks}"
    wait_for(lambda: not w.canvas.loading and w.canvas.image is not None)

    assert w.state["demo"] == "b41_ina219"
    assert w.readiness["status"] == "可继续计算"
    assert "同版覆铜已复验" in w.preparation.item(0, 2).text()
    assert Path(w.state["proof"]).resolve() == (B41 / "pour-proof.json").resolve()
    assert w.board["blocked"] is False
    assert any(d.get("code") == "VERIFIED_POURS" for d in w.board["diagnostics"])
    assert len(w.canvas.layers) == 4
    assert w.results["solve"]["status"] == "stable"
    assert w.results["solve"]["order"] == ["INA219_R10"]
    watched = {Path(p).resolve() for p in w.watcher.files()}
    assert (B41 / "pour-proof.json").resolve() in watched

    w.calculate("optimize")
    done(w)
    assert "optimize" in w.results
    assert_grid_display(w)
    assert w.results["optimize"]["status"] == "evaluated"
    assert w.results["optimize"]["order"] == ["INA219_R10"]
    assert w.results["optimize"]["channels"][0]["channel"] == "INA219_R10"

    archive = tmp_path / "b41-ina219.kscope"
    w.start("save", target=archive)
    done(w)
    w.show_home()
    w.open_path(archive)
    done(w)
    assert Path(w.state["proof"]).resolve() == (B41 / "pour-proof.json").resolve()
    assert w.board["blocked"] is False
    assert any(d.get("code") == "VERIFIED_POURS" for d in w.board["diagnostics"])
    assert {"solve", "optimize"} <= set(w.results)


def test_app_icon_and_windows_app_id(window):
    from kelvinscope.gui.style import app_icon, set_windows_app_id

    set_windows_app_id()
    ic = app_icon()
    assert not ic.isNull()
    sizes = {(s.width(), s.height()) for s in ic.availableSizes()}
    assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= sizes
    assert not window.windowIcon().isNull()
