"""Qt Fusion 配色与内置线性图标。"""

import sys
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

APP_USER_MODEL_ID = "KelvinScope.Desktop"

_CANVAS = {
    "canvas_bg": "#14161A",
    "canvas_grid": "#22262E",
    "canvas_outline_fill": "#1D2027",
    "canvas_outline_stroke": "#7A808E",
    "canvas_card_bg": "#E817191E",
    "canvas_card_border": "#4D515C",
    "canvas_text": "#D8DCE4",
}

THEMES = {
    "dark": {
        "accent": "#E06218",
        "accent_hover": "#EE7126",
        "accent_border": "#B84B0E",
        "accent_text": "#FFFFFF",
        "window_bg": "#242426",
        "panel_bg": "#2C2C2F",
        "panel_alt": "#35353A",
        "surface_bg": "#222225",
        "surface_alt": "#28282C",
        "border": "#46464C",
        "border_strong": "#5E5E66",
        "button_top": "#3E3E44",
        "button_bot": "#313136",
        "button_hover": "#4A4A52",
        "text": "#EAEAEF",
        "text_muted": "#A4A6AE",
        "text_disabled": "#6E7078",
        "icon": "#D4D6DE",
        "icon_accent": "#E8722A",
        "selection_bg": "#4C3322",
        "selection_text": "#FFFFFF",
        "readout_bg": "#151517",
        "readout_border": "#585860",
        "readout_label": "#AEAFB8",
        "readout_value": "#FFFFFF",
        "status_ok": "#4CD964",
        "status_warn": "#F5A623",
        "status_err": "#FF5E63",
        "warn_bg": "#4D3D1E",
        "err_bg": "#542824",
        "accent_ink": "#FF944E",
        "ok_text": "#4CD964",
        "warn_text": "#F5A623",
        "err_text": "#FF9194",
        **_CANVAS,
    },
    "light": {
        "accent": "#DE5E14",
        "accent_hover": "#EC6E22",
        "accent_border": "#B54A0C",
        "accent_text": "#FFFFFF",
        "window_bg": "#DFDFDC",
        "panel_bg": "#ECECE9",
        "panel_alt": "#E1E1DC",
        "surface_bg": "#F7F7F5",
        "surface_alt": "#EFEFEC",
        "border": "#B9B9B2",
        "border_strong": "#999991",
        "button_top": "#F5F5F2",
        "button_bot": "#E0E0DB",
        "button_hover": "#EBEBE6",
        "text": "#1E2022",
        "text_muted": "#5B5D63",
        "text_disabled": "#9A9B9F",
        "icon": "#2E3035",
        "icon_accent": "#D95B12",
        "selection_bg": "#F6DEC8",
        "selection_text": "#1E2022",
        "readout_bg": "#261F18",
        "readout_border": "#4B3F33",
        "readout_label": "#D9C6AB",
        "readout_value": "#FFB347",
        "status_ok": "#249E3D",
        "status_warn": "#C77700",
        "status_err": "#CF3034",
        "warn_bg": "#FFF2CC",
        "err_bg": "#FDE2E1",
        "accent_ink": "#A33B06",
        "ok_text": "#176D2D",
        "warn_text": "#854900",
        "err_text": "#AE2429",
        **_CANVAS,
    },
}

SYMBOLS = {
    "logo": "M4 4v16M20 4l-8 8 8 8M4 12h8M9 4v4M9 16v4",
    "board": "M3 3h18v18H3zM7 3v5h4l3 3h7M3 15h6l4-4M15 21v-5h2M17 6h.5M7 18h.5",
    "shunt": "M2 12h4m12 0h4M6 9h12v6H6zM6 9V5h3m9 10v4h-3",
    "wave": "M2 12h4l3-9 5 18 3-9h5",
    "cases": "M9 5H4v16h16V5h-5M9 3h6v4H9zM8 12h1m3 0h4m-8 5h1m3 0h4",
    "results": "M3 3v18h18M8 17v-5m5 5V6m5 11V9",
    "dot": "M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    "open": "M2 19V5h7l3 3h9v3M2 19l4-8h16l-4 8z",
    "save": "M4 3h13l4 4v14H3V3zM7 3v6h10V3M7 21v-8h10v8",
    "solve": "M6 3v18l15-9z",
    "opt": "M2 12h5m10 0h5M12 2v5m0 10v5M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M13 12a1 1 0 1 0-2 0 1 1 0 1 0 2 0",
    "compare": "M3 4h7v16H3zM14 4h7v16h-7zM5 12h3m8 0h3m-1.5-1.5v3",
    "export": "M4 15v5h16v-5M12 16V3m-6 6 6-6 6 6",
    "config": "M3 6h6m4 0h8M3 12h12m4 0h2M3 18h2m4 0h12M9 4h4v4H9zM15 10h4v4h-4zM5 16h4v4H5z",
    "fit": "M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6M8 8h8v8H8z",
    "grid": "M3 3h18v18H3zM9 3v18m6-18v18M3 9h18M3 15h18",
    "search": "M16 10a6 6 0 1 1-12 0 6 6 0 1 1 12 0m-1 5 6 6",
    "stop": "M5 5h14v14H5z",
    "left": "M3 4h18v16H3zM9 4v16",
    "right": "M3 4h18v16H3zM15 4v16",
    "bottom": "M3 4h18v16H3zM3 14h18",
    "stack": "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    "chart": "M3 3v18h18M7 16l4-7 4 4 6-9",
    "chip": "M5 5h14v14H5zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3M9 9h6v6H9z",
}


