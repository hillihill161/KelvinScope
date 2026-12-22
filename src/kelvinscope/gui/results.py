"""视图模型。零流百分比、未知量和未运行状态分开处理。"""

from html import escape
from string import Template

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtWidgets import QHeaderView

from ..source_display import (
    display_items,
    format_source_value,
    source_details,
    source_label,
    source_preview,
)
from .editor import ENGINES, ROLES, add, mode, select_pad
from .style import theme_tokens

_REPORT_CSS = Template("""
h3 { color:$accent_ink; margin:4px 0 9px; }
.muted { color:$text_muted; }
.field { color:$text; margin:0 0 10px; }
.screen {
    border:1px solid $readout_border;
    border-collapse:collapse; margin-bottom:10px;
}
.display { background-color:$readout_bg; }
.label { color:$readout_label; margin:0; }
.number, .value { font-family:Consolas, 'Cascadia Mono', monospace; }
.number { color:$readout_value; font-size:23px; font-weight:bold; margin:3px 0 0; }
.grid { border-collapse:collapse; }
.key, .value { border:1px solid $border; }
.key { color:$text_muted; background-color:$surface_alt; }
.value { color:$text; font-size:13px; }
""")


def _set_report(widget, body):
    # 只保留已转义的无配色正文，换主题时无需重新选择对象或运行分析。
    widget.setProperty("reportBody", body)
    widget.document().setDefaultStyleSheet(_REPORT_CSS.substitute(theme_tokens()))
    widget.setHtml(body)


def _reading_values(reading, actual_a):
    err = reading.get("error_ma")
    if err in (None, ""):
        amps = reading.get("error_a")
        err = None if amps in (None, "") else amps * 1000
    pct = reading.get("relative_error_pct")
    if pct in (None, ""):
        ratio = reading.get("relative_error")
        pct = None if ratio in (None, "") else ratio * 100
    readout = None
    if actual_a == 0:
        pct = None
        if err is not None:
            readout = ("零流绝对误差", f"{err:+.6g} mA")
    elif pct is not None:
        readout = ("相对误差", f"{pct:+.6g}%")
    return err, pct, readout


def num(x, k=1):
    return "—" if x is None else f"{x * k:.6g}"


def xy(p):
    return " / ".join(f"{v:.4f}" for v in p)


def txt(x):
    return escape(str(x)) if x not in (None, "") else "—"


def candidate_row(k, q):
    return [
        k + 1,
        q.get("reliability_label", "旧结果 · 请复算"),
        num(q["robust_ma"]),
        num(q["improvement_ma"]),
        num(q["mesh_ma"]),
        num(q.get("margin_ma")),
        num(q["total_move_mm"]),
        xy(q["plus"]["xy_mm"]),
        xy(q["minus"]["xy_mm"]),
        num(q["sensitivity_ma"]),
        num(q.get("grid_to_improvement_ratio")),
        q.get("pair_id", "—"),
    ]


def fill(table, cols, values):
    table.setUpdatesEnabled(False)
    table.clear()
    table.setRowCount(0)
    table.setColumnCount(len(cols))
    table.setHorizontalHeaderLabels(cols)
    for row in values:
        add(table, row)
    table.resizeColumnsToContents()
    for i in range(len(cols)):
        table.setColumnWidth(i, max(85, min(410, table.columnWidth(i) + 14)))
    table.setUpdatesEnabled(True)


