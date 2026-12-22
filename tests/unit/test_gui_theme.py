"""双主题启动、菜单热切换与 Qt 实际排版。仅使用临时偏好文件。"""

import ctypes
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QPointF, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication, QTextBrowser

from kelvinscope.gui import canvas, style
from kelvinscope.gui.results import _reading_values, fill
from kelvinscope.gui.style import THEMES, current_theme, theme, theme_tokens
from kelvinscope.gui.window import DEMOS, Window


@pytest.fixture
def window(tmp_path, monkeypatch, request):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat)
    if hasattr(request, "param"):
        settings.setValue("ui/theme", request.param)
    win = Window(settings)
    win.show()
    app.processEvents()
    yield win
    win.allow_close = True
    win.close()
    win.deleteLater()
    app.processEvents()
    theme(app)


def test_theme_tokens():
    required = {
        "accent",
        "accent_hover",
        "accent_border",
        "accent_text",
        "window_bg",
        "panel_bg",
        "panel_alt",
        "surface_bg",
        "surface_alt",
        "border",
        "border_strong",
        "button_top",
        "button_bot",
        "button_hover",
        "text",
        "text_muted",
        "text_disabled",
        "icon",
        "icon_accent",
        "selection_bg",
        "selection_text",
        "readout_bg",
        "readout_border",
        "readout_label",
        "readout_value",
        "status_ok",
        "status_warn",
        "status_err",
        "warn_bg",
        "err_bg",
        "accent_ink",
        "ok_text",
        "warn_text",
        "err_text",
    }
    shared = {
        "canvas_bg": "#14161A",
        "canvas_grid": "#22262E",
        "canvas_outline_fill": "#1D2027",
        "canvas_outline_stroke": "#7A808E",
        "canvas_card_bg": "#E817191E",
        "canvas_card_border": "#4D515C",
        "canvas_text": "#D8DCE4",
    }
    assert THEMES["dark"].keys() == THEMES["light"].keys()
    for name in ("dark", "light"):
        tokens = THEMES[name]
        assert required <= tokens.keys()
        assert shared.items() <= tokens.items()
        assert all(QColor(color).isValid() for color in tokens.values())


def test_window_keeps_four_wire_icon_across_themes(window):
    assert window.testAttribute(Qt.WA_SetWindowIcon)
    image = window.windowIcon().pixmap(QSize(64, 64), 1.0).toImage()
    dark = THEMES["dark"]
    assert image.pixelColor(32, 2) == QColor(dark["border_strong"])
    assert image.pixelColor(32, 12) == QColor(dark["window_bg"])
    # 上下两条短取样线和中间横线。
    for x, y in ((27, 22), (27, 42), (32, 32)):
        assert image.pixelColor(x, y) == QColor(dark["accent"])
    window.theme_actions["light"].trigger()
    assert window.windowIcon().pixmap(QSize(64, 64), 1.0).toImage() == image


def test_default_and_reopen_from_view_menu(window):
    w = window
    path = w.settings.fileName()
    assert not w.settings.contains("ui/theme")
    assert current_theme() == "dark" and w.theme_actions["dark"].isChecked()
    view = next(a.menu() for a in w.menuBar().actions() if a.text() == "视图")
    assert all(a in view.actions() and a.isEnabled() for a in w.theme_actions.values())
    w.theme_actions["light"].trigger()
    assert current_theme() == "light"
    assert w.close()
    # 清除应用的当前配色，确保新窗口确实从独立的偏好文件恢复。
    theme(QApplication.instance())
    assert current_theme() == "dark"
    settings = QSettings(path, QSettings.IniFormat)
    assert settings.value("ui/theme") == "light"
    reopened = Window(settings)
    try:
        assert current_theme() == "light"
        assert reopened.theme_group.checkedAction() == reopened.theme_actions["light"]
        assert QApplication.palette().window().color() == QColor(
            THEMES["light"]["window_bg"]
        )
    finally:
        reopened.close()
        reopened.deleteLater()


