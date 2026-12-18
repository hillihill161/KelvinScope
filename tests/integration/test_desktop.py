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
from PySide6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from kelvinscope.gui import field
from kelvinscope.gui.editor import select_pad
from kelvinscope.gui.service import destination, read, sha
from kelvinscope.gui.style import theme
from kelvinscope.gui.window import Window, examples

ROOT = Path(__file__).resolve().parents[2]
BAR = ROOT / "examples/fem/K01-Bar"
DUAL = ROOT / "examples/fem/KS-Layers"
REV = ROOT / "examples/revision"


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


def run_demo(win, i):
    win.demo(i)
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
    run_demo(w, 2)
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
    run_demo(w, 1)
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
    run_demo(w, 0)
    old = w.results
    w.calculate("solve")
    gen = w.generation
    proc = w.process
    assert proc.waitForStarted(5000)
    w.cancel()
    assert w.process is None and w.results is old
    w.ask_unsaved = lambda operation: "discard"
    w.demo(1)
    w.finish(gen, 0)
    assert w.process is not None
    done(w)
    assert w.results["solve"]["order"] == ["A", "B"]


def test_bad_job_keeps_results(window, tmp_path):
    w = window
    run_demo(w, 0)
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
    w.calculate("solve")
    assert not w.process and "阻断" in w.status.text()
    w.severity.setCurrentIndex(1)
    assert w.filtered and all(d["level"] == "error" for d in w.filtered)
    w.locate_error(0, 0)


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
    w.ask_unsaved = lambda operation: "discard"
    w.open_path(archive)
    done(w)
    assert not w.results and "结果待复核" in w.status.text()
    assert sha(archive) == digest


def test_revision_recommendation_export_and_restore(window, tmp_path):
    w = window
    run_demo(w, 2)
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


@pytest.mark.parametrize("i", [0, 1, 2])
def test_cli_gui_numeric_identity(window, tmp_path, i):
    from kelvinscope.cli import main

    w = window
    run_demo(w, i)
    cfg = ROOT / "examples" / ["dc/bar.json", "dc/dual.json", "revision/config.json"][i]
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


def test_high_dpi_native_window(tmp_path):
    code = """from PySide6.QtWidgets import QApplication
from kelvinscope.gui.window import Window,QSettings
app=QApplication([])
w=Window(QSettings("display.ini",QSettings.IniFormat))
w.resize(1366,768)
w.show()
app.processEvents()
assert w.devicePixelRatio()>=2 and w.grab().width()>=2732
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
    run_demo(window, 0)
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
    run_demo(w, 2)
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


def test_modified_session_is_rejected(window, tmp_path):
    import zipfile

    w = window
    run_demo(w, 0)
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
    run_demo(window, 1)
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