class Results:
    def show_source(self, item):
        title = " · ".join(filter(None, (item.get("channel"), item["label"])))
        fields = []
        for key, value in source_details(item):
            content = txt(value).replace("\n", "<br>")
            fields.append(
                f'<p class="muted" style="margin-bottom:2px">{txt(key)}</p>'
                f'<p class="field">{content}</p>'
            )
        _set_report(self.properties[0], f"<h3>{txt(title)}</h3>" + "".join(fields))
        self.right.show()
        self.right.setCurrentIndex(0)

    def report(self, title, rows, desc="", page=2, *, readout=None):
        body = [f"<h3>{txt(title)}</h3>"]
        if readout is not None:
            label, value = readout
            body.append(
                '<table class="screen" width="100%" cellspacing="0" cellpadding="9">'
                '<tr><td class="display">'
                f'<p class="label">{txt(label)}</p>'
                f'<p class="number" align="right">{txt(value)}</p>'
                '</td></tr></table>'
            )
        if rows:
            body.append('<table class="grid" width="100%" cellspacing="0" cellpadding="5">')
            body.extend(
                f'<tr><td class="key" width="46%">{txt(k)}</td>'
                f'<td class="value" align="right">{txt(v)}</td></tr>'
                for k, v in rows
            )
            body.append("</table>")
        if desc:
            body.append('<p class="muted">' + txt(desc).replace("\n", "<br>") + "</p>")
        _set_report(self.properties[page], "".join(body))

    def refresh_report_colors(self):
        for widget in self.properties:
            body = widget.property("reportBody")
            if not body or widget.document().isEmpty():
                continue
            cursor = widget.textCursor()
            anchor, position = cursor.anchor(), cursor.position()
            scroll = widget.verticalScrollBar().value()
            _set_report(widget, body)
            cursor.setPosition(anchor)
            cursor.setPosition(position, QTextCursor.KeepAnchor)
            widget.setTextCursor(cursor)
            widget.verticalScrollBar().setValue(scroll)

    def refresh_table_colors(self):
        t = theme_tokens()
        if self.matrix.rowCount():
            matrix = self.results["solve"]["levels"][-1]["matrix"]
            for i, row in enumerate(matrix):
                for j, value in enumerate(row):
                    key = "accent" if i == j else "status_err" if value > 0 else "border_strong"
                    color = QColor(t[key])
                    color.setAlpha(40 if i == j else int(min(110, 22 + abs(value) * 3000)))
                    self.matrix.item(i, j + 1).setBackground(color)
        if self.ranks.rowCount():
            channel = self.results["optimize"]["channels"][self.canvas.ch]
            for i, q in enumerate(channel["top"]):
                state = q.get("reliability_status")
                if state and state != "reliable":
                    item = self.ranks.item(i, 1)
                    level = "warn" if q["reliable"] else "err"
                    item.setBackground(QColor(t[level + "_bg"]))
                    item.setForeground(QColor(t[level + "_text"]))
                    item.setToolTip(q["reliability_label"] + " · " + channel["reason"])

    def vias(self):
        if not (v := self.results.get("solve")):
            return []
        l = v["levels"][-1]
        a = l.get("barrels", [])
        if l.get("cases"):
            vs = l["cases"][self.canvas.case].get("via", [])
            return [b | i for b, i in zip(a, vs)]
        return a

    def show_values(self):
        cv = self.canvas
        i, j = cv.ch, cv.case
        cfg = self.state["config"]
        channels = cfg.get("channels", [])
        ch = channels[i] if channels else cfg
        title = ch.get("name", "单路")
        info = [
            ("模型", ENGINES[mode(cfg)]),
            ("来源", self.state.get("source")),
        ]
        for item in display_items(self.state.get("source_summary")):
            if item.get("channel", title) != title or not item.get("applicable", True):
                continue
            info.append((item["label"], source_preview(item) + " · " + source_label(item)))
        self.report(
            title + " · 工况参数",
            info,
            "在下方“分析准备”点选参数，查看原始值、来源对象和转换依据。"
            "\n请核对方向、材料与接触假设。",
            1,
        )
        for t in (self.matrix, self.mesh, self.contrib, self.ranks, self.compare_table):
            t.setRowCount(0)
        self.regions = []
        self.report("未计算", [], "在工况页确认分流端、取样端及材料后，点击分析。")
        self.report("尚无推荐", [], "使用多层差分工况执行优化。", 3)
        if v := self.results.get("solve"):
            last = v["levels"][-1]
            status = {
                "stable": "有条件通过 · 网格稳定",
                "verified": "已通过验证 · 解析参考",
                "review": "需要复核 · 网格或参考超差",
            }.get(v["status"], v["status"])
            fill(
                self.mesh,
                [
                    "步长 mm",
                    "顶点",
                    "节点",
                    "单元",
                    "相邻变化 %",
                    "跨档 %",
                    "KCL A/A",
                    "功率相对差",
                ],
                [
                    [
                        num(x["step_mm"]),
                        x.get("vertices", "—"),
                        x["nodes"],
                        x["cells"],
                        num(x.get("relative_change"), 100),
                        num(x.get("span_change"), 100),
                        num(x["max_kcl_per_a"]),
                        num(x["power_relative_error"]),
                    ]
                    for x in v["levels"]
                ],
            )
            desc = status
            if "matrix" in last:
                names = v["order"]
                matrix = last["matrix"]
                fill(
                    self.matrix,
                    ["读数 ↓   激励 →"]
                    + [n + "  ·  对角 A/A，交叉 mA/A" for n in names],
                    [
                        [n]
                        + [
                            f"{z if k == m else z * 1000:+.7g}"
                            for m, z in enumerate(matrix[k])
                        ]
                        for k, n in enumerate(names)
                    ],
                )
                self.matrix.horizontalHeader().setSectionResizeMode(
                    QHeaderView.Stretch if len(names) <= 4 else QHeaderView.Interactive
                )
                self.matrix.setSelectionBehavior(
                    self.matrix.SelectionBehavior.SelectItems
                )
                for k, row in enumerate(matrix):
                    self.matrix.setRowHeight(k, 36)
                    for m in range(len(row)):
                        self.matrix.item(k, m + 1).setTextAlignment(Qt.AlignCenter)
                case = last["cases"][j]
                reading = case["readings"][i]
                err, pct, readout = _reading_values(reading, reading["actual_a"])
                power = case["checks"]
                loss = power.get(
                    "copper_power_w",
                    sum(power.get("layer_w", {}).values()) + power.get("barrel_w", 0),
                )
                details = [
                    ("实际输入 A", num(reading["actual_a"])),
                    (
                        "理想电压 mV",
                        num(reading.get("ideal_raw_v", reading.get("shunt_v")), 1000),
                    ),
                    ("取样电压 mV", num(reading["measured_v"], 1000)),
                    ("等效读数 A", num(reading["indicated_a"])),
                    ("有符号误差 mA", num(err)),
                    ("绝对误差 mA", num(abs(err) if err is not None else None)),
                    ("相对误差 %", num(pct)),
                    ("增益偏差 %", num(matrix[i][i] - 1, 100)),
                    ("主要附加项", reading.get("dominant")),
                    ("铜损 mW", num(loss, 1000)),
                ]
                for k, n in enumerate(names):
                    if k != i:
                        details.append((f"{n} → {title} mA/A", num(matrix[i][k], 1000)))
                if a := last.get("attribution"):

                    def signed(row):
                        return sum(
                            x * y for x, y in zip(row[i], case["actual_a"], strict=True)
                        )

                    self.regions = sorted(
                        [(signed(r["matrix_ma_per_a"]), r) for r in a["regions"]],
                        key=lambda x: -abs(x[0]),
                    )
                    fill(
                        self.contrib,
                        [
                            "有符号贡献 mA",
                            "层",
                            "网络",
                            "铜岛",
                            "区域中心 X / Y mm",
                            "单元数",
                        ],
                        [
                            [
                                num(vv),
                                r["layer"],
                                r["net"],
                                r["island"],
                                xy(r["center_mm"]),
                                r["cells"],
                            ]
                            for vv, r in self.regions
                        ],
                    )
                    desc += "\n有符号贡献 mA\n" + "   ".join(
                        n + " " + num(signed(a[k + "_ma_per_a"]))
                        for k, n in (
                            ("copper", "铜面"),
                            ("barrel", "孔段"),
                            ("shunt", "分流"),
                            ("total", "合计"),
                        )
                    )
            else:
                # 单路的 relative_error 是电阻解析偏差，不能当作采样误差。
                readout = None
                details = [
                    ("输入 A", cfg.get("current_a")),
                    ("等效电阻 mΩ", num(last["r_ohm"], 1000)),
                    ("端口压降 mV", num(last["drop_v"], 1000)),
                    ("铜损 mW", num(last.get("copper_power_w"), 1000)),
                    ("解析偏差 %", num(last.get("relative_error"), 100)),
                ]
                if r := last.get("sampling"):
                    err, _, readout = _reading_values(r, cfg.get("current_a"))
                    details.extend(
                        [
                            ("等效读数 A", num(r.get("indicated_a"))),
                            ("误差 mA", num(err)),
                        ]
                    )
                elif last.get("r_ohm") is not None:
                    readout = ("铜路电阻", num(last["r_ohm"], 1000) + " mΩ")
            details.extend(
                [
                    ("节点 KCL A/A", num(last["max_kcl_per_a"])),
                    ("功率相对差", num(last["power_relative_error"])),
                    ("网格变化 %", num(last.get("relative_change"), 100)),
                ]
            )
            self.report(
                title + " · 直流结果",
                details,
                desc
                + "\n"
                + self.state.get("solved_contact", "主接触")
                + " · 仅限离散模型",
                readout=readout,
            )
        if v := self.results.get("optimize"):
            a = v["channels"][i]
            fill(
                self.ranks,
                [
                    "排名",
                    "可靠性状态",
                    "最坏 mA",
                    "预测改善 mA",
                    "网格波动 mA",
                    "接触/偏移余量 mA",
                    "总移动 mm",
                    "正端 X / Y mm",
                    "负端 X / Y mm",
                    "扰动 mA",
                    "波动 / 收益",
                    "点对 ID",
                ],
                [
                    candidate_row(k, q)
                    for k, q in enumerate(a["top"])
                ],
            )
            g = max(0, self.contact.currentIndex())
            details = [
                ("原最坏 mA", num(a["baseline_ma"])),
                ("可靠 / 总数", f"{a['reliable_pairs']} / {a['pairs']}"),
            ]
            if grid := a.get("grid_stability"):
                levels = grid["groups"][g]
                details.extend([
                    ("首选判定", grid["label"]),
                    ("末两档顶点", f"{levels['coarse']['vertices']} → {levels['fine']['vertices']}"),
                    ("粗档 Top-5 ID", " → ".join(map(str, grid["coarse_top_k"])) or "—"),
                    ("细档 Top-5 ID", " → ".join(map(str, grid["fine_top_k"])) or "—"),
                    ("首名 / 顺序变化", " / ".join("是" if grid[k] else "否" for k in ("top1_changed", "order_changed")) if grid["fine_top_k"] else "—"),
                ])
                for key, target in (("baseline", "基准"), ("best", "首选")):
                    if change := grid["target_changes"][key]:
                        details.extend([
                            (target + " Δ取样 µV", num(change["sampling_potential_delta_v"], 1e6)),
                            (target + " Δ对角 A/A", num(change["response_diagonal_max_delta_a_per_a"])),
                            (target + " Δ交叉 mA/A", num(change["response_coupling_max_delta_ma_per_a"])),
                            (target + " Δ最坏误差 mA", num(change["worst_case_error_delta_ma"])),
                        ])
            if a["top"]:
                q = a["top"][cv.rank]
                details.extend([
                    ("所选点对", q.get("reliability_label", "旧结果 · 请复算")),
                    ("预测改善 mA", num(q["improvement_ma"])),
                    ("网格波动 mA", num(q["mesh_ma"])),
                    ("接触/偏移余量 mA", num(q.get("margin_ma"))),
                ])
                self.ranks.selectRow(cv.rank)
                metrics = q["metrics"]
                if g < len(metrics):
                    details.extend(
                        [
                            (
                                "原读数 A",
                                num(a["baseline"][g]["cases"][j]["indicated_a"]),
                            ),
                            ("候选读数 A", num(metrics[g]["cases"][j]["indicated_a"])),
                            (
                                "读数变化 mA",
                                num(
                                    metrics[g]["cases"][j]["indicated_a"]
                                    - a["baseline"][g]["cases"][j]["indicated_a"],
                                    1000,
                                ),
                            ),
                            ("本工况误差 mA", num(metrics[g]["cases"][j]["error_ma"])),
                            ("候选最坏 mA", num(q["robust_ma"])),
                            ("预计改善 %", num(q["improvement_pct"])),
                            (
                                "接触组最坏范围",
                                " – ".join(
                                    num(x)
                                    for x in [
                                        min(r["worst_ma"] for r in metrics),
                                        max(r["worst_ma"] for r in metrics),
                                    ]
                                ),
                            ),
                        ]
                    )
            reasons = "\n".join(
                "、".join(f"{k} {v}" for k, v in s["counts"].items())
                for s in a["sides"]
            )
            self.report(
                a["action"],
                details,
                a["reason"]
                + "\n"
                + reasons
                + "\nTop-5 按全部可行点对排序。Δ 为各接触组末两档变化绝对值的最大值。"
                + "\n局部试引，未完成实际布线或完整 DRC。",
                3,
            )
        if v := self.results.get("compare"):
            self.compared = [
                r
                for r in v["rows"]
                if r["channel"] == title
                and r["group"] == self.contact.currentIndex() + 1
            ]
            fields = [
                "E0_ma",
                "Ep_ma",
                "Er_ma",
                "predicted_gain_ma",
                "actual_gain_ma",
                "actual_gain_pct",
                "gap_ma",
            ]
            fill(
                self.compare_table,
                [
                    "工况",
                    "通道",
                    "E0 mA",
                    "Ep mA",
                    "Er mA",
                    "预测改善 mA",
                    "复算改善 mA",
                    "改善 %",
                    "Er−Ep mA",
                    "结论",
                    "预测用途",
                ],
                [
                    [
                        r["label"],
                        title,
                        *[num(r.get(k)) for k in fields],
                        r["verdict"],
                        r["prediction_scope"],
                    ]
                    for r in self.compared
                ],
            )
            if self.compared:
                self.compare_table.selectRow(j)
                r = self.compared[j]
                if cv.mode in (9, 10, 11):
                    self.report(
                        title + " · " + r["verdict"],
                        [
                            (n, num(r.get(k)))
                            for n, k in zip(
                                (
                                    "原始 E0 mA",
                                    "预测 Ep mA",
                                    "复算 Er mA",
                                    "预测改善 mA",
                                    "复算改善 mA",
                                    "复算改善 %",
                                    "Er−Ep mA",
                                ),
                                fields,
                            )
                        ],
                        ("网格稳定" if v["stable"] else "需要复核")
                        + " · "
                        + r["prediction_scope"]
                        + "\n"
                        + format_source_value(v["track_counts"])
                        + "\n"
                        + format_source_value(v["review"] or "改板独立复算，未做实板验证。"),
                        3,
                    )
        self.refresh_table_colors()

    def focus_pair(self, pts):
        if not pts:
            return
        xs, ys = zip(*pts)
        self.canvas.fit(
            QRectF(
                min(xs) - 1.1,
                min(ys) - 1.1,
                max(xs) - min(xs) + 2.2,
                max(ys) - min(ys) + 2.2,
            )
        )

    def candidate(self, row, *_):
        cv = self.canvas
        cv.rank = row
        self.mode.setCurrentIndex(8)
        a = self.results["optimize"]["channels"][cv.ch]
        q = a["top"][row]
        self.focus_pair(
            [s["original"]["xy_mm"] for s in a["sides"] if s["original"].get("xy_mm")]
            + [q[k]["xy_mm"] for k in ("plus", "minus")]
        )
        self.right.setCurrentIndex(3)
        self.show_values()

    def matrix_pick(self, i, j):
        if j == 0:
            return
        self.channel.setCurrentIndex(i)
        self.canvas.excite = j - 1
        self.mode.setCurrentIndex(3)
        self.highlight()
        self.note(
            "激励 "
            + self.channel.itemText(j - 1)
            + " → 读数 "
            + self.channel.itemText(i)
        )

    def highlight(self):
        cv = self.canvas
        c = self.state["config"].get("channels")
        cv.nets = set()
        if c and cv.mode == 3:
            for i in (cv.ch, cv.excite):
                for role in ROLES:
                    obj = c[i].get(role)
                    for spec in obj if isinstance(obj, list) else [obj]:
                        if p := select_pad(self.board, spec):
                            cv.nets.add(p["net"])
        cv.update()

    def select(self, obj, locate=False):
        if self.pick:
            if "num" in obj:
                self.pick.assign(obj)
                self.end_pick()
            return
        cv = self.canvas
        cv.selected = obj
        cv.update()
        info = []
        details = ""
        if "ref" in obj and "num" not in obj:
            info = [
                ("位号", obj["ref"]),
                ("型号", obj.get("part")),
                ("封装", obj.get("footprint")),
                ("阻值 Ω", obj.get("resistance_ohm")),
            ]
            details = "引脚   /   网络\n" + "\n".join(
                str(p["num"]) + "     " + p["net"]
                for p in self.board["pads"]
                if p["component"] == obj["id"]
            )
        if "num" in obj:
            info += [("焊盘", obj["num"])]
            for v, _, r in cv.paths["primitives"]:
                if v["id"] == obj["id"]:
                    info.append(("XY 包围框 mm", f"{r.width():.4f} × {r.height():.4f}"))
            roles = []
            volts = None
            for i, x in enumerate(self.state["config"].get("channels", [])):
                for key, role in ROLES.items():
                    value = x.get(key)
                    for spec in value if isinstance(value, list) else [value]:
                        if select_pad(self.board, spec) is obj:
                            roles.append(x["name"] + " · " + role)
                            if (
                                key in ("sense_plus", "sense_minus")
                                and "solve" in self.results
                            ):
                                r = self.results["solve"]["levels"][-1]["cases"][
                                    cv.case
                                ]["readings"][i]
                                volts = (
                                    r.get("plus_v", r.get("positive_v"))
                                    if key == "sense_plus"
                                    else r.get("minus_v", r.get("negative_v"))
                                )
            info.extend(
                [
                    ("取样角色", " / ".join(roles)),
                    (
                        "取样电位 mV",
                        num(volts, 1000) if volts is not None else "未计算",
                    ),
                ]
            )
        if "hole_mm" in obj:
            info.extend(
                [("孔径 mm", num(obj["hole_mm"])), ("外径 mm", num(obj["diameter_mm"]))]
            )
            details = (
                "\n".join(
                    f"L{v['from_layer']} → L{v['to_layer']}   {v['current_a']:.5g} A   {v['drop_v'] * 1e6:.5g} µV"
                    for v in self.vias()
                    if v["id"] == obj["id"]
                )
                or "孔电流与压降未计算"
            )
        ids = (
            [v["id"] for v in self.board["islands"] if obj["id"] in v["members"]]
            if "region" not in obj
            else [obj["id"]]
        )
        if ids:
            info += [
                ("铜岛", str(ids)),
                (
                    "导电区",
                    str(sorted({self.board["islands"][k]["region"] for k in ids})),
                ),
            ]
        for k, n in (
            ("layer", "层"),
            ("layers", "层"),
            ("net", "网络"),
            ("angle", "旋转 °"),
            ("width_mm", "线宽 mm"),
            ("area_mm2", "面积 mm²"),
        ):
            if k in obj and obj[k] is not None:
                info.append((n, obj[k]))
        if "center_mm" in obj:
            info.append(("中心 mm", xy(obj["center_mm"])))
            if locate:
                cv.focus(obj["center_mm"], 10)
        elif locate:
            for v, _, r in cv.paths["islands" if "region" in obj else "primitives"]:
                if v is obj:
                    cv.fit(r.adjusted(-1, -1, 1, 1))
                    break
        self.report(
            cv.describe(obj), info, details + "\n" + format_source_value(obj.get("source", "")), 0
        )
        self.right.setCurrentIndex(0)
        for w, key in ((self.components, "ref"), (self.networks, "net")):
            if obj.get(key):
                items = w.findItems(obj[key], Qt.MatchExactly)
                for item in items:
                    if item.column() == 0:
                        w.selectRow(item.row())
                        break