@pytest.mark.parametrize("window", ["dark", "light"], indirect=True)
def test_welcome_both_themes(window):
    w = window
    start = w.settings.value("ui/theme")
    assert current_theme() == start
    assert w.theme_actions[start].isChecked()
    assert w.status_dot.size() == QSize(10, 10)
    assert theme_tokens()["status_ok"] in w.status_dot.styleSheet()
    for name in (start, "light" if start == "dark" else "dark", start):
        if name != current_theme():
            old_tool = w.grid_action.icon().pixmap(22).toImage()
            old_mark = w.welcome_mark.pixmap().toImage()
            w.theme_actions[name].trigger()
            assert old_tool != w.grid_action.icon().pixmap(22).toImage()
            assert old_mark != w.welcome_mark.pixmap().toImage()
        assert current_theme() == name
        assert [k for k, a in w.theme_actions.items() if a.isChecked()] == [name]
        assert (
            QSettings(w.settings.fileName(), QSettings.IniFormat).value("ui/theme")
            == name
        )
        assert QApplication.palette().window().color() == QColor(
            THEMES[name]["window_bg"]
        )
        for size in (QSize(1366, 768), QSize(1920, 1080)):
            w.resize(size)
            QApplication.processEvents()
            assert w.size() == size and w.welcome_scroll.isVisible()
            scroll = w.welcome_scroll
            assert scroll.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
            assert scroll.horizontalScrollBarPolicy() == Qt.ScrollBarAsNeeded
            assert scroll.verticalScrollBar().maximum() == 0
            assert scroll.horizontalScrollBar().maximum() == 0
            assert not scroll.verticalScrollBar().isVisible()
            assert not scroll.horizontalScrollBar().isVisible()
            assert {k: b.objectName() for k, b in w.demo_buttons.items()} == {
                spec["key"]: "demo_featured" if spec["group"] == "showcase" else "demo"
                for spec in DEMOS
            }
            assert all(
                b.isVisible() and b.size().expandedTo(b.sizeHint()) == b.size()
                for b in w.demo_buttons.values()
            )


@pytest.mark.parametrize("window", ["LIGHT", ["light"]], indirect=True)
def test_invalid_preference_and_legacy_theme(window):
    assert current_theme() == "dark"
    window.theme_actions["light"].trigger()
    assert current_theme() == "light"
    theme(QApplication.instance())
    assert current_theme() == "dark"


def test_readout_and_reliability_refresh(window):
    w = window
    w.board = {"name": "PCB", "shunts": []}
    w.catalog = {"boards": [w.board]}
    w.readiness = {"items": []}
    w.state = {"config": {"current_a": 1}, "diagnostics": []}
    w.show_values()
    result = w.properties[2]
    assert all(isinstance(widget, QTextBrowser) for widget in w.properties)
    assert "未计算" in result.toPlainText()
    assert "铜路电阻" not in result.toPlainText()
    level = {
        "step_mm": 0.1,
        "nodes": 4,
        "cells": 2,
        "max_kcl_per_a": 0,
        "power_relative_error": 0,
        "r_ohm": 0.0005,
        "drop_v": 0.0005,
        "relative_error": 0.01,
    }
    w.results = {"solve": {"status": "verified", "levels": [level]}}
    w.show_values()
    w.report("属性", [("网络", "A&B <1>")], page=0)
    w.report("推荐", [("候选", "待复核")], page=3)
    w.update_tree()
    group = w.tree.topLevelItem(0)
    group.setExpanded(False)
    w.note("待复核", "warn")
    w.results["optimize"] = {
        "channels": [
            {
                "reason": "测试",
                "top": [
                    {
                        "reliability_status": "review",
                        "reliable": value,
                        "reliability_label": "复核",
                    }
                    for value in (False, True)
                ],
            }
        ]
    }
    fill(w.ranks, ["排名", "可靠性"], [[1, "复核"], [2, "复核"]])
    text = [widget.toPlainText() for widget in w.properties]
    assert "铜路电阻" in text[2] and "0.5 mΩ" in text[2]
    assert "A&B <1>" in text[0]
    result.setTextCursor(result.document().find("0.5 mΩ"))
    for name in ("light", "dark"):
        before = group.icon(0).pixmap(16).toImage()
        w.theme_actions[name].trigger()
        QApplication.processEvents()
        t = THEMES[name]
        assert not group.isExpanded() and group.icon(0).pixmap(16).toImage() != before
        assert t["status_warn"] in w.status_dot.styleSheet()
        assert [widget.toPlainText() for widget in w.properties] == text
        assert result.textCursor().selectedText() == "0.5 mΩ"
        number = result.document().find("0.5 mΩ")
        cell = number.currentTable().cellAt(0, 0)
        assert cell.format().background().color() == QColor(t["readout_bg"])
        assert number.charFormat().foreground().color() == QColor(t["readout_value"])
        for i, severity in enumerate(("err", "warn")):
            item = w.ranks.item(i, 1)
            assert item.background().color() == QColor(t[severity + "_bg"])
            assert item.foreground().color() == QColor(t[severity + "_text"])
    w.fail("阻断")
    assert theme_tokens()["status_err"] in w.status_dot.styleSheet()