def current_theme():
    app = QApplication.instance()
    return (app and app.property("kelvinscopeTheme")) or "dark"


def theme_tokens(name=None):
    if name is None:
        name = current_theme()
    return THEMES[name] if name in ("dark", "light") else THEMES["dark"]


def _symbol_pixmap(name, color, size):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{SYMBOLS[name]}" stroke="{color}" fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"/></svg>'
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


def icon(name, color=None, size=22, *, checkable=False):
    t = theme_tokens()
    result = QIcon(_symbol_pixmap(name, color or t["icon"], size))
    if checkable:
        result.addPixmap(
            _symbol_pixmap(name, t["accent_text"], size), QIcon.Normal, QIcon.On
        )
    return result


def app_icon():
    t = THEMES["dark"]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        f'<rect x="2" y="2" width="60" height="60" rx="13" fill="{t["window_bg"]}" '
        f'stroke="{t["border_strong"]}" stroke-width="2"/>'
        f'<g transform="translate(12 12) scale(1.6667)"><path d="{SYMBOLS["logo"]}" '
        f'stroke="{t["accent"]}" fill="none" stroke-linecap="round" '
        'stroke-linejoin="round" stroke-width="2.2"/></g>'
        "</svg>"
    ).encode()
    renderer = QSvgRenderer(svg)
    result = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter)
        painter.end()
        result.addPixmap(pix)
    return result


def set_windows_app_id(app_id=APP_USER_MODEL_ID):
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except (AttributeError, OSError):
        pass


def apply_window_titlebar_theme(window, dark: bool):
    """保留原生窗口边框。老版 Windows 10 使用属性 19。"""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    import ctypes

    try:
        hwnd = ctypes.c_void_p(int(window.winId()))
        value = ctypes.c_int(dark)
        setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
        for attribute in (20, 19):
            if setter(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError, ctypes.ArgumentError):
        pass


def apply_theme(app, name="dark"):
    if name not in ("dark", "light"):
        name = "dark"
    if app.property("kelvinscopeTheme") == name:
        return
    if app.property("kelvinscopeTheme") is None:
        app.setStyle("Fusion")
        app.setFont(QFont("Microsoft YaHei UI", 9))
        app.setWindowIcon(app_icon())
    app.setProperty("kelvinscopeTheme", name)
    t = theme_tokens(name)
    pal = QPalette()
    for role, key in {
        "Window": "window_bg",
        "WindowText": "text",
        "Text": "text",
        "ButtonText": "text",
        "Base": "surface_bg",
        "AlternateBase": "surface_alt",
        "Highlight": "selection_bg",
        "HighlightedText": "selection_text",
        "Button": "panel_alt",
        "ToolTipBase": "panel_alt",
        "ToolTipText": "text",
        "PlaceholderText": "text_muted",
        "Accent": "accent",
        "Link": "accent_ink",
        "Mid": "border",
        "Dark": "border_strong",
        "Light": "button_top",
    }.items():
        pal.setColor(getattr(QPalette, role), QColor(t[key]))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        pal.setColor(QPalette.Disabled, role, QColor(t["text_disabled"]))
    app.setPalette(pal)
    app.setStyleSheet(_QSS.substitute(t))


def theme(app):
    apply_theme(app)


