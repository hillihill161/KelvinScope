"""桌面工作区与隔离任务管理。"""

import shutil
import sys
import tempfile
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QProcess, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .. import __version__
from .canvas import MODES, Canvas
from .editor import Editor, add, bar, button, table, template, validate
from .results import Results, fill, num
from .service import (
    NAMES,
    copy_required,
    port_review,
    read,
    remove_save_temp,
    write,
)
from .style import (
    app_icon,
    apply_theme,
    apply_window_titlebar_theme,
    current_theme,
    icon,
    theme_tokens,
)

TITLE = "KelvinScope   " + __version__
DEMO_GROUPS = (
    ("showcase", "真实 PCB 示范（推荐先试）"),
    ("benchmark", "数值与算法验证基准"),
)
DEMOS = (
    {
        "key": "kelvin_shunt",
        "group": "showcase",
        "title": "开尔文采样示范板   /   错接优化与改板对比",
        "path": "showcase/kelvin-shunt-demo/before",
        "config": "showcase/kelvin-shunt-demo/config.json",
        "after": "showcase/kelvin-shunt-demo/after",
        "source": "原创真实 PCB 示范 · 参考参数（无实板校准）",
        "tip": "原创双层 5 mΩ 2512 + INA240A1D，预绑定改板工程，一键体验 分析 → 优化 → 对比 全流程（数值模型，无实板校准）",
    },
    {
        "key": "dual_crosstalk",
        "group": "showcase",
        "title": "双路共地采样板   /   跨通道串扰与消耦改板",
        "path": "showcase/dual-shunt-crosstalk/before",
        "config": "showcase/dual-shunt-crosstalk/config.json",
        "after": "showcase/dual-shunt-crosstalk/after",
        "source": "原创真实 PCB 示范 · 参考参数（无实板校准）",
        "tip": "原创双层双路 5 mΩ 2512 + 双 INA240A1D 共地回流示范板，预绑定改板工程，一键体验跨通道串扰矩阵、取样优化与消耦改板对比（数值模型，无实板校准）",
    },
    {
        "key": "b41_ina219",
        "group": "showcase",
        "title": "4 层 INA219 功耗板   /   真实多层场图与取样优化",
        "path": "showcase/b41-ina219/project",
        "config": "showcase/b41-ina219/config.json",
        "proof": "showcase/b41-ina219/pour-proof.json",
        "source": "MIT 开源 4 层 PCB 示范 · 同版覆铜凭据与参考参数（无实板校准）",
        "tip": "第三方 MIT 开源 4 层板（dreamnotenough/wish2board），自动载入 4.1.126 Gerber 覆铜凭据，支持多层场图与局部取样优化（数值模型，无实板校准）",
    },
    {
        "key": "bar",
        "group": "benchmark",
        "title": "基准 1：矩形铜条   /   0.5 mΩ 解析解校验",
        "path": "fem/K01-Bar",
        "config": "dc/bar.json",
        "source": "公开合成基准 · 参考参数",
        "tip": "单层 FVM 矩形铜条，校验 0.5 mΩ 解析参考值",
    },
    {
        "key": "dual",
        "group": "benchmark",
        "title": "基准 2：双通道试片   /   共地串扰矩阵校验",
        "path": "fem/KS-Layers",
        "config": "dc/dual.json",
        "source": "公开合成基准 · 参考参数",
        "tip": "双通道共享回流试片，校验共地耦合响应矩阵与零流绝对误差",
    },
    {
        "key": "revision",
        "group": "benchmark",
        "title": "基准 3：极简改线夹具   /   预测与复算闭环",
        "path": "revision/before",
        "config": "revision/config.json",
        "after": "revision/after",
        "refine": 0.08,
        "source": "公开合成基准 · 参考参数",
        "tip": "极简改线夹具，预绑定改板工程与 0.08 mm 追加步长，验证预测与复算闭环",
    },
)
DEMO = [item["title"] for item in DEMOS]
TASK = {
    "open": "解析工程",
    "restore": "恢复项目",
    "save": "保存项目",
    "export": "导出报告",
    **NAMES,
    "probe": "检测本机 EDA",
    "revalidate": "隔离副本重铺复验",
}
HELP = """1　打开 .eprj3 或拖入工程目录，在左侧选择 PCB。整板有阻断时先查看诊断。必要时在工程菜单选择同版覆铜凭据及已导出的双网表。
2　点击配置。选求解模型，核实材料与层距。采样通道页可添加分流候选，端口页选中一行再点选焊盘，正反方向与接触尺寸需人工确认。
3　添加有符号电流工况，按 F5。下方点矩阵、误差贡献可定位，场量用顶部下拉切换。滚轮缩放，拖动平移，Shift 框选，双击全板。
4　差分模型可运行优化。点击候选行查看移动方向，需在工程副本完成布线和 DRC。对比时选择改板及各自凭据，按当前推荐重算。示范 1（开尔文采样示范板）、示范 2（双路共地采样板）与基准 3（极简改线夹具）均已预绑改板工程。
5　Ctrl+S 保存独立 .kscope，Ctrl+E 导出离线报告。原 PCB 仍须保留。设计数据及本地路径可能包含隐私，请勿随意外发。"""


def combo(items, width):
    w = QComboBox()
    w.addItems(items)
    w.setMinimumWidth(width)
    w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    return w


def choices(w, names, i=0):
    w.blockSignals(True)
    w.clear()
    w.addItems(names)
    w.setCurrentIndex(min(max(i, 0), w.count() - 1))
    w.blockSignals(False)


def panel():
    w = QWidget()
    l = QVBoxLayout(w)
    l.setContentsMargins(6, 6, 6, 6)
    l.setSpacing(5)
    return w, l


def label(s, name="muted"):
    w = QLabel(s)
    w.setObjectName(name)
    return w


def examples():
    for root in [*Path(__file__).resolve().parents, Path.cwd()]:
        if (root / "examples/revision/config.json").is_file():
            return root / "examples"
    raise ValueError("未找到 examples，请从完整源码目录或便携包启动")