@pytest.mark.parametrize("window", ["dark", "light"], indirect=True)
def test_dc_result_panel(window):
    w = window
    w.state = {"config": {"channels": [{"name": "A"}, {"name": "B"}]}}
    w.stack.setCurrentIndex(1)
    w.right.setCurrentIndex(2)
    result = w.properties[2]
    assert result.isVisible() and w.right.tabText(2) == "结果"
    level = {
        "step_mm": 0.1,
        "nodes": 4,
        "cells": 2,
        "max_kcl_per_a": 0,
        "power_relative_error": 1e-10,
        "relative_change": 0.001,
        "matrix": [[1.0025, -0.002], [0, 1]],
    }
    w.results = {"solve": {"status": "stable", "order": ["A", "B"], "levels": [level]}}
    for actual, title, number, expected in (
        (2, "相对误差", "+0.25%", ["2", "10", "10.025", "2.005", "5", "5", "0.25"]),
        (0, "零流绝对误差", "-2 mA", ["0", "0", "-0.01", "-0.002", "-2", "2", "—"]),
    ):
        reading = {
            "actual_a": actual,
            "ideal_raw_v": 0.01 if actual else 0,
            "measured_v": 0.010025 if actual else -0.00001,
            "indicated_a": 2.005 if actual else -0.002,
            "error_ma": 5 if actual else -2,
            "relative_error_pct": 0.25 if actual else None,
            "dominant": "铜面",
        }
        level["cases"] = [{"readings": [reading], "checks": {"copper_power_w": 0.012}}]
        w.show_values()
        text = result.toPlainText()
        assert "{" not in text and "}" not in text
        lines = [line for line in text.splitlines() if line]
        assert lines[:3] == ["A · 直流结果", title, number]
        assert lines[-2:] == ["有条件通过 · 网格稳定", "主接触 · 仅限离散模型"]
        assert lines[3:-2:2] == [
            "实际输入 A",
            "理想电压 mV",
            "取样电压 mV",
            "等效读数 A",
            "有符号误差 mA",
            "绝对误差 mA",
            "相对误差 %",
            "增益偏差 %",
            "主要附加项",
            "铜损 mW",
            "B → A mA/A",
            "节点 KCL A/A",
            "功率相对差",
            "网格变化 %",
        ]
        assert lines[4:-2:2] == expected + [
            "0.25",
            "铜面",
            "12",
            "-2",
            "0",
            "1e-10",
            "0.1",
        ]
        value = result.document().find(number)
        cell = value.currentTable().cellAt(0, 0)
        assert cell.format().background().color() == QColor(
            theme_tokens()["readout_bg"]
        )
        assert value.charFormat().foreground().color() == QColor(
            theme_tokens()["readout_value"]
        )

    w.results.clear()
    w.show_values()
    assert result.toPlainText().splitlines() == [
        "未计算",
        "在工况页确认分流端、取样端及材料后，点击分析。",
    ]


def test_sampling_readout_units_and_missing_values():
    assert _reading_values({"relative_error_pct": 0}, 1)[2] == ("相对误差", "+0%")
    assert _reading_values({"relative_error": 0.00345186}, 1)[2] == (
        "相对误差",
        "+0.345186%",
    )
    assert _reading_values({"error_a": -0.002}, 0)[2] == ("零流绝对误差", "-2 mA")
    assert _reading_values({"error_ma": 0}, 0)[2] == ("零流绝对误差", "+0 mA")
    assert _reading_values({"error_ma": 1}, 2)[2] is None
    assert _reading_values({"relative_error_pct": ""}, 2)[2] is None
    assert _reading_values({}, 0)[2] is None


