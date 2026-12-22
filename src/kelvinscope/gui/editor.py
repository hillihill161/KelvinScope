"""端口和工况编辑器。只在确认后整体应用，避免中途污染当前解。"""

import math
import re
from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

ROLES = {
    "source": "入口",
    "sources": "加权入口",
    "sink": "出口",
    "shunt_in": "分流入口",
    "shunt_out": "分流出口",
    "positive": "分流正端",
    "sense_plus": "IN+ 取样",
    "sense_minus": "IN− 取样",
    "output": "OUT 输出",
    "adc": "ADC 接收",
}
ENGINES = ["多层差分 · FEM", "单层共享回流 · FVM", "单层电阻 · FVM", "多层电阻 · FEM"]


def mode(c):
    if c.get("engine") == "differential":
        return 0
    if "channels" in c:
        return 1
    if "stackup" in c or c.get("engine") == "fem":
        return 3
    return 2


def template(b, m=0):
    c = {"pcb": b["uuid"], "rho_ohm_m": 1.75e-8, "steps_mm": [0.5, 0.3, 0.2]}
    if m in (0, 3):
        c.update(
            engine="differential" if m == 0 else "fem",
            via_plating_um=20,
            stackup=[
                {
                    "layer": k,
                    "z_mm": round(i * 1.5 / max(1, len(b["stack"]) - 1), 4),
                    "thickness_um": 35,
                }
                for i, k in enumerate(b["stack"])
            ],
        )
    else:
        c.update(layer=next(iter(b["stack"]), 1), thickness_um=35)
    if m in (2, 3):
        c.update(source={}, sink={}, current_a=1, net="")
    else:
        c.update(channels=[], cases_a=[{}])
        if m == 1:
            c.update(net="", sink={})
        if m == 0:
            c.update(
                optimization={},
                origins={
                    "assumed": "铜厚、层距、镀层及电阻率为参考假设，方向与端口须确认"
                },
            )
    return c


def select_pad(b, p):
    if not p or not any(k in p for k in ("id", "pad", "ref")):
        return None
    found = [
        x
        for x in b["pads"]
        if all(
            x.get(k) == p[key]
            for k, key in (("id", "id"), ("num", "pad"), ("ref", "ref"), ("net", "net"))
            if key in p
        )
    ]
    return found[0] if len(found) == 1 else None


def label(p):
    return f"{p.get('ref') or 'PAD'}.{p['num']}   {p['net']}   ·   {p['id']}"


def numbers(text, cast=float):
    return [cast(x) for x in re.split(r"[,，\s]+", text.strip()) if x]


def join(x):
    return ", ".join(map(str, x or []))


def button(text, fn):
    w = QPushButton(text)
    w.clicked.connect(lambda: fn())
    return w


def table(cols, editable=False):
    w = QTableWidget(0, len(cols))
    w.setHorizontalHeaderLabels(cols)
    w.verticalHeader().setDefaultSectionSize(27)
    w.horizontalHeader().setStretchLastSection(True)
    w.setAlternatingRowColors(True)
    w.setSelectionMode(QAbstractItemView.SingleSelection)
    if not editable:
        w.setEditTriggers(QAbstractItemView.NoEditTriggers)
        w.verticalHeader().hide()
        w.setSelectionBehavior(QAbstractItemView.SelectRows)
    return w


def add(w, row):
    i = w.rowCount()
    w.insertRow(i)
    for j, v in enumerate(row):
        item = QTableWidgetItem("" if v is None else str(v))
        item.setToolTip(item.text())
        w.setItem(i, j, item)
    return i


def rows(w):
    for i in range(w.rowCount()):
        yield [
            w.item(i, j).text().strip() if w.item(i, j) else ""
            for j in range(w.columnCount())
        ]


def bar(layout, *widgets):
    row = QHBoxLayout()
    layout.addLayout(row)
    for w in widgets:
        if w:
            row.addWidget(w)
        else:
            row.addStretch()
    return row


def edits(panel, w, defaults):
    bar(
        panel,
        button("＋ 添加", lambda: add(w, defaults())),
        button("删除当前行", lambda: w.removeRow(w.currentRow())),
        None,
    )


