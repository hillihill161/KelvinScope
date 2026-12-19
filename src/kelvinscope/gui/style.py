"""Qt Fusion 配色与内置线性图标。"""

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

APP_USER_MODEL_ID = "KelvinScope.Desktop"

SYMBOLS = {
    "logo": "M4 4v16M20 4l-8 8 8 8M4 12h8M9 4v4M9 16v4",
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


def icon(name, color="#9fb9cd", size=22):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{SYMBOLS[name]}" stroke="{color}" fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"/></svg>'
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def app_icon():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect x="2" y="2" width="60" height="60" rx="14" fill="#0f1d2c" stroke="#2c5c6e" stroke-width="2.5"/>'
        f'<g transform="translate(12 12) scale(1.6667)"><path d="{SYMBOLS["logo"]}" '
        'stroke="#54e7db" fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="2.1"/></g>'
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


def theme(app):
    app.setStyle("Fusion")
    pal = QPalette()
    for role, c in {
        "Window": "#17212c",
        "WindowText": "#d8e5f2",
        "Text": "#d8e5f2",
        "ButtonText": "#d8e5f2",
        "Base": "#111b26",
        "AlternateBase": "#172331",
        "Highlight": "#23506a",
        "HighlightedText": "#f1ffff",
        "Button": "#263849",
        "ToolTipBase": "#213948",
        "ToolTipText": "white",
        "PlaceholderText": "#8ba0b4",
    }.items():
        pal.setColor(getattr(QPalette, role), QColor(c))
    app.setPalette(pal)
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setWindowIcon(app_icon())
    app.setStyleSheet("""
    QWidget{outline:none} QMainWindow, QSplitter{background:#0b121b}
    QSplitter::handle{background:#2b3947} QSplitter::handle:hover{background:#4cd9e1}
    QMenuBar,QMenu,QToolBar{background:#182330;border:0} QMenuBar::item{padding:4px 10px}
    QMenuBar::item:selected,QMenu::item:selected{background:#29506b}
    QMenu::item{padding:6px 25px} QMenu::item:disabled{color:#73889d;background:transparent}
    QMenu::item:disabled:selected{background:transparent}
    QMenu::separator{height:1px;background:#2c4051;margin:4px 10px}
    #menu_section{color:#5cded6;font-weight:600;padding:6px 14px 4px 14px;background:transparent}
    #menu_section_muted{color:#92acbf;font-weight:600;padding:6px 14px 4px 14px;background:transparent}
    QToolBar{border-top:1px solid #304151;padding:4px;spacing:4px;border-bottom:1px solid #304151}
    QPushButton,QToolButton{border:1px solid #394958;background:#223141;border-radius:4px;padding:5px 9px}
    QToolButton{border-color:transparent;background:transparent;padding:5px 7px}
    QToolButton:checked,QPushButton:checked{background:#17485c;border-color:#327383}
    QToolButton:hover,QPushButton:hover{background:#2b485d;border-color:#51879b}
    QToolButton:disabled,QPushButton:disabled{color:#73889d}
    #primary{background:#13787f;border:1px solid #269ca5;color:#fff;font-weight:600}
    #primary:hover{background:#18959d}
    QLineEdit,QComboBox{background:#101a26;border:1px solid #35465a;min-height:22px;padding:2px 6px;border-radius:3px}
    QLineEdit:focus,QComboBox:focus{border-color:#52caca}
    QTableWidget,QTreeWidget,QListWidget,QPlainTextEdit,QTextBrowser{border:none;gridline-color:#283849;selection-background-color:#22516b}
    QTreeView::item,QListWidget::item{height:26px}
    QTreeView::item:hover,QListWidget::item:hover{background:#234158}
    QHeaderView::section,QTableCornerButton::section{background:#202f3f;color:#9fb5ca;border:0;border-right:1px solid #33465b;padding:5px}
    QTabWidget::pane{border:0;background:#14202e}
    QTabBar::tab{padding:7px 10px;background:#172332;color:#9cb0c3;border-bottom:2px solid transparent}
    QTabBar::tab:selected{background:#1b2d3e;color:#66e2e0;border-color:#45cacc}
    QTabBar::tab:hover{color:#fff}
    QStatusBar{background:#152a38;padding:1px;color:#b0c5d9} QStatusBar::item{border:0}
    QToolTip{color:white;background:#243d53;border:1px solid #40728c;padding:4px}
    QScrollBar{background:#13202c} QScrollBar::handle{background:#42566a;border-radius:3px;min-height:22px;min-width:22px}
    QScrollBar:vertical{width:11px} QScrollBar:horizontal{height:11px}
    QScrollBar::add-line,QScrollBar::sub-line{border:none;height:0;width:0}
    #welcome_scroll{background:#101a25;border:0} #welcome{background:#101a25}
    #demo{padding:10px 13px;text-align:left;border:0;border-bottom:1px solid #2c4051;background:#182736;font-size:13px}
    #demo:hover{background:#234155}
    #demo_featured{padding:11px 13px;text-align:left;border:0;border-left:3px solid #38bdb5;border-bottom:1px solid #2c4051;background:#1a2d3f;font-size:13px;font-weight:600}
    #demo_featured:hover{background:#24455b}
    #title{font-size:32px;font-weight:600;color:#edf8ff}
    #muted{color:#92acbf} #accent{font-weight:600;color:#5cded6} #section_muted{font-weight:600;color:#9cb4c7}
    #strip{background:#172331} #strip QPushButton{padding:4px 6px}
    QProgressBar{border:0;background:#172637} QProgressBar::chunk{background:#34c4bf}
    """)