def test_workspace_canvas_and_controls(window):
    w = window
    w.resize(1366, 768)
    w.stack.setCurrentIndex(1)
    w.tools.show()
    w.grid_action.setEnabled(True)
    w.reset_layout()
    QApplication.processEvents()
    cv = w.canvas
    cv.board = {"vias": []}
    cv.first_draw_logged = True
    cv.mode = 1
    cv.auto = False
    cv.view = (1, 0, 0)
    cv.outline.addRect(150, -140, 100, 100)
    strip = w.mode.parentWidget()
    assert strip.objectName() == "strip"
    grid_button = w.tools.widgetForAction(w.grid_action)
    assert grid_button.isChecked()

    def color_at(image, x, y):
        dpr = image.devicePixelRatio()
        return image.pixelColor(round(x * dpr), round(y * dpr))

    for name in ("dark", "light", "dark"):
        w.theme_actions[name].trigger()
        QApplication.processEvents()
        tokens = THEMES[name]
        assert cv.width() > 600 and cv.height() > 250
        assert cv.view == (1, 0, 0)
        assert color_at(strip.grab().toImage(), 2, 2) == QColor(tokens["panel_bg"])
        assert color_at(grid_button.grab().toImage(), 5, 5) == QColor(tokens["accent"])
        image = cv.grab().toImage()
        assert color_at(image, 10, 10) == QColor(tokens["canvas_bg"])
        assert color_at(image, 100, 10) == QColor(tokens["canvas_grid"])
        assert color_at(image, 180, 60) == QColor(tokens["canvas_outline_fill"])
        assert color_at(image, 40, cv.height() - 18) == QColor(tokens["canvas_text"])
        cv.start, cv.end = QPointF(20, 20), QPointF(80, 80)
        cv.dragbox = True
        fill_color = color_at(cv.grab().toImage(), 40, 40)
        assert fill_color.red() > fill_color.green() > fill_color.blue()
        assert fill_color != QColor(tokens["accent"])
        cv.start = None


def test_field_cards_avoid_edges_and_each_other(window, monkeypatch):
    cv = window.canvas
    cv.resize(640, 320)
    cv.mode = 6
    cv.limits = (-1.234e-8, 1.234e-8)
    image = QImage(cv.size(), QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    cv.image = [(1, image)]
    target = QImage(cv.size(), QImage.Format_ARGB32)
    cards = []
    draw = canvas._card

    def record(p, rect, *args):
        cards.append(rect)
        draw(p, rect, *args)

    monkeypatch.setattr(canvas, "_card", record)

    class FieldPainter(QPainter):
        def drawLine(self, start, end):
            leaders.moveTo(start)
            leaders.lineTo(end)
            super().drawLine(start, end)

    scale = QRectF(16, 278, 100, 32)
    for x, y in ((0, 0), (636, 1), (615, 22), (0, 315), (636, 315), (320, 160)):
        cards.clear()
        leaders = QPainterPath()
        points = np.array([[x, -y], [x + 2, -y - 2]])
        triangles = points[:, None, :] + np.array([[-1, -1], [1, -1], [0, 2]])
        cv.parts = [(1, triangles, np.array(cv.limits), None)]
        with FieldPainter(target) as painter:
            cv.heat(painter, cv.transform(), scale)
        assert len(cards) == 3
        assert not leaders.isEmpty()
        for i, rect in enumerate(cards):
            assert QRectF(cv.rect()).contains(rect)
            assert not leaders.intersects(rect.adjusted(1, 1, -1, -1))
            assert not any(rect.intersects(other) for other in [scale, *cards[:i]])
            assert not any(rect.contains(QPointF(px, -py)) for px, py in points)


def test_titlebar_compatibility(monkeypatch):
    calls = []

    def setter(handle, attribute, value, size):
        assert handle.value == 123 and size == ctypes.sizeof(ctypes.c_int)
        dark = ctypes.cast(value, ctypes.POINTER(ctypes.c_int)).contents.value
        calls.append((attribute, dark))
        if attribute == 19:
            raise OSError("DWM unavailable")
        return 1 if dark else 0

    window = SimpleNamespace(winId=lambda: 123)
    api = SimpleNamespace(DwmSetWindowAttribute=setter)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(dwmapi=api), raising=False)
    monkeypatch.setattr(
        style, "QApplication", SimpleNamespace(platformName=lambda: "windows")
    )
    monkeypatch.setattr(style, "sys", SimpleNamespace(platform="win32"))
    style.apply_window_titlebar_theme(window, True)
    style.apply_window_titlebar_theme(window, False)
    assert calls == [(20, 1), (19, 1), (20, 0)]
    style.sys.platform = "linux"
    style.apply_window_titlebar_theme(window, True)
    assert len(calls) == 3