class Window(QMainWindow, Results):
    def __init__(self, settings=None):
        settings = settings or QSettings("KelvinScope", "Desktop")
        apply_theme(QApplication.instance(), settings.value("ui/theme", "dark"))
        super().__init__()
        self.setWindowTitle(TITLE)
        self.setWindowIcon(app_icon())
        self.resize(1340, 780)
        self.settings = settings
        self.workspace = tempfile.TemporaryDirectory(
            prefix="KelvinScope-", ignore_cleanup_errors=True
        )
        self.owned_roots = set()
        self.process = self.board = self.pick = self.editor = None
        self.results, self.dirs, self.state = {}, {}, {}
        self.generation = 0
        self.session_path = ""
        self.dirty = False
        self.pending_action = None
        self.cancel_pending = False
        self.close_after_cancel = False
        self.close_when_idle = False
        self.allow_close = False
        self.recent = self.settings.value("recent", [], type=list)
        self.setAcceptDrops(True)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.welcome()
        self.setup()
        self.actions_ui()
        self.coords = QLabel()
        self.coords.setMinimumWidth(0)
        self.coords.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.statusBar().addWidget(self.coords, 1)
        self.session_status = QLabel("分析项目未保存")
        self.session_status.setObjectName("session")
        self.session_status.setToolTip("Ctrl+S 保存当前分析项目")
        self.statusBar().addPermanentWidget(self.session_status)
        self.scale_label = QLabel("mm")
        self.scale_label.setObjectName("scale")
        self.layer_label = QLabel("")
        self.progress = QProgressBar()
        self.progress.setFixedSize(95, 6)
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.status_dot = QLabel()
        self.status_dot.setFixedSize(10, 10)
        self.status = QLabel("就绪")
        self.status.setMaximumWidth(430)
        for w in (self.layer_label, self.scale_label, self.progress, self.status_dot, self.status):
            self.statusBar().addPermanentWidget(w)
        self.clock = QTimer(self, interval=300)
        self.clock.timeout.connect(self.tick)
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self.changed)
        self.watcher.directoryChanged.connect(self.changed)
        self.refresh_icons()
        self.show_home()

    def showEvent(self, event):
        super().showEvent(event)
        apply_window_titlebar_theme(self, current_theme() == "dark")

    def set_theme(self, name):
        apply_theme(QApplication.instance(), name)
        name = current_theme()
        self.theme_actions[name].setChecked(True)
        self.settings.setValue("ui/theme", name)
        self.settings.sync()
        apply_window_titlebar_theme(self, name == "dark")
        self.refresh_icons()
        self.refresh_status()
        self.refresh_report_colors()
        if self.board:
            self.refresh_tree_icons()
            self.refresh_preparation_colors()
            self.refresh_diagnostic_colors()
            self.refresh_table_colors()
        self.canvas.update()

    def refresh_icons(self):
        t = theme_tokens()
        self.welcome_mark.setPixmap(icon("logo", t["icon_accent"], 44).pixmap(44, 44))
        for btn, key in self.welcome_icons:
            btn.setIcon(icon(key, t["icon_accent"]))
        for action, key in self.tool_icons:
            action.setIcon(icon(key, checkable=action.isCheckable()))

    def welcome(self):
        scroll = QScrollArea()
        scroll.setObjectName("welcome_scroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.welcome_scroll = scroll
        w, l = panel()
        w.setObjectName("welcome")
        scroll.setWidget(w)
        self.stack.addWidget(scroll)
        l.addStretch()
        row = QHBoxLayout()
        row.setContentsMargins(20, 12, 20, 12)
        row.setSpacing(0)
        row.addStretch(1)
        space = QWidget()
        space.setMaximumWidth(920)
        space.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.welcome_box = space
        mid = QVBoxLayout(space)
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(12)
        row.addWidget(space, 100)
        row.addStretch(1)
        l.addLayout(row)
        self.welcome_mark = QLabel()
        self.welcome_icons = []
        bar(
            mid,
            self.welcome_mark,
            label("KelvinScope", "title"),
            None,
            label("v" + __version__ + "    /    本地内核就绪", "accent"),
        )
        mid.addWidget(label("PCB 板级电流采样误差分析与 Kelvin 取样点优化工具"))
        mid.addSpacing(4)
        a, b = panel()
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(6)
        a.setMinimumWidth(205)
        a.setMaximumWidth(270)
        b.addWidget(label("开始工作", "accent"))
        for text, key, fn in [
            ("打开 PCB 工程    Ctrl+O", "open", self.choose),
            ("打开分析项目", "stack", self.restore),
            ("打开工程目录", "open", self.folder),
        ]:
            btn = button(text, fn)
            self.welcome_icons.append((btn, key))
            btn.setObjectName("demo")
            b.addWidget(btn)
        b.addStretch()
        d, e = panel()
        e.setContentsMargins(0, 0, 0, 0)
        e.setSpacing(6)
        self.demo_buttons = {}
        for g_idx, (group_key, group_title) in enumerate(DEMO_GROUPS):
            if g_idx:
                e.addSpacing(6)
            e.addWidget(
                label(
                    group_title,
                    "accent" if group_key == "showcase" else "section_muted",
                )
            )
            for i, spec in enumerate(DEMOS):
                if spec["group"] != group_key:
                    continue
                btn = button(
                    f"0{i + 1}      {spec['title']}",
                    lambda i=i: self.demo(i),
                )
                btn.setObjectName(
                    "demo_featured" if group_key == "showcase" else "demo"
                )
                btn.setToolTip(spec["tip"])
                e.addWidget(btn)
                self.demo_buttons[spec["key"]] = btn
        e.addStretch()
        cols = QHBoxLayout()
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(24)
        cols.addWidget(a, 1)
        cols.addWidget(d, 2)
        mid.addLayout(cols)
        bar(mid, label("最近打开", "accent"), None, button("使用说明   F1", self.help))
        self.history = QListWidget()
        self.history.setFixedHeight(84)
        self.history.itemActivated.connect(lambda item: self.open_path(item.text()))
        mid.addWidget(self.history)
        mid.addWidget(label("也可以拖入 .eprj3、完整工程目录或 .kscope 分析项目"))
        l.addStretch()

    def setup(self):
        self.vert = QSplitter(Qt.Vertical)
        self.split = QSplitter()
        self.vert.addWidget(self.split)
        self.stack.addWidget(self.vert)
        self.left = QTabWidget()
        self.left.setMinimumWidth(182)
        self.split.addWidget(self.left)
        page, l = panel()
        self.left.addTab(page, "工程")
        self.pcb = combo([], 95)
        self.pcb.activated.connect(self.switch_board)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.itemClicked.connect(self.tree_click)
        l.addWidget(self.pcb)
        l.addWidget(self.tree)
        page, l = panel()
        self.left.addTab(page, "图层")
        self.layers = QListWidget()
        self.layers.itemChanged.connect(self.layer_check)
        self.layers.currentRowChanged.connect(self.layer_row)
        l.addWidget(self.layers)
        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(0, 100)
        self.opacity.valueChanged.connect(self.alpha)
        l.addWidget(label("当前层透明度控制"))
        l.addWidget(self.opacity)
        bar(
            l,
            button("单层", lambda: self.solo(True)),
            button("全部", lambda: self.solo(False)),
            button("颜色", self.color),
        )
        for index, key in enumerate(("网络", "器件")):
            page, l = panel()
            self.left.addTab(page, key)
            search = QLineEdit()
            search.setPlaceholderText("搜索" + key + "，回车定位")
            w = table([])
            l.addWidget(search)
            l.addWidget(w)
            search.textChanged.connect(lambda s, w=w: self.filter(w, s))
            search.returnPressed.connect(lambda w=w: self.first(w))
            if index:
                self.components = w
                self.component_search = search
                w.cellClicked.connect(
                    lambda i, j: self.select(self.board["components"][i], True)
                )
            else:
                self.networks = w
                self.net_search = search
                w.cellClicked.connect(self.network)
                self.isolate = QCheckBox("隔离网络")
                self.isolate.toggled.connect(self.isolation)
                bar(l, self.isolate, button("清除高亮", self.unfocus))
        page, l = panel()
        l.setContentsMargins(0, 0, 0, 0)
        self.split.addWidget(page)
        self.split.setStretchFactor(1, 1)
        strip, line = panel()
        strip.setObjectName("strip")
        self.mode = combo(MODES, 135)
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.channel = combo([], 84)
        self.case = combo([], 104)
        self.contact = combo([], 85)
        for w, tip in [
            (self.mode, "画布显示模式"),
            (self.channel, "读数通道"),
            (self.case, "有符号测试工况"),
            (self.contact, "接触假设 · 切换后重新分析场量"),
        ]:
            w.setToolTip(tip)
        for w in [self.channel, self.case, self.contact]:
            w.currentIndexChanged.connect(self.switch_values)
        bar(
            line,
            self.mode,
            self.channel,
            self.case,
            self.contact,
            button("色标", self.range_dialog),
        )
        l.addWidget(strip)
        self.canvas = Canvas(self)
        l.addWidget(self.canvas, 1)
        self.right = QTabWidget()
        self.right.setMinimumWidth(205)
        self.split.addWidget(self.right)
        self.properties = []
        for i, title in enumerate(("属性", "工况", "结果", "推荐")):
            page, l = panel()
            w = QTextBrowser()
            self.properties.append(w)
            l.addWidget(w)
            if i == 1:
                l.addWidget(button("编辑工况及优化参数", self.edit))
            if i == 3:
                l.addWidget(button("运行优化", lambda: self.calculate("optimize")))
            self.right.addTab(page, title)
        self.bottom = QTabWidget()
        self.vert.addWidget(self.bottom)
        self.vert.setStretchFactor(0, 1)
        page, l = panel()
        self.severity = combo(["全部级别", "错误", "警告", "信息"], 98)
        self.severity.currentIndexChanged.connect(self.diags)
        self.info = label("")
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bar(l, self.severity, self.info)
        self.diag = table([])
        self.diag.cellClicked.connect(self.locate_error)
        l.addWidget(self.diag)
        self.bottom.addTab(page, "诊断信息")
        self.parse = table([])
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2500)
        (
            self.matrix,
            self.mesh,
            self.contrib,
            self.ranks,
            self.compare_table,
            self.tasks,
        ) = [table([]) for _ in range(6)]
        self.matrix.cellClicked.connect(self.matrix_pick)
        self.contrib.cellClicked.connect(self.region)
        self.ranks.cellClicked.connect(self.candidate)
        self.compare_table.cellClicked.connect(
            lambda i, j: self.case.setCurrentIndex(i)
        )
        for k, w in zip(
            (
                "解析结果",
                "求解日志",
                "响应矩阵",
                "网格收敛",
                "误差贡献",
                "推荐方案",
                "改板对比",
                "运行任务",
            ),
            (
                self.parse,
                self.log,
                self.matrix,
                self.mesh,
                self.contrib,
                self.ranks,
                self.compare_table,
                self.tasks,
            ),
        ):
            self.bottom.addTab(w, k)
        fill(self.tasks, ["任务", "状态", "耗时 s", "执行详情"], [])
        self.preparation = table([])
        self.preparation.cellClicked.connect(self.locate_preparation)
        self.preparation_tab = self.bottom.addTab(self.preparation, "分析准备")
        self.revalidate_probe = {}
        self.revalidate_button = None
        self.delivery = None
        for w in (self.split, self.vert):
            w.setHandleWidth(4)
            w.setChildrenCollapsible(False)
        self.reset_layout()

    def actions_ui(self):
        self.tools = QToolBar()
        self.tools.setMovable(False)
        self.tools.setIconSize(QSize(19, 19))
        self.tools.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(self.tools)
        self.bound = []
        self.tool_icons = []
        menus = [
            self.menuBar().addMenu(name)
            for name in ("文件", "工程", "分析", "视图", "示例", "帮助")
        ]

        def action(m, name, fn, short="", key="", check=False):
            a = QAction(name, self)
            if short:
                a.setShortcut(short)
            if key:
                self.tool_icons.append((a, key))
                self.tools.addAction(a)
            if check:
                a.setCheckable(True)
                # 工具栏选中图标为白色，菜单使用原生勾选标记。
                a.setIconVisibleInMenu(False)
            a.setToolTip(name + "   " + short)
            a.triggered.connect(lambda checked=False: fn(checked) if check else fn())
            menus[m].addAction(a)
            if (
                m in (1, 2, 3) or name in ("保存", "另存为", "导出", "关闭工程")
            ) and name != "取消":
                self.bound.append(a)
            return a

        action(0, "打开", self.choose, "Ctrl+O", "open")
        action(0, "打开工程目录", self.folder)
        action(0, "打开分析项目", self.restore, "Ctrl+Shift+O")
        action(0, "保存", self.save, "Ctrl+S", "save")
        action(0, "另存为", self.save_as, "Ctrl+Shift+S")
        action(0, "关闭工程", self.show_home, "Ctrl+W")
        self.tools.addSeparator()
        action(1, "配置", self.edit, "Ctrl+,", "config")
        action(1, "导入已有工况", self.import_cfg)
        action(1, "指定覆铜凭据", lambda: self.evidence("proof"))
        action(1, "从双网表识别采样链", lambda: self.evidence("nets"))
        action(2, "分析", lambda: self.calculate("solve"), "F5", "solve")
        action(2, "优化", lambda: self.calculate("optimize"), "F6", "opt")
        action(2, "对比", self.compare_dialog, "F7", "compare")
        action(0, "导出", self.export, "Ctrl+E", "export")
        self.stop = action(2, "取消", self.cancel, "Ctrl+Break", "stop")
        self.stop.setEnabled(False)
        self.tools.addSeparator()
        action(3, "全板", lambda: self.canvas.fit(), "F", "fit")
        action(
            3,
            "框选",
            lambda x: setattr(self.canvas, "box", x),
            "Z",
            "search",
            check=True,
        )
        self.grid_action = action(3, "网格", self.set_grid, "G", "grid", check=True)
        self.grid_action.setChecked(True)
        action(3, "搜索位号", lambda: self.search(3), "Ctrl+F")
        action(3, "搜索网络", lambda: self.search(2), "Ctrl+L")
        for i, key in enumerate(("left", "right", "bottom")):
            a = action(
                3,
                ["工程面板", "属性面板", "分析面板"][i],
                lambda i=i: self.toggle(i),
                ["Ctrl+1", "Ctrl+2", "Ctrl+3"][i],
                key,
            )
            self.tools.widgetForAction(a).setToolButtonStyle(Qt.ToolButtonIconOnly)
        action(3, "恢复布局", self.reset_layout, "Ctrl+0")
        menus[3].addSeparator()
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_actions = {}
        for key, title in (("dark", "深色工业主题"), ("light", "浅色仪器主题")):
            act = menus[3].addAction(title)
            self.theme_group.addAction(act)
            act.setCheckable(True)
            act.setChecked(key == current_theme())
            act.triggered.connect(lambda checked=False, key=key: self.set_theme(key))
            self.theme_actions[key] = act
        self.demo_menu = menus[4]
        self.demo_actions = {}
        for g_idx, (group_key, group_title) in enumerate(DEMO_GROUPS):
            if g_idx:
                menus[4].addSeparator()
            header = QWidgetAction(self)
            header.setText(group_title)
            header.setEnabled(False)
            header.setDefaultWidget(
                label(
                    group_title,
                    "menu_section" if group_key == "showcase" else "menu_section_muted",
                )
            )
            menus[4].addAction(header)
            for i, spec in enumerate(DEMOS):
                if spec["group"] != group_key:
                    continue
                act = action(4, spec["title"], lambda i=i: self.demo(i))
                act.setToolTip(spec["tip"])
                self.demo_actions[spec["key"]] = act
        action(5, "使用说明", self.help, "F1")
        QShortcut("Esc", self, activated=self.end_pick)

    def reset_layout(self):
        for w in (self.left, self.right, self.bottom):
            w.show()
        self.split.setSizes([220, max(350, self.width() - 510), 278])
        self.vert.setSizes([max(310, self.height() - 288), 165])

    def toggle(self, i):
        w = (self.left, self.right, self.bottom)[i]
        w.setVisible(w.isHidden())

    def help(self):
        QMessageBox.information(self, TITLE, HELP)

    def note(self, text, level="ok"):
        self.status.setText(text)
        self.status.setToolTip(text)
        if getattr(self, "status_level", None) != level:
            self.status_level = level
            self.refresh_status()

    def refresh_status(self):
        t = theme_tokens()
        color = t["status_" + self.status_level]
        self.status_dot.setStyleSheet(f"background:{color}; border-radius:5px; padding:0")
        self.status.setStyleSheet("color:" + t[self.status_level + "_text"])

    def update_save_status(self):
        if self.session_path:
            name = Path(self.session_path).name
            prefix = "需另存 · " if copy_required(self.state) else ("● " if self.dirty else "✓ ")
            self.session_status.setText(prefix + name)
            self.session_status.setToolTip(self.session_path)
            mark = "*" if self.dirty else ""
            self.setWindowTitle(f"{mark}{name}   —   {TITLE}")
        else:
            self.session_status.setText("未保存分析项目" if self.dirty else "新分析项目")
            self.session_status.setToolTip("Ctrl+S 首次保存为 .kscope 分析项目")

    def mark_dirty(self):
        self.dirty = True
        self.update_save_status()

    def ask_unsaved(self, operation):
        box = QMessageBox(self)
        box.setWindowTitle("未保存的分析项目")
        box.setText(f"当前分析项目有未保存内容，继续{operation}？")
        save = box.addButton("保存", QMessageBox.AcceptRole)
        discard = box.addButton("放弃更改", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        if box.clickedButton() is save:
            return "save"
        if box.clickedButton() is discard:
            return "discard"
        return "cancel"

    def ensure_can_leave(self, action, operation="切换"):
        if not self.dirty:
            return True
        choice = self.ask_unsaved(operation)
        if choice == "cancel":
            return False
        if choice == "discard":
            self.cancel()
            if self.process or self.cancel_pending:
                self.note("正在等待任务退出 · 当前工作仍保留", "warn")
                return False
            self.dirty = False
            self.update_save_status()
            return True
        self.pending_action = action
        if self.process:
            self.cancel()
            if self.process or self.cancel_pending:
                self.pending_action = None
                self.note("正在等待任务退出 · 保存未启动", "warn")
                return False
        if not self.save():
            self.pending_action = None
        return False

    def remove_owned_root(self, root):
        path = Path(root).resolve()
        workspace = Path(self.workspace.name).resolve()
        if path not in self.owned_roots or not path.is_relative_to(workspace):
            return
        shutil.rmtree(path, ignore_errors=True)
        self.owned_roots.discard(path)

    def prune_workspaces(self):
        if self.canvas.pool.activeThreadCount():
            QTimer.singleShot(50, self.prune_workspaces)
            return
        referenced = [Path(path).resolve() for path in self.dirs.values()]
        if getattr(self, "data_root", None):
            referenced.append(Path(self.data_root).resolve())
        if self.process and getattr(self, "current", None):
            referenced.append(Path(self.current).resolve())
        for root in tuple(self.owned_roots):
            if not any(path.is_relative_to(root) for path in referenced):
                self.remove_owned_root(root)

    def search(self, i):
        self.left.show()
        self.left.setCurrentIndex(i)
        (self.component_search if i == 3 else self.net_search).setFocus()

    def set_grid(self, b):
        self.canvas.grid = b
        self.canvas.update()

    def show_home(self):
        if self.board and not self.ensure_can_leave(self._show_home, "关闭工程"):
            return
        self._show_home()

    def _show_home(self):
        self.cancel()
        if self.process or self.cancel_pending:
            self.note("正在等待任务退出 · 当前工作仍保留", "warn")
            return
        self.watch([])
        self.catalog = None
        self.board = None
        self.pick = None
        if self.editor:
            self.editor.reject()
            self.editor.deleteLater()
            self.editor = None
        self.layer_label.clear()
        self.scale_label.clear()
        self.state, self.results, self.dirs = {}, {}, {}
        self.data_root = None
        self.session_path = ""
        self.dirty = False
        self.prune_workspaces()
        self.regions, self.compared, self.filtered = [], [], []
        self.canvas.clean()
        self.stack.setCurrentIndex(0)
        self.history.clear()
        self.history.addItems(self.recent)
        self.setWindowTitle(TITLE)
        self.update_save_status()
        self.tools.setVisible(False)
        self.coords.setText("本地运行   |   工程只读")
        self.note("就绪")
        for a in self.bound:
            a.setEnabled(False)

    def closeEvent(self, e):
        if self.allow_close:
            self.cancel()
            if self.process:
                self.close_after_cancel = True
                e.ignore()
                return
            self.canvas.cancel_background_work()
            if self.canvas.pool.activeThreadCount():
                e.ignore()
                self.close_when_idle = True
                QTimer.singleShot(50, self.finish_close_when_idle)
                return
            self.workspace.cleanup()
            e.accept()
            return
        if self.board and not self.ensure_can_leave(self.close, "退出程序"):
            e.ignore()
            return
        self.cancel()
        if self.process:
            self.close_after_cancel = True
            e.ignore()
            return
        self.allow_close = True
        self.canvas.cancel_background_work()
        if self.canvas.pool.activeThreadCount():
            e.ignore()
            self.close_when_idle = True
            QTimer.singleShot(50, self.finish_close_when_idle)
            return
        self.workspace.cleanup()
        e.accept()

    def finish_close_when_idle(self):
        if not self.close_when_idle:
            return
        if self.process or self.canvas.pool.activeThreadCount():
            QTimer.singleShot(50, self.finish_close_when_idle)
            return
        self.close_when_idle = False
        self.allow_close = True
        self.close()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and e.mimeData().urls()[0].isLocalFile():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            self.open_path(e.mimeData().urls()[0].toLocalFile())
            e.acceptProposedAction()

    def choose(self):
        self.open_path(
            QFileDialog.getOpenFileName(
                self, "打开 PCB 工程", "", "嘉立创 EDA (*.eprj3)"
            )[0]
        )

    def folder(self):
        self.open_path(QFileDialog.getExistingDirectory(self, "完整工程目录"))

    def restore(self):
        self.open_path(
            QFileDialog.getOpenFileName(
                self, "恢复分析项目", "", "KelvinScope (*.kscope)"
            )[0]
        )

    def open_path(self, path, **extra):
        if path:
            if str(path).lower().endswith(".kscope"):
                action = lambda: self.start("restore", {}, path)
            else:
                state = dict(path=str(Path(path).resolve()), **extra)
                action = lambda: self.start("open", state)
            if self.ensure_can_leave(action, "打开其他工程"):
                action()

    def demo(self, i):
        try:
            if isinstance(i, str):
                matches = [k for k, item in enumerate(DEMOS) if item["key"] == i]
                if not matches:
                    raise KeyError(f"未知示例: {i}")
                idx = matches[0]
            elif isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(DEMOS):
                idx = i
            else:
                raise IndexError(f"无效示例索引: {i!r}")
            spec = DEMOS[idx]
            root = examples()
            extra = {
                "config": read(root / spec["config"]),
                "source": spec["source"],
                "demo": spec["key"],
            }
            if spec.get("proof"):
                extra["proof"] = str((root / spec["proof"]).resolve())
            if spec.get("after"):
                extra["after"] = str((root / spec["after"]).resolve())
            if spec.get("after_proof"):
                extra["after_proof"] = str((root / spec["after_proof"]).resolve())
            if spec.get("refine") is not None:
                extra["refine"] = spec["refine"]
            self.open_path(root / spec["path"], **extra)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            RuntimeError,
            ArithmeticError,
        ) as e:
            self.fail(str(e))

    def start(self, kind, s=None, target=""):
        if self.cancel_pending:
            self.note("正在等待任务进程退出", "warn")
            return False
        if self.process and kind not in ("open", "restore"):
            self.note("任务进行中 · 请等待完成或先取消", "warn")
            return False
        if (
            kind == "export"
            and 4 <= self.canvas.mode <= 6
            and (self.canvas.timer.isActive() or self.canvas.pool.activeThreadCount())
        ):
            self.note("场图正在刷新 · 绘制完成后再导出", "warn")
            return False
        self.cancel()
        if self.process:
            return False
        if self.pick:
            self.pick.reject()
            self.pick = None
        self.last_error = ""
        self.job = kind
        self.target = str(target)
        self.started = time.perf_counter()
        self.latest = ""
        root = Path(tempfile.mkdtemp(dir=self.workspace.name))
        self.owned_roots.add(root.resolve())
        self.current = root
        state = deepcopy(self.state if s is None else s)
        if kind == "export":
            if not self.canvas.grab().save(str(root / "PCB.png")):
                self.fail("无法保存画布图像，请检查临时目录可用空间")
                self.remove_owned_root(root)
                return
            if "compare" in self.results:
                cv = self.canvas
                old = cv.mode, cv.view, cv.auto
                cv.mode = 9
                cv.fit()
                saved = cv.grab().save(str(root / "compare.png"))
                cv.mode, cv.view, cv.auto = old
                cv.invalidate()
                if not saved:
                    self.fail("无法保存改板视图，请检查临时目录可用空间")
                    self.remove_owned_root(root)
                    return
        if kind in ("save", "export"):
            cv = self.canvas
            state["ui"] = {
                "view": cv.view,
                "mode": cv.mode,
                "case": cv.case,
                "ch": cv.ch,
                "layers": cv.layers,
                "grid": cv.grid,
                "rank": cv.rank,
                "split": self.split.sizes(),
                "vert": self.vert.sizes(),
                "hidden": [w.isHidden() for w in [self.left, self.right, self.bottom]],
                "tabs": [
                    w.currentIndex() for w in [self.left, self.right, self.bottom]
                ],
            }
        dirs = {} if kind in ("open", "restore") else dict(self.dirs)
        if kind == "optimize":
            dirs.pop("compare", None)
            state.pop("recommendation", None)
        if kind == "compare" and state.get("recommendation"):
            dirs = {}
        write(
            root / "job.json",
            {"kind": kind, "state": state, "target": self.target, "dirs": dirs},
        )
        p = self.process = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)
        n = self.generation
        p.readyReadStandardOutput.connect(lambda: self.output(p, n))
        p.finished.connect(lambda code, status: self.finish(n, code))
        p.errorOccurred.connect(
            lambda err: self.finish(n, 2) if err == QProcess.FailedToStart else None
        )
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            exe = exe.with_name("python.exe")
        p.start(
            str(exe),
            ["-B", "-X", "utf8", "-u", "-m", "kelvinscope.gui.service", str(root)],
        )
        self.stop.setEnabled(True)
        self.progress.show()
        self.clock.start()
        self.taskrow = add(self.tasks, [TASK[kind], "运行中", "0", "正在启动"])
        self.tasks.scrollToBottom()
        self.tick()
        if kind in NAMES or kind == "revalidate":
            self.bottom.setCurrentIndex(2)
        if kind in ("revalidate", "probe") and self.revalidate_button:
            self.revalidate_button.setEnabled(False)
            self.probe_button.setEnabled(False)
        return True

    def output(self, p, n):
        if n != self.generation:
            return
        text = bytes(p.readAllStandardOutput()).decode("utf8", "replace").strip()
        if text:
            self.log.appendPlainText(text)
            self.latest = text.splitlines()[-1]
            self.tick()

    def tick(self):
        if not self.process:
            return
        sec = f"{time.perf_counter() - self.started:.1f}"
        self.tasks.item(self.taskrow, 2).setText(sec)
        self.tasks.item(self.taskrow, 3).setText(self.latest)
        self.note(f"{TASK[self.job]}   {sec} s    {self.latest[:40]}", "warn")

    def idle(self, message):
        self.tick()
        self.tasks.item(self.taskrow, 1).setText(message)
        self.stop.setEnabled(False)
        self.progress.hide()
        self.clock.stop()
        self.process.deleteLater()
        self.process = None
        self.cancel_pending = False
        self.generation += 1
        if self.board and self.job in ("probe", "revalidate"):
            self.refresh_preparation()

    def cancel(self):
        if self.process:
            if self.cancel_pending:
                return
            p = self.process
            save_target = self.target if self.job == "save" else ""
            save_root = self.current if save_target else None
            self.generation += 1
            if self.job == "revalidate":
                # 不强杀持有 EDA 会话的进程，留出只读回查、关闭和清理的机会。
                (self.current / "cancel").touch()
                self.cancel_pending = True
                self.stop.setEnabled(False)
                p.finished.connect(lambda *_: self.finish_cancelled(p, "", None))
                self.note("已请求取消 · 等待当前 EDA 调用返回并关闭隔离会话", "warn")
                return
            p.kill()
            finished = p.waitForFinished(3000)
            if not finished:
                p.kill()
                finished = p.waitForFinished(3000)
            if not finished:
                self.cancel_pending = True
                p.finished.connect(
                    lambda *_: self.finish_cancelled(p, save_target, save_root)
                )
                self.note("任务已终止请求 · 等待子进程退出", "warn")
                return
            if save_target and save_root:
                remove_save_temp(save_target, save_root)
            self.idle("已取消")
            self.remove_owned_root(self.current)
            self.note("任务已取消 · 保留上次有效内容", "warn")

    def finish_cancelled(self, process, save_target, save_root):
        if self.process is not process:
            return
        if save_target and save_root:
            remove_save_temp(save_target, save_root)
        root = self.current
        self.idle("已取消")
        self.remove_owned_root(root)
        self.note("任务已取消 · 保留上次有效内容", "warn")
        if self.close_after_cancel:
            self.close_after_cancel = False
            QTimer.singleShot(0, self.close)

    def finish(self, n, code):
        if n != self.generation or not self.process:
            return
        root = self.current
        kind = self.job
        self.idle("失败" if code else "完成")
        try:
            if code:
                error = read(root / "error.json") if (root / "error.json").exists() else {}
                err = error.get("error", "任务进程退出 · " + self.latest)
                if kind == "restore" and error.get("relocation"):
                    self.request_relocation(root, error["relocation"], err)
                    return
                if "INPUT_CHANGED" in err and kind not in ("open", "restore"):
                    self.changed()
                raise ValueError(err)
            result = read(root / "done.json")
            if kind in ("probe", "revalidate"):
                if kind == "probe":
                    self.revalidate_probe = result["probe"]
                    self.note(
                        self.revalidate_probe["reason"],
                        self.readiness_level if self.revalidate_probe["available"] else "warn",
                    )
                else:
                    self.delivery = result["delivery"]
                    self.note("复验通过 · 在分析准备中载入已复验副本与凭据", "ok")
                    self.bottom.show()
                    self.bottom.setCurrentWidget(self.preparation)
                self.remove_owned_root(root)
                self.refresh_preparation()
                return
            s = result["state"]
            if kind in ("open", "restore"):
                data = read(root / "boards.json")
                self.catalog = data
                self.data_root = root
                if self.editor:
                    self.editor.reject()
                    self.editor.deleteLater()
                    self.editor = None
                self.state = s
                self.session_path = self.target if kind == "restore" else ""
                self.dirty = bool(
                    (kind == "open" and s.get("config")) or s.get("migration_pending")
                )
                self.revalidate_probe = {}
                self.delivery = None
                sel = next(
                    i for i, b in enumerate(data["boards"]) if b["uuid"] == s["pcb"]
                )
                choices(self.pcb, [b["name"] for b in data["boards"]], sel)
                self.stack.setCurrentIndex(1)
                self.tools.show()
                for a in self.bound:
                    a.setEnabled(True)
                self.bind(sel)
                self.update_save_status()
                self.prune_workspaces()
                self.remember(self.target or s["path"])
                if s.get("identified"):
                    suggestion = s.pop("identified")
                    for channel in suggestion["channels"]:
                        channel["direction"] = None
                    self.configure(
                        template(self.board) | suggestion,
                        "工程双网表 · 方向、均流及材料待确认",
                        False,
                    )
                    self.edit()
                if kind == "restore" and result["dirs"]:
                    self.restore_results(result["dirs"])
                if kind == "restore" and not result["dirs"] and not s.get("stale"):
                    self.restore_results({})
                if s.get("stale"):
                    self.note(
                        "结果待复核 · 保存将另存配置，历史结果保留在原文件",
                        "warn",
                    )
                elif s.get("migration_pending"):
                    self.note(
                        "旧版会话已载入 · Ctrl+S 将另存为新版，保留原文件",
                        "warn",
                    )
                if kind == "open" and "demo" in s and self.readiness["status"] == "可继续计算":
                    self.calculate("solve")
                if self.can_probe():
                    self.probe_eda()
            elif kind in NAMES:
                self.state = s
                self.calculation_failure = ""
                if kind == "compare" and s.get("recommendation"):
                    self.canvas.ch = self.canvas.excite = self.canvas.case = (
                        self.canvas.rank
                    ) = 0
                    self.properties[0].clear()
                if kind == "solve":
                    s["solved_contact"] = s.get("contact", "主接触")
                self.watch_inputs()
                self.restore_results(result["dirs"], kind)
                self.prune_workspaces()
                self.mark_dirty()
                if self.canvas.selected:
                    tab = self.right.currentIndex()
                    self.select(self.canvas.selected)
                    self.right.setCurrentIndex(tab)
            else:
                if kind == "save":
                    self.remember(self.target)
                    self.session_path = self.target
                    for key in ("migration_pending", "migrated_from", "save_copy_required"):
                        self.state.pop(key, None)
                    self.dirty = False
                    self.update_save_status()
                    action = self.pending_action
                    self.pending_action = None
                    self.remove_owned_root(root)
                    if action:
                        action()
                        return
                self.note("已完成 · " + self.target)
                self.log.appendPlainText("已保存 " + self.target)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            RuntimeError,
            ArithmeticError,
        ) as e:
            import traceback

            self.log.appendPlainText(traceback.format_exc())
            if kind == "save":
                self.pending_action = None
                self.mark_dirty()
            if kind == "probe":
                self.revalidate_probe = {"available": False, "reason": f"探测失败 · {e}"}
                self.refresh_preparation()
                self.remove_owned_root(root)
                self.note(self.revalidate_probe["reason"], "err")
                return
            if self.board and kind in NAMES:
                self.calculation_failure = str(e)
                self.refresh_preparation()
            self.fail(str(e))
            if kind == "revalidate":
                self.delivery = None
                self.refresh_preparation()
            if kind not in ("open", "restore"):
                self.remove_owned_root(root)

    def request_relocation(self, root, missing, reason):
        self.remove_owned_root(root)
        changes = {}
        for item in missing:
            key = item["key"]
            if key in ("path", "after"):
                value = QFileDialog.getExistingDirectory(
                    self,
                    "重新关联" + item["label"] + "\n" + item["path"],
                )
            else:
                value = QFileDialog.getOpenFileName(
                    self,
                    "重新选择" + item["label"] + "\n" + item["path"],
                    "",
                    "JSON (*.json)",
                )[0]
            if not value:
                self.note("恢复已取消 · 当前工作区与分析项目均保留", "warn")
                self.remove_owned_root(root)
                return
            changes[key] = value
        self.log.appendPlainText(reason)
        self.start("restore", {"relocate": changes}, self.target)

    def remember(self, path):
        self.recent = [path] + [p for p in self.recent if p != path][:7]
        self.settings.setValue("recent", self.recent)

    def watch(self, paths):
        old = self.watcher.files() + self.watcher.directories()
        if old:
            self.watcher.removePaths(old)
        if paths:
            self.watcher.addPaths(sorted(set(paths)))

    def watch_inputs(self):
        files = []
        for k, proof, stamp in zip(
            ("path", "after"), ("proof", "after_proof"), self.state["stamps"]
        ):
            root = Path(self.state[k])
            if root.is_file():
                root = root.parent
            files += [str(root / name) for name in stamp["files"]]
            for name in ("pcb", "sch", "lib", "library"):
                folder = root / name
                if folder.exists():
                    files.extend(
                        map(
                            str, [folder, *[p for p in folder.rglob("*") if p.is_dir()]]
                        )
                    )
            if self.state.get(proof):
                files.append(self.state[proof])
            elif stamp["proof"]:
                from ..proof import proof_path

                files.append(str(proof_path(stamp, self.state["pcb"])))
        self.watch(files)

    def changed(self, *_):
        if not self.board:
            return
        if self.state.get("changed"):
            return
        self.cancel()
        self.state["changed"] = True
        self.state["save_copy_required"] = True
        self.discard()
        self.mark_dirty()
        self.note("结果已失效 · 输入发生变化，请重新打开工程", "err")

    def bind(self, i):
        backfill_started = time.perf_counter()
        b = self.board = self.catalog["boards"][i]
        s = self.state
        self.setWindowTitle(f"{s['name']}   /   {b['name']}    —    {TITLE}")
        self.canvas.load(b, self.data_root / f"board{i}.bin")
        self.results, self.dirs = {}, {}
        s["board_name"] = b["name"]
        s.setdefault("config", template(b))
        s.setdefault("source", "参考假设 · 待确认")
        s.setdefault("times", {})
        s["diagnostics"] = b["diagnostics"] + [
            d for d in self.catalog["projectDiagnostics"] if d not in b["diagnostics"]
        ]
        self.calculation_failure = ""
        counts = b["counts"]
        size = b.get("size_mm") or []
        m = sum(bool(a["accepted"]) for a in b["pour_checks"])
        summary = [
            ("尺寸 mm", " × ".join(num(x) for x in size) or "板框不可用"),
            ("铜层", len(b["stack"])),
            ("器件", counts["components"]),
            ("焊盘", counts["pads"]),
            ("网络", counts["nets"]),
            ("过孔", counts["vias"]),
            ("走线", counts["tracks"]),
            ("有效 / 覆铜区", f"{m} / {len(b['pour_checks'])}"),
            ("分流候选", len(b["shunts"])),
            ("导电区", counts["regions"]),
        ]
        s["summary"] = "  ·  ".join(f"{k} {v}" for k, v in summary)
        fill(self.parse, [k for k, v in summary], [[v for k, v in summary]])
        self.report(
            b["name"] + " · " + ("解析阻断" if b["blocked"] else "已解析"),
            summary,
            "来源 · 工程提取\n"
            + s["name"]
            + "\n"
            + b["uuid"]
            + "\n双击适应全板，Shift 拖动框选。",
            0,
        )
        self.coords.setText("本地运行   |   工程只读")
        self.layers.blockSignals(True)
        self.layers.clear()
        for k, (_, color, _) in self.canvas.layers.items():
            self.layers.addItem(f"L{k}      " + ({1: "顶层", 2: "底层"}.get(k, "内层")))
            item = self.layers.item(self.layers.count() - 1)
            item.setCheckState(Qt.Checked)
            item.setData(Qt.DecorationRole, QColor(color))
        self.layers.blockSignals(False)
        self.layers.setCurrentRow(0)
        self.layer_check()
        self.net_search.clear()
        self.component_search.clear()
        self.isolate.setChecked(False)
        fill(
            self.networks,
            ["网络", "铜岛", "焊盘"],
            [[a["name"], len(a["islands"]), len(a["pads"])] for a in b["nets"]],
        )
        fill(
            self.components,
            ["位号", "型号 / 封装"],
            [[a["ref"], a.get("part") or a["footprint"]] for a in b["components"]],
        )
        self.right.setCurrentIndex(0)
        self.left.setCurrentIndex(0)
        self.bottom.show()
        self.bottom.setCurrentWidget(self.preparation)
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(0)
        self.mode.blockSignals(False)
        self.severity.setCurrentIndex(0)
        self.diags()
        self.refresh()
        self.watch_inputs()
        self.note("分析准备 · " + self.readiness["status"], self.readiness_level)
        self.log.appendPlainText(
            f"主线程数据回填完成 · {time.perf_counter() - backfill_started:.3f} s"
        )

    def switch_board(self, i):
        if not self.board:
            return
        b = self.catalog["boards"][i]
        if b is self.board:
            return
        self.open_path(self.state["path"], pcb=b["uuid"])

    def restore_results(self, dirs, kind=None):
        cv = self.canvas
        values = {
            k: read(Path(path) / "view.json")
            if self.dirs.get(k) != path
            else self.results[k]
            for k, path in dirs.items()
        }
        self.results, self.dirs = values, dirs
        cv.make_diff()
        self.bottom.show()
        self.right.show()
        self.refresh()
        if kind == "solve":
            self.mode.setCurrentIndex(4)
            self.right.setCurrentIndex(2)
            self.bottom.setCurrentIndex(3 if values["solve"].get("order") else 4)
        elif kind == "optimize":
            self.mode.setCurrentIndex(8)
            self.right.setCurrentIndex(3)
            self.bottom.setCurrentIndex(6)
            if self.ranks.rowCount():
                self.candidate(0)
        elif kind == "compare":
            self.mode.setCurrentIndex(9)
            self.right.setCurrentIndex(3)
            self.bottom.setCurrentIndex(7)
        elif ui := self.state.get("ui"):
            self.split.setSizes(ui["split"])
            self.vert.setSizes(ui["vert"])
            for w, k, h in zip(
                (self.left, self.right, self.bottom), ui["tabs"], ui["hidden"]
            ):
                w.setCurrentIndex(k)
                w.setHidden(h)
            self.channel.setCurrentIndex(ui["ch"])
            self.case.setCurrentIndex(ui["case"])
            self.mode.setCurrentIndex(ui["mode"])
            self.grid_action.setChecked(ui["grid"])
            cv.grid = ui["grid"]
            cv.layers = {int(k): v for k, v in ui["layers"].items()}
            self.layers.blockSignals(True)
            for j, v in enumerate(cv.layers.values()):
                item = self.layers.item(j)
                item.setCheckState(Qt.Checked if v[0] else Qt.Unchecked)
                item.setData(Qt.DecorationRole, QColor(v[1]))
            self.layers.blockSignals(False)
            self.layer_check()
            cv.view = tuple(ui["view"])
            cv.auto = False
            cv.rank = ui["rank"]
            self.layer_row(self.layers.currentRow())
        cv.invalidate()
        self.show_values()
        if not values:
            return
        if self.readiness["status"] != "可继续计算":
            self.note("分析准备 · " + self.readiness["status"], self.readiness_level)
            return
        status = values.get("solve", {}).get("status")
        self.note(
            "已通过验证 · 解析参考" if status == "verified" else "计算完成 · 有条件通过",
            "ok",
        )

    def refresh(self):
        c = self.state["config"]
        names = [ch["name"] for ch in c.get("channels", [])]
        cases = [
            f"{i + 1}  ·  "
            + " / ".join(f"{r[k]:g}" if k in r else "待填" for k in names)
            + " A"
            for i, r in enumerate(c.get("cases_a", []))
        ]
        groups = ["主接触", *c.get("optimization", {}).get("contacts", {})]
        j = self.canvas.case
        if (
            len(cases) > 1
            and not any(c["cases_a"][0].values())
            and j == 0
            and not self.results
        ):
            j = 1
        choices(self.case, cases or [str(c.get("current_a", "—")) + " A"], j)
        choices(self.channel, names or ["单路"], self.canvas.ch)
        choices(self.contact, groups, groups.index(self.state.get("contact", "主接触")))
        self.canvas.ch = self.canvas.excite = self.channel.currentIndex()
        self.canvas.case = self.case.currentIndex()
        self.canvas.rank = 0
        self.update_tree()
        self.refresh_preparation()
        self.show_values()

    def refresh_preparation(self):
        from .preparation import LABELS, summarize

        b, s = self.board, self.state
        ports = None
        if (
            not b["blocked"]
            and b.get("size_mm")
            and not s.get("changed")
            and not s.get("stale")
            and s.get("confirmed", "demo" in s)
        ):
            ports = port_review(
                b, self.data_root / "ports.bin", s["config"], s.get("contact", "主接触")
            )
        other = {p["uuid"] for p in self.catalog["boards"] if p is not b}
        project = [
            d
            for d in self.catalog["projectDiagnostics"]
            if d["source"].get("doc") not in other
        ]
        self.readiness = summarize(
            b,
            project,
            state=s,
            ports=ports,
            results=self.results,
            failure=self.calculation_failure,
        )
        # 来源摘要属于运行时状态。保存时由 service.save 转入 session.2.provenance。
        s["source_summary"] = self.readiness["source_summary"]
        overall = self.readiness["status"]
        self.readiness_level = {"已阻断": "err", "需确认": "warn", "可继续计算": "ok"}[
            overall
        ]
        self.bottom.setTabText(self.preparation_tab, "分析准备 · " + overall)
        rows = self.readiness["items"]
        self.preparation.clearSpans()
        if self.readiness["needs_revalidation"]:
            rows.insert(0, {
                "subject": "同版复验", "status": "NEEDS_REVIEW",
                "evidence": "原工程只读", "location": b["uuid"],
                "action": "隔离副本重铺复验", "diagnostic": None,
            })
        fill(
            self.preparation,
            ["状态 / 来源", "对象 / 参数", "数值 / 检查依据", "定位", "建议动作"],
            [
                [
                    r.get("label") or LABELS[r["status"]],
                    r["subject"],
                    r["evidence"],
                    r["location"],
                    r["action"],
                ]
                for r in rows
            ],
        )
        self.refresh_preparation_colors()
        for i, width in enumerate((125, 170, 395, 250)):
            self.preparation.setColumnWidth(i, width)
        self.preparation.resizeRowsToContents()
        for i, row in enumerate(rows):
            if "source_item" in row:
                self.preparation.setRowHeight(i, 32)
        self.preparation.scrollToTop()
        if self.readiness["needs_revalidation"]:
            self.revalidation_controls()
        else:
            self.revalidate_button = self.probe_button = self.load_copy_button = None

    def refresh_preparation_colors(self):
        t = theme_tokens()
        keys = {"BLOCKED": "err_text", "NEEDS_REVIEW": "warn_text", "PASS": "ok_text"}
        for i, row in enumerate(self.readiness["items"]):
            key = keys[row["status"]]
            if item := row.get("source_item"):
                if not item["applicable"]:
                    key = "text_muted"
                elif item["source"] == "assumption":
                    key = "warn_text"
                elif item["source"] == "user":
                    key = "accent_ink"
            self.preparation.item(i, 0).setForeground(QColor(t[key]))

    def can_probe(self):
        return (
            self.readiness["needs_revalidation"] and not self.state.get("changed")
            and self.board.get("edit_version") == "4.1.126"
        )

    def revalidation_controls(self):
        # 把向导放在首行，用户无需横向滚动到建议动作列。
        controls = QWidget()
        layout = QHBoxLayout(controls)
        layout.setContentsMargins(4, 2, 4, 2)
        self.revalidate_button = button("隔离副本重铺复验", self.revalidate_pours)
        self.probe_button = button("重新检测", self.probe_eda)
        self.load_copy_button = button("载入已复验副本与凭据", self.load_verified_copy)
        enabled = self.can_probe() and not self.process
        self.revalidate_button.setEnabled(enabled and bool(self.revalidate_probe.get("available")))
        self.probe_button.setEnabled(enabled)
        self.load_copy_button.setVisible(bool(self.delivery))
        self.load_copy_button.setEnabled(enabled and bool(self.delivery))
        reason = self.revalidate_probe.get("reason", "正在检测本机同版客户端")
        if not self.can_probe():
            reason = "工程已变化，请重新打开" if self.state.get("changed") else "编辑版本未标定"
        self.revalidate_button.setToolTip(reason)
        hint = "复验通过 · " + self.delivery["path"] if self.delivery else reason + " · 原工程只读"
        self.revalidate_hint = label(hint)
        self.revalidate_hint.setTextFormat(Qt.PlainText)
        self.revalidate_hint.setToolTip(hint)
        self.revalidate_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        for widget in (self.load_copy_button, self.revalidate_button, self.probe_button):
            layout.addWidget(widget)
        layout.addWidget(self.revalidate_hint, 1)
        self.preparation.setSpan(0, 0, 1, self.preparation.columnCount())
        self.preparation.setCellWidget(0, 0, controls)
        self.preparation.setRowHeight(0, max(38, controls.sizeHint().height()))

    def probe_eda(self):
        if self.can_probe() and not self.process:
            self.start("probe", {})

    def revalidate_pours(self):
        if not self.can_probe() or not self.revalidate_probe.get("available") or self.process:
            return False
        target = QFileDialog.getExistingDirectory(
            self, "选择输出父目录 · 将新建隔离副本和凭据，原工程只读"
        )
        return bool(target) and self.start("revalidate", target=target)

    def load_verified_copy(self):
        if not self.delivery or self.process or self.state.get("changed"):
            return
        d = self.delivery
        extra = {"pcb": d["pcb"], "proof": d["proof"], "verified_delivery": d}
        config = self.state.get("config")
        if config and not config.get("input_sha256"):
            extra.update(config=deepcopy(config), confirmed=False, source="副本工况 · 请重新确认端口与材料")
        self.open_path(d["path"], **extra)

    def locate_preparation(self, i, _column):
        row = self.readiness["items"][i]
        if row.get("source_item"):
            self.show_source(row["source_item"])
        elif row["diagnostic"]:
            self.locate_diagnostic(row["diagnostic"])
        else:
            self.report(
                row["subject"],
                [("状态", self.preparation.item(i, 0).text())],
                "\n".join(row[k] for k in ("evidence", "location", "action")),
                0,
            )
            self.right.setCurrentIndex(0)

    def update_tree(self):
        self.tree.clear()
        b = self.board

        def group(name, key, items, symbol):
            parent = QTreeWidgetItem(self.tree, [f"{name}    {len(items)}"])
            parent.setData(0, Qt.UserRole + 1, symbol)
            for i, item in enumerate(items):
                row = QTreeWidgetItem(parent, [item])
                row.setData(0, Qt.UserRole, (key, i))
                row.setToolTip(0, item)
            parent.setExpanded(key != "case")

        group("电路板", "pcb", [a["name"] for a in self.catalog["boards"]], "board")
        group(
            "分流候选",
            "shunt",
            [
                str(a["ref"]) + "    " + num(a.get("resistance_ohm"), 1000) + " mΩ"
                for a in b["shunts"]
            ],
            "shunt",
        )
        group(
            "采样通道",
            "ch",
            [x["name"] for x in self.state["config"].get("channels", [])],
            "wave",
        )
        group(
            "测试工况",
            "case",
            [self.case.itemText(i) for i in range(self.case.count())],
            "cases",
        )
        group("分析结果", "result", [NAMES[k] for k in self.results], "results")
        self.refresh_tree_icons()

    def refresh_tree_icons(self):
        t = theme_tokens()
        for i in range(self.tree.topLevelItemCount()):
            parent = self.tree.topLevelItem(i)
            symbol = parent.data(0, Qt.UserRole + 1)
            key = "icon_accent" if symbol in ("board", "results") else "icon"
            parent.setIcon(0, icon(symbol, t[key]))

    def tree_click(self, item, col):
        if not (data := item.data(0, Qt.UserRole)):
            return
        k, i = data
        if k == "pcb":
            self.switch_board(i)
        if k == "ch":
            self.channel.setCurrentIndex(i)
            self.mode.setCurrentIndex(3)
            self.highlight()
        if k == "case":
            self.case.setCurrentIndex(i)
        if k == "shunt":
            self.mode.setCurrentIndex(0)
            self.select(self.canvas.byid[self.board["shunts"][i]["id"]], True)
        if k == "result":
            key = list(self.results)[i]
            self.mode.setCurrentIndex({"solve": 4, "optimize": 8, "compare": 9}[key])
            self.right.setCurrentIndex(2 if key == "solve" else 3)
            self.bottom.setCurrentIndex({"solve": 4, "optimize": 6, "compare": 7}[key])

    def switch_values(self, *_):
        if not self.board:
            return
        cv = self.canvas
        cv.ch = cv.excite = self.channel.currentIndex()
        cv.case = self.case.currentIndex()
        cv.rank = 0
        contact = self.contact.currentText()
        if contact != self.state.get("contact", "主接触"):
            self.state["contact"] = contact
            self.calculation_failure = ""
            self.mark_dirty()
        if self.canvas.selected and not self.pick:
            tab = self.right.currentIndex()
            self.select(self.canvas.selected)
            self.right.setCurrentIndex(tab)
        if self.process and self.job in NAMES and self.sender() is self.contact:
            self.cancel()
        if "solve" in self.results and contact != self.state.get(
            "solved_contact", "主接触"
        ):
            self.cancel()
            self.results.pop("solve")
            if self.session_path:
                self.state["save_copy_required"] = True
                self.update_save_status()
            self.state.get("times", {}).pop("solve", None)
            self.properties[0].clear()
            self.dirs.pop("solve")
            self.update_tree()
            self.note("接触假设已切换 · 请重算场量", "warn")
        if self.sender() is self.contact:
            self.refresh_preparation()
        self.show_values()
        if cv.mode == 3:
            self.highlight()
        cv.invalidate()

    def change_mode(self, i):
        cv = self.canvas
        last = cv.mode
        cv.mode = i
        cv.manual = None
        if i == 3 or last == 3:
            self.highlight()
        if (i == 9) != (last == 9):
            cv.fit()
        if self.board and i in (7, 8, 9, 10, 11):
            self.show_values()
            self.right.setCurrentIndex(3)
        cv.invalidate()

    def range_dialog(self):
        cv = self.canvas
        if not 4 <= cv.mode <= 6:
            self.note("选择电位、密度或误差贡献后调整色标", "warn")
            return
        text, ok = QInputDialog.getText(
            self,
            "色标范围",
            "下限, 上限   ·   留空自动",
            text=", ".join(map(str, cv.manual or [])),
        )
        if not ok:
            return
        try:
            import math

            if text.strip():
                a, b = map(float, text.replace("，", ",").split(","))
                if not (math.isfinite(a) and math.isfinite(b) and a < b):
                    raise ValueError
                if cv.mode == 6 and a != -b:
                    raise ValueError
                cv.manual = (a, b)
            else:
                cv.manual = None
            cv.invalidate()
        except ValueError:
            self.note("范围无效 · 贡献需以零为中心，例如 -1, 1", "err")

    def layer_check(self, *_):
        for i, v in enumerate(self.canvas.layers.values()):
            v[0] = self.layers.item(i).checkState() == Qt.Checked
        self.layer_label.setText(
            "  ".join("L" + str(k) for k, v in self.canvas.layers.items() if v[0])
            or "已隐藏"
        )
        self.canvas.invalidate()

    def layer_row(self, i):
        if i >= 0:
            self.opacity.blockSignals(True)
            self.opacity.setValue(list(self.canvas.layers.values())[i][2])
            self.opacity.blockSignals(False)

    def alpha(self, val):
        if self.layers.currentRow() >= 0:
            list(self.canvas.layers.values())[self.layers.currentRow()][2] = val
            self.canvas.invalidate()

    def color(self):
        i = self.layers.currentRow()
        if i < 0:
            return
        v = list(self.canvas.layers.values())[i]
        c = QColorDialog.getColor(QColor(v[1]), self)
        if c.isValid():
            v[1] = c.name()
            self.layers.item(i).setData(Qt.DecorationRole, c)
            self.canvas.update()

    def solo(self, only):
        for i in range(self.layers.count()):
            self.layers.item(i).setCheckState(
                Qt.Checked
                if not only or i == self.layers.currentRow()
                else Qt.Unchecked
            )

    def filter(self, w, text):
        for i in range(w.rowCount()):
            w.setRowHidden(i, text.casefold() not in w.item(i, 0).text().casefold())

    def first(self, w):
        for i in range(w.rowCount()):
            if not w.isRowHidden(i):
                w.selectRow(i)
                w.cellClicked.emit(i, 0)
                return

    def isolation(self, v):
        self.canvas.isolate = v
        self.canvas.update()

    def unfocus(self):
        self.canvas.nets = set()
        self.canvas.selected = None
        self.canvas.update()

    def network(self, i, j):
        b = self.board
        n = b["nets"][i]
        net = n["name"]
        self.canvas.nets = {net}
        rect = None
        for v, _, r in self.canvas.paths["islands"]:
            if v["net"] == net:
                rect = r if rect is None else rect.united(r)
        if rect is not None:
            self.canvas.fit(rect.adjusted(-1, -1, 1, 1))
        vias = [v for v in b["vias"] if v["net"] == net]
        comps = sorted(
            {p["ref"] for p in b["pads"] if p["net"] == net and p.get("ref")}
        )
        self.report(
            net,
            [
                ("物理铜岛", len(n["islands"])),
                ("导电区", len(n["regions"])),
                ("过孔", len(vias)),
            ],
            "器件\n" + ", ".join(comps) + "\n过孔\n" + "\n".join(v["id"] for v in vias),
            0,
        )
        self.right.setCurrentIndex(0)
        self.canvas.update()

    def region(self, i, j):
        r = self.regions[i][1]
        self.mode.setCurrentIndex(6)
        self.layers.setCurrentRow(list(self.canvas.layers).index(r["layer"]))
        self.solo(True)
        self.canvas.focus(r["center_mm"], 6)

    def diags(self, *_):
        if not self.board:
            return
        ds = self.state["diagnostics"]
        level = ["", "error", "warning", "info"][self.severity.currentIndex()]
        self.filtered = [d for d in ds if not level or d["level"] == level]
        self.info.setText(
            "    ".join(
                f"{sum(d['level'] == k for d in ds)} {n}"
                for k, n in [("error", "错误"), ("warning", "警告"), ("info", "信息")]
            )
        )
        fill(
            self.diag,
            ["级别", "代码", "源位置", "说明"],
            [
                [
                    v["level"],
                    v["code"],
                    str(v.get("source", {}).get("id", ""))[:32],
                    v["message"],
                ]
                for v in self.filtered
            ],
        )
        self.refresh_diagnostic_colors()

    def refresh_diagnostic_colors(self):
        t = theme_tokens()
        for i, v in enumerate(self.filtered):
            key = {"error": "err_text", "warning": "warn_text"}.get(v["level"], "text_muted")
            self.diag.item(i, 0).setForeground(QColor(t[key]))

    def locate_error(self, i, j):
        self.locate_diagnostic(self.filtered[i])

    def locate_diagnostic(self, v):
        if v.get("code") == "OPEN" and v.get("xy_mm"):
            self.mode.setCurrentIndex(0)
            self.canvas.nets = {v["net"]}
            self.canvas.focus(v["xy_mm"], 6)
            return
        src = v.get("source", {})
        key = src.get("id")
        if key:
            for obj in self.board["primitives"]:
                if (
                    obj["id"] == key
                    or obj.get("parent") == key
                    or obj.get("source", {}).get("id") == key
                ):
                    self.mode.setCurrentIndex(0)
                    self.select(self.canvas.byid.get(obj["id"], obj), True)
                    return
        if v.get("net"):
            for k, n in enumerate(self.board["nets"]):
                if n["name"] == v["net"]:
                    self.network(k, 0)
                    return
        self.report(
            v["code"],
            [("源文件", src.get("file")), ("行", src.get("line"))],
            v["message"],
            0,
        )
        self.right.setCurrentIndex(0)

    def fail(self, message):
        self.last_error = message or "任务失败，请查看日志"
        self.note("输入错误或计算阻断 · " + message[:80], "err")
        self.log.appendPlainText(message)
        if self.board:
            self.state["diagnostics"].insert(
                0, {"level": "error", "code": "TASK", "message": message, "source": {}}
            )
            self.severity.setCurrentIndex(0)
            self.diags()
            self.bottom.show()
            self.bottom.setCurrentIndex(0)
            self.locate_error(0, 0)
        else:
            self.coords.setText(message)

    def discard(self):
        self.calculation_failure = ""
        if self.session_path and self.dirs:
            self.state["save_copy_required"] = True
        self.results, self.dirs = {}, {}
        self.state["times"] = {}
        for k in ("solved_contact", "recommendation", "ui"):
            self.state.pop(k, None)
        self.canvas.diff = []
        self.canvas.nets.clear()
        self.canvas.selected = None
        self.properties[0].clear()
        self.mode.setCurrentIndex(0)
        self.canvas.invalidate()
        self.refresh()
        self.note("结果已失效 · 请重新计算", "warn")

    def configure(self, c, source, confirmed=True):
        if c.get("pcb") not in (self.board["uuid"], self.board["name"]):
            raise ValueError("工况文件与当前 PCB 不匹配")
        if confirmed:
            validate(self.board, c)
        self.cancel()
        had_results = bool(self.results)
        self.state.pop("stale", None)
        self.state.pop("result_review", None)
        self.state.pop("demo", None)
        self.state.update(
            config=c, source=source, confirmed=confirmed, contact="主接触"
        )
        self.discard()
        self.mark_dirty()
        self.right.setCurrentIndex(1)
        if self.readiness["status"] != "可继续计算":
            self.note("分析准备 · " + self.readiness["status"], self.readiness_level)
            self.bottom.show()
            self.bottom.setCurrentWidget(self.preparation)
        elif confirmed and not had_results:
            self.note("参数已确认 · 未计算")

    def edit(self):
        if self.editor:
            self.editor.deleteLater()
        self.pick = None
        self.editor = Editor(self, self.state["config"])
        self.editor.setWindowModality(Qt.WindowModal)
        self.editor.show()

    def end_pick(self):
        if self.pick:
            self.pick.show()
            self.pick.raise_()
            self.pick = None

    def import_cfg(self):
        path = QFileDialog.getOpenFileName(self, "已有工况", "", "工况 (*.json)")[0]
        if path:
            try:
                cfg = read(path)
                if cfg.get("schema") == "kelvinscope.recommended.1":
                    cfg = cfg["settings"]
                if not cfg.get("steps_mm") or "rho_ohm_m" not in cfg:
                    raise ValueError("缺少网格步长或材料电阻率")
                self.configure(cfg, "用户导入 · " + Path(path).name)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                AttributeError,
                RuntimeError,
                ArithmeticError,
            ) as e:
                self.fail(str(e))

    def evidence(self, key):
        path = QFileDialog.getOpenFileName(
            self, "同版凭据或双网表", "", "JSON (*.json)"
        )[0]
        if path:
            s = deepcopy(self.state)
            s[key] = path
            action = lambda: self.start("open", s)
            if self.ensure_can_leave(action, "重新载入工程证据"):
                action()

    def calculate(self, kind):
        if not self.board:
            return
        if self.state.get("changed"):
            self.fail("结果已失效，请重新打开工程")
            return
        if self.board["blocked"]:
            self.bottom.show()
            self.bottom.setCurrentWidget(self.preparation)
            self.note("计算阻断 · 先处理几何或连通诊断", "err")
            return
        c = self.state["config"]
        if not self.state.get("confirmed", "demo" in self.state):
            self.edit()
            return
        if kind != "solve" and c.get("engine") != "differential":
            self.fail(
                "优化与对比需要差分工况。请在配置中选择多层差分，或载入真实 PCB 示范 / 改线基准示例。"
            )
            return
        self.start(kind)

    def compare_dialog(self):
        if self.board["blocked"] or self.state.get("changed"):
            self.fail("当前工程已失效或阻断，请核对原版诊断")
            return
        s = deepcopy(self.state)
        dlg = QDialog(self)
        dlg.resize(670, 350)
        dlg.setWindowTitle("改板独立复算")
        form = QFormLayout(dlg)
        form.addRow("原版", QLabel(s["path"]))
        entries = {}
        for key, name in (
            ("after", "改板工程"),
            ("proof", "原版覆铜凭据"),
            ("after_proof", "改版覆铜凭据"),
            ("recommendation", "外部推荐文件"),
            ("map", "可选端口映射"),
            ("refine", "可选追加步长 mm"),
        ):
            row = QHBoxLayout()
            w = entries[key] = QLineEdit(str(s.get(key) or ""))
            row.addWidget(w)
            if key != "refine":

                def pick(w=w, key=key):
                    path = QFileDialog.getOpenFileName(
                        dlg,
                        "选择文件",
                        "",
                        "PCB (*.eprj3)" if key == "after" else "JSON (*.json)",
                    )[0]
                    if path:
                        w.setText(path)

                row.addWidget(button("浏览", pick))
            form.addRow(name, row)
        form.addRow(
            QLabel(
                "推荐留空使用本次优化。载入外部推荐时沿用该文件中的完整参数并独立复核。"
            )
        )
        form.addRow(button("检查输入并复算", dlg.accept))
        if not dlg.exec():
            return
        try:
            val = {k: w.text().strip() for k, w in entries.items()}
            if not val["after"]:
                raise ValueError("请选择改板入口")
            rec = val["recommendation"]
            if rec:
                cfg = read(rec)["settings"]
                if cfg["pcb"] not in (self.board["uuid"], self.board["name"]):
                    raise ValueError("推荐与当前 PCB 不匹配")
                validate(self.board, cfg)
                s.pop("demo", None)
                s.update(
                    config=cfg,
                    contact="主接触",
                    times={},
                    source="外部推荐 · 已独立复核",
                    confirmed=True,
                )
            elif "optimize" not in self.dirs:
                raise ValueError("请先运行优化或选择推荐文件")
            if val["proof"] != s.get("proof", ""):
                raise ValueError("原版凭据已变，请用工程菜单重新加载原版凭据并复核")
            s.update(val)
            self.start("compare", s)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            RuntimeError,
            ArithmeticError,
        ) as e:
            self.fail(str(e))

    def save(self):
        if not self.board or self.process:
            return False
        path = self.session_path
        if not path or copy_required(self.state):
            return self.save_as()
        return self.start("save", target=path)

    def save_as(self):
        if not self.board or self.process:
            return False
        new_only = copy_required(self.state)
        suggestion = self.session_path
        title = "另存为分析项目 · 包含私人 PCB 数据"
        if new_only:
            suffix = "新版" if self.state.get("migration_pending") else "副本"
            if self.state.get("changed") or self.state.get("stale"):
                suffix = "仅配置"
                title = "另存配置 · 旧结果已失效，保留在原文件中"
            else:
                title = "另存为新文件 · 保留原会话"
            if suggestion:
                p = Path(suggestion)
                suggestion = str(p.with_name(f"{p.stem}-{suffix}.kscope"))
        path = QFileDialog.getSaveFileName(
            self,
            title,
            suggestion,
            "KelvinScope (*.kscope)",
        )[0]
        if not path:
            return False
        if not path.lower().endswith(".kscope"):
            path += ".kscope"
        destination = Path(path).resolve()
        current = Path(self.session_path).resolve() if self.session_path else None
        if new_only and destination.exists():
            self.note("请使用新文件名，原会话和历史结果已保留", "warn")
            return False
        if destination.exists() and destination != current:
            answer = QMessageBox.question(
                self,
                "替换分析项目",
                f"目标文件已存在，是否替换？\n{destination}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return False
        return self.start("save", target=destination)

    def export(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("导出中心")
        layout = QVBoxLayout(dlg)
        layout.addWidget(
            label("可能包含私人 PCB、端口、材料及本机路径。分享前请核对。", "accent")
        )
        layout.addWidget(
            QLabel(
                "输出新目录   /   离线 HTML、完整 JSON、工况 CSV、PCB PNG\n已运行的优化及对比另含推荐坐标、两版计算文件和对比图。"
            )
        )
        layout.addWidget(button("选择保存目录并导出", dlg.accept))
        if dlg.exec():
            folder = QFileDialog.getExistingDirectory(self, "选择目标父目录")
            if folder:
                self.start(
                    "export",
                    target=Path(folder)
                    / datetime.now().strftime("KelvinScope-%Y%m%d-%H%M%S"),
                )