_QSS = Template("""
QWidget { outline:none }
QMainWindow, QSplitter, QDialog { background:$window_bg }
QSplitter::handle { background:$border_strong }
QSplitter::handle:hover { background:$accent }
QMenuBar, QMenu, QToolBar { background:$panel_bg; border:0 }
QMenuBar::item { padding:4px 10px }
QMenu { padding:3px; border:1px solid $border_strong }
QMenu::item { padding:6px 25px }
QMenuBar::item:selected, QMenu::item:selected { background:$selection_bg; color:$selection_text }
QMenu::item:disabled, QMenu::item:disabled:selected { color:$text_disabled; background:transparent }
QMenu::separator { height:1px; background:$border; margin:4px 10px }
#menu_section, #menu_section_muted { font-weight:600; padding:6px 14px 4px; background:transparent }
#menu_section { color:$accent_ink }
#menu_section_muted { color:$text_muted }
QToolBar { border-top:1px solid $border; padding:4px; spacing:4px; border-bottom:1px solid $border }
QToolBar::separator { width:1px; background:$border_strong; margin:4px 3px }

QPushButton, QToolButton, QComboBox, QTabBar::tab {
    border:1px solid $border_strong; border-radius:3px; padding:5px 9px;
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 $button_top,stop:1 $button_bot);
    color:$text;
}
QToolButton { padding:5px 7px }
QTabWidget::pane { border:1px solid $border; background:$panel_bg }
QTabBar::tab { padding:6px 10px; margin-right:1px; border-bottom-left-radius:0; border-bottom-right-radius:0 }
QLineEdit, QComboBox { min-height:22px; padding:2px 6px }
QLineEdit { background:$surface_bg; border:1px solid $border_strong; border-radius:3px }
QComboBox QAbstractItemView { border:1px solid $border_strong; background:$surface_bg }
QToolButton:hover, QPushButton:hover, QTabBar::tab:hover, QComboBox:hover {
    background:$button_hover; border-color:$icon;
}
QLineEdit:focus, QComboBox:focus { border-color:$accent }
QPushButton:pressed, QToolButton:pressed { background:$selection_bg; border-color:$accent }
QToolButton:checked, QPushButton:checked, QTabBar::tab:selected, #primary {
    background:$accent; border:1px solid $accent_border; color:$accent_text; font-weight:600;
}
QToolButton:checked:hover, QPushButton:checked:hover, #primary:hover { background:$accent_hover }
QToolButton:disabled, QPushButton:disabled, QComboBox:disabled, QTabBar::tab:disabled {
    background:$panel_bg; border-color:$border; color:$text_disabled;
}

QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit, QTextBrowser {
    background:$surface_bg; alternate-background-color:$surface_alt;
    border:1px solid $border; gridline-color:$border;
    selection-background-color:$selection_bg; selection-color:$selection_text;
}
QTreeView::item, QListWidget::item { height:26px }
QTreeView::item:hover:!selected, QListWidget::item:hover:!selected { background:$panel_alt }
QHeaderView::section, QTableCornerButton::section {
    background:$panel_alt; color:$text; border:0;
    border-right:1px solid $border; border-bottom:1px solid $border; padding:5px;
}
QStatusBar { background:$panel_bg; padding:1px; border-top:1px solid $border }
QStatusBar::item { border:0 }
QStatusBar QLabel { padding:1px 4px }
QStatusBar #session, QStatusBar #scale { border-left:1px solid $border_strong; padding-left:10px }
QToolTip { color:$text; background:$panel_alt; border:1px solid $border_strong; padding:4px }
QScrollBar { background:$panel_bg; border:0; margin:0 }
QScrollBar::handle { background:$border_strong; border-radius:4px; min-height:22px; min-width:22px }
QScrollBar::handle:hover { background:$text_muted }
QScrollBar:vertical { width:11px }
QScrollBar:horizontal { height:11px }
QScrollBar::add-line, QScrollBar::sub-line { border:none; height:0; width:0 }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent }
QProgressBar { border:0; background:$surface_bg }
QProgressBar::chunk { background:$accent }

#welcome_scroll, #welcome { background:$window_bg; border:0 }
#demo, #demo_featured {
    padding:9px 13px; text-align:left; border:1px solid $border;
    background:$panel_bg; font-size:13px;
}
#demo_featured { padding:10px 13px; border-left:3px solid $accent; font-weight:600 }
#demo:hover, #demo_featured:hover { background:$selection_bg; border-color:$accent }
#title { font-size:32px; font-weight:600; color:$text }
#muted { color:$text_muted }
#accent { font-weight:600; color:$accent_ink }
#section_muted { font-weight:600; color:$text_muted }
#editor_warning { color:$warn_text }
#strip { background:$panel_bg }
#strip QPushButton { padding:4px 6px }
""")