def validate(b, c):
    """Apply the same schema checks to interactive and imported configurations."""
    import json

    try:
        json.dumps(c, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("参数中存在非有限数值或无效输入") from exc
    m = mode(c)
    if m == 0:
        from ..dc.pickup import options
        from ..dc.sampling import settings

        plain = dict(c)
        search = plain.pop("optimization", {})
        settings(plain)
        options(b, plain, search)
    elif m == 1:
        from ..dc.response import response_options

        response_options(c)
    elif m == 2:
        from ..dc.model import options

        options(c)
    else:
        from ..dc.stack import fem_options

        fem_options(c)


class Editor(QDialog):
    def __init__(self, host, cfg):
        super().__init__(host)
        self.host = host
        self.b = host.board
        self.setWindowTitle("工况与取样配置   /   " + self.b["name"])
        self.resize(860, 582)
        layout = QVBoxLayout(self)
        self.engine = QComboBox()
        self.engine.addItems(ENGINES)
        self.engine.setCurrentIndex(mode(cfg))
        bar(
            layout,
            QLabel("求解模型"),
            self.engine,
            None,
            QLabel("工程只读   ·   更换模型将新建配置草稿"),
        )
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.error = QLabel()
        self.error.setObjectName("editor_warning")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        ok = button("确认参数并应用", self.apply)
        ok.setObjectName("primary")
        bar(
            layout,
            QLabel("空白端口与方向须人工确认。长度 mm，电阻 Ω，电流 A。"),
            None,
            button("取消", self.reject),
            ok,
        )
        self.tabs.currentChanged.connect(self.rename)
        self.build(deepcopy(cfg))
        self.engine.activated.connect(
            lambda m: self.build(template(self.b, m)) if m != self.m else None
        )

    def page(self, name, help):
        p = QWidget()
        self.tabs.addTab(p, name)
        l = QVBoxLayout(p)
        note = QLabel(help)
        note.setWordWrap(True)
        l.addWidget(note)
        return l

    def build(self, c):
        while self.tabs.count():
            x = self.tabs.widget(0)
            self.tabs.removeTab(0)
            x.deleteLater()
        self.cfg = c
        self.m = m = mode(c)
        self.inputs = {}
        self.error.clear()
        p = self.page(
            "材料与网格",
            "层号来自工程。新建时铜厚 35 µm、孔壁 20 µm、等分层距与电阻率仅为参考假设。请用板厂数据确认。",
        )
        form = QFormLayout()
        p.addLayout(form)

        def field(title, key, v):
            w = QLineEdit(str(v) if v is not None else "")
            form.addRow(title, w)
            self.inputs[key] = w

        field("铜电阻率  Ω·m", "rho", c.get("rho_ohm_m"))
        field("网格步长  mm  ·  从粗到细", "steps", join(c.get("steps_mm")))
        if m == 0:
            field(
                "自适应顶点目标  ·  空白关闭",
                "adaptive",
                join(c.get("adaptive_vertices")),
            )
        if m != 0:
            field("导电网络", "net", c.get("net"))
            if m >= 2:
                field("测试电流  A", "current", c.get("current_a"))
        if m in (0, 3):
            field("孔壁镀铜  µm", "plating", c.get("via_plating_um"))
            field("孔壁电阻率  Ω·m  ·  空白同铜", "vrho", c.get("via_rho_ohm_m"))
            self.stack = w = table(["铜层号", "中心 z  / mm", "铜厚 / µm"], True)
            w.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            p.addWidget(w)
            for v in c.get("stackup", []):
                add(w, [v["layer"], v["z_mm"], v["thickness_um"]])
        else:
            field("层号", "layer", c.get("layer"))
            field("铜厚  µm", "thickness", c.get("thickness_um"))
        p.addStretch()
        self.orig = [x.get("name") for x in c.get("channels", [])]
        if m < 2:
            p = self.page(
                "采样通道",
                "双击编辑。方向 +1 表示从入口到出口，−1 翻转参考。极性 +1 表示 IN+ 在分流入口。按通道序号关联下一页端口。",
            )
            self.channels = w = table(
                ["名称", "阻值 Ω", "方向 ±1"]
                + (["极性 ±1", "固定端 plus / minus / 空白"] if not m else []),
                True,
            )
            p.addWidget(w)
            for x in c["channels"]:
                add(
                    w,
                    [x["name"], x["ohm"], x.get("direction")]
                    + (
                        [
                            x["polarity"],
                            join(
                                c.get("optimization", {})
                                .get("fixed", {})
                                .get(x["name"])
                            ),
                        ]
                        if not m
                        else []
                    ),
                )
            bar(
                p,
                button("＋ 新建通道", self.channel),
                button("从分流电阻候选添加", self.shunt) if not m else None,
                button("仅优化选中通道", self.only_channel) if not m else None,
                button("删除末路", self.remove),
            )
        p = self.page(
            "端口与接触",
            "选中一行后点选焊盘。出口共用时标为“公共”。分流接触区填 dx, dy, 宽, 高，留空表示整块有效焊盘。OUT 与 ADC 可一起留空。",
        )
        self.ports = w = table(
            ["通道序号", "角色", "实体焊盘  /  网络", "层", "权重", "接触区  mm"], True
        )
        for j, width in enumerate([80, 94, 270, 45, 160]):
            w.setColumnWidth(j, width)
        p.addWidget(w)
        if m:
            self.portrow(0, "sink", c.get("sink"))
        if m >= 2:
            self.portrow(0, "source", c.get("source"))
        for i, x in enumerate(c.get("channels", []), 1):
            self.portgroup(i, x)
        bar(
            p,
            button("选择焊盘…", self.pick),
            button("在画布点选", self.canvas_pick),
            button("清空端口", lambda: self.assign(None)),
            None,
            *(
                [button("加入口", self.source), button("删入口", self.del_source)]
                if not m
                else []
            ),
        )
        if m < 2:
            p = self.page(
                "测试工况",
                "按通道顺序输入有符号电流。删除不参与评价的工况后重新优化。零流只报告绝对误差。",
            )
            self.cases = w = table(self.orig, True)
            p.addWidget(w)
            for x in c["cases_a"]:
                add(w, [x.get(n) for n in self.orig])
            edits(p, w, lambda: [""] * self.channels.rowCount())

        if m == 0:
            o = c.get("optimization", {})
            p = self.page(
                "优化",
                "作用于全部已列通道。可在通道页固定单侧，在下页限定搜索多边形。只验证局部试引，完整布线与 DRC 待确认。",
            )
            form = QFormLayout()
            p.addLayout(form)
            self.search = QComboBox()
            self.search.addItems(["copper", "pad_edge", "both"])
            self.search.setCurrentText(o.get("mode", "copper"))
            form.addRow("搜索域  ·  铜面 / 焊盘边 / 两者", self.search)
            self.opt = [
                ("半径", "radius_mm", 3),
                ("最大移动", "max_move_mm", ""),
                ("候选步长", "step_mm", 0.25),
                ("细分倍数", "refine", 4),
                ("线宽", "width_mm", 0.15),
                ("间距", "clearance_mm", 0.15),
                ("退让", "margin_mm", 0.05),
                ("扰动", "offset_mm", 0.05),
                ("试引长", "escape_mm", 0.35),
                ("候选数量", "top", 5),
                ("最低改善 mA", "min_improvement_ma", 0),
            ]
            for title, k, v in self.opt:
                field(title, k, o.get(k, v))
            field("允许层号  ·  留空全部", "layers", join(o.get("layers")))
            p = self.page(
                "范围",
                "区域类型填 allow 或 exclude。通道、层号或侧别留空表示不限。绝对坐标以空格分点，例如 1,1 4,1 4,3 1,3。",
            )
            self.areas = w = table(
                ["类型", "通道名", "层号", "plus / minus", "多边形 mm"], True
            )
            p.addWidget(w)
            for k in ("allow", "exclude"):
                for a in o.get(k, []):
                    add(
                        w,
                        [
                            k,
                            a.get("channel"),
                            a.get("layer"),
                            a.get("side"),
                            " ".join(",".join(map(str, v)) for v in a["polygon_mm"]),
                        ],
                    )
            edits(p, w, lambda: ["allow", "", "", "", ""])
            p = self.page(
                "接触对照",
                "可添加接触假设供稳健性评价。端子填 shunt_in 或 shunt_out。主接触从端口页读取。",
            )
            self.contacts = w = table(
                ["组名", "通道名", "端子", "dx, dy, 宽, 高  mm"], True
            )
            p.addWidget(w)
            for k, g in o.get("contacts", {}).items():
                for n, ports in g.items():
                    for role, r in ports.items():
                        add(w, [k, n, role, join(r)])
            edits(p, w, lambda: ["", "", "shunt_in", ""])
        if m < 2 and not self.orig:
            self.channel()

    def rename(self, *a):
        if self.m < 2 and hasattr(self, "cases") and self.tabs.currentIndex() == 3:
            self.cases.setHorizontalHeaderLabels(
                [r[0] or f"通道 {i + 1}" for i, r in enumerate(rows(self.channels))]
            )

    def channel(self, shunt=None):
        i = self.channels.rowCount() + 1
        add(
            self.channels,
            [f"CH{i}", shunt["resistance_ohm"] if shunt else "", ""]
            + (["", ""] if not self.m else []),
        )
        self.cases.setColumnCount(i)
        self.portgroup(i, {})
        if shunt:
            for role, pin in zip(("shunt_in", "shunt_out"), shunt["pins"]):
                self.assign(
                    select_pad(self.b, pin),
                    self.ports.rowCount() - (6 if role == "shunt_in" else 5),
                )
            self.error.setText(
                "候选两端按引脚顺序填入。请确认入口、出口、方向、取样端和极性后再应用。"
            )

    def shunt(self):
        options = {
            f"{s['ref']}   {s['resistance_ohm']} Ω": s
            for s in self.b["shunts"]
            if len(s["pins"]) == 2
        }
        if not options:
            self.error.setText("无两端候选，请手工新建通道")
            return
        name, ok = QInputDialog.getItem(
            self, "分流电阻", "候选 · 待确认", list(options), 0, False
        )
        if ok:
            if self.channels.rowCount() == 1 and not self.channels.item(0, 1).text():
                self.remove()
            self.channel(options[name])

    def only_channel(self):
        """其他支路仍参与电气求解，但两端都保持原位置。"""
        selected = self.channels.currentRow()
        if selected < 0:
            self.error.setText("请先选择要优化的通道行")
            return
        for row in range(self.channels.rowCount()):
            if row != selected:
                self.channels.item(row, 4).setText("plus, minus")
            elif set(numbers(self.channels.item(row, 4).text(), str)) == {
                "plus",
                "minus",
            }:
                self.channels.item(row, 4).setText("")
        self.error.setText("其他通道已固定双端，仍参与求解。清空固定端可重新加入搜索。")

    def remove(self):
        n = self.channels.rowCount()
        if not n:
            return
        self.channels.removeRow(n - 1)
        self.cases.setColumnCount(n - 1)
        for i in reversed(range(self.ports.rowCount())):
            if self.ports.item(i, 0).data(Qt.UserRole) == n:
                self.ports.removeRow(i)

    def portgroup(self, i, x):
        if not self.m:
            for p in x.get("sources", [{}]):
                self.portrow(i, "sources", p)
        for role in (
            ["source", "positive", "sense_plus", "sense_minus"]
            if self.m
            else [
                "sink",
                "shunt_in",
                "shunt_out",
                "sense_plus",
                "sense_minus",
                "output",
                "adc",
            ]
        ):
            self.portrow(i, role, x.get(role))

    def portrow(self, n, role, p):
        p = p or {}
        w = self.ports
        actual = select_pad(self.b, p)
        i = add(
            w,
            [
                n or "公共",
                ROLES[role],
                label(actual) if actual else ("已载入 · " + str(p) if p else "待选择"),
                p.get("layer"),
                p.get("weight", 1 if role == "sources" else ""),
                join(p.get("contact_mm")),
            ],
        )
        for j, d in enumerate((n, role, p)):
            item = w.item(i, j)
            item.setData(Qt.UserRole, d)
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)

    def source(self):
        w = self.ports
        if w.currentRow() >= 0:
            self.portrow(w.item(w.currentRow(), 0).data(Qt.UserRole), "sources", {})

    def del_source(self):
        w = self.ports
        if (
            w.currentRow() >= 0
            and w.item(w.currentRow(), 1).data(Qt.UserRole) == "sources"
        ):
            w.removeRow(w.currentRow())

    def assign(self, p, i=None):
        w = self.ports
        i = w.currentRow() if i is None else i
        if i < 0:
            return
        item = w.item(i, 2)
        item.setText(label(p) if p else "待选择")
        item.setToolTip(item.text())
        spec = {}
        if p:
            spec = {"id": p["id"], "pad": p["num"]}
            if p.get("ref"):
                spec["ref"] = p["ref"]
            role = w.item(i, 1).data(Qt.UserRole)
            if not self.m or role == "positive":
                spec["net"] = p["net"]
            if self.m and role in ("source", "sink"):
                self.inputs["net"].setText(p["net"])
            w.item(i, 3).setText(str(p["layers"][0]))
        item.setData(Qt.UserRole, spec)

    def pick(self):
        if self.ports.currentRow() < 0:
            return
        choices = {label(p): p for p in self.b["pads"] if p["layers"]}
        text, ok = QInputDialog.getItem(
            self, "实体焊盘", "选择或输入位号过滤", sorted(choices), 0, True
        )
        if ok and text in choices:
            self.assign(choices[text])

    def canvas_pick(self):
        if self.ports.currentRow() < 0:
            return
        self.hide()
        self.host.pick = self
        self.host.mode.setCurrentIndex(0)
        self.host.note("请单击画布焊盘，Esc 返回配置")

    def collect(self):
        c = deepcopy(self.cfg)

        def text(k):
            return self.inputs[k].text().strip()

        c.update(rho_ohm_m=float(text("rho")), steps_mm=numbers(text("steps")))
        if self.m:
            c["net"] = text("net")
            if self.m >= 2:
                c["current_a"] = float(text("current"))
        if self.m in (0, 3):
            for key, k in (("via_plating_um", "plating"), ("via_rho_ohm_m", "vrho")):
                c.pop(key, None)
                if text(k):
                    c[key] = float(text(k))
            c["stackup"] = [
                {"layer": int(k), "z_mm": float(z), "thickness_um": float(t)}
                for k, z, t in rows(self.stack)
            ]
        else:
            c.update(layer=int(text("layer")), thickness_um=float(text("thickness")))
        fixed = {}
        if self.m < 2:
            c["channels"] = []
            for n, r, d, *extra in rows(self.channels):
                if not d or not r or (not self.m and not extra[0]):
                    raise ValueError(f"{n} · 请指定阻值、方向和适用的极性")
                ch = {"name": n, "ohm": float(r), "direction": int(d)}
                if not self.m:
                    ch.update(polarity=int(extra[0]), sources=[])
                    if extra[1]:
                        fixed[n] = numbers(extra[1], str)
                c["channels"].append(ch)
            names = [x["name"] for x in c["channels"]]
            c["cases_a"] = []
            for i, r in enumerate(rows(self.cases), 1):
                if any(not val for val in r):
                    raise ValueError(f"测试工况第 {i} 行 · 请填写每路电流")
                c["cases_a"].append(dict(zip(names, map(float, r), strict=True)))
        for i, (_, _, _, layer, weight, rect) in enumerate(rows(self.ports)):
            n, role, p = [self.ports.item(i, j).data(Qt.UserRole) for j in range(3)]
            target = c if n == 0 else c["channels"][n - 1]
            if not p:
                if role in ("output", "adc"):
                    continue
                raise ValueError(f"端口第 {i + 1} 行 · {ROLES[role]} 待选择")
            if self.m in (0, 3):
                if not layer:
                    raise ValueError(f"端口第 {i + 1} 行 · 请选择铜层")
                p["layer"] = int(layer)
            if role == "sources":
                target[role].append(dict(p, weight=float(weight)))
            else:
                p.pop("contact_mm", None)
                if rect:
                    p["contact_mm"] = numbers(rect)
                target[role] = p
        if not self.m:
            for new, old in zip(c["channels"], self.cfg.get("channels", [])):
                if "evidence" in old and all(old.get(k) == new.get(k) for k in ROLES):
                    new["evidence"] = old["evidence"]
            c.pop("adaptive_vertices", None)
            if text("adaptive"):
                c["adaptive_vertices"] = numbers(text("adaptive"), int)
            o = c.setdefault("optimization", {})
            o.update(
                mode=self.search.currentText(),
                fixed=fixed,
                allow=[],
                exclude=[],
                contacts={},
                layers=numbers(text("layers"), int) or None,
            )
            if c["cases_a"] != self.cfg["cases_a"]:
                o.pop("case_labels", None)
            for _, k, _ in self.opt:
                o[k] = (
                    (int if k in ("top", "refine") else float)(text(k))
                    if text(k)
                    else None
                )
            for kind, n, layer, side, polygon in rows(self.areas):
                if kind not in ("allow", "exclude"):
                    raise ValueError("区域类型填 allow 或 exclude")
                a = {"polygon_mm": [numbers(q) for q in polygon.split()]}
                if layer:
                    a["layer"] = int(layer)
                if n:
                    a["channel"] = n
                if side:
                    a["side"] = side
                o[kind].append(a)
            for g, n, r, v in rows(self.contacts):
                o["contacts"].setdefault(g, {}).setdefault(n, {})[r] = numbers(v)
        if not math.isfinite(c["rho_ohm_m"]) or c["rho_ohm_m"] <= 0:
            raise ValueError("材料页 · 铜电阻率必须是正数")
        if not c["steps_mm"] or any(
            x <= 0 or not math.isfinite(x) for x in c["steps_mm"]
        ):
            raise ValueError("网格步长须为正数")
        return c

    def apply(self):
        try:
            c = self.collect()
            self.host.configure(c, "用户确认 · 材料与接触按模型假设")
        except (ValueError, TypeError, KeyError, ArithmeticError) as e:
            self.error.setText("输入错误 · " + str(e))
            return
        self.accept()
