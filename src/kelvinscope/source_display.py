"""桌面与离线报告共用的中文显示。机器可读值仅保存在数据记录中。"""

from html import escape

SOURCE_LABELS = {
    "extracted": "工程提取",
    "user": "用户输入/确认",
    "assumption": "模型假设",
    "missing": "缺失",
}

_FIELDS = {
    "pcb": "电路板",
    "layer": "铜层",
    "layers": "铜层",
    "net": "网络",
    "name": "名称",
    "entry": "工程入口",
    "metadata": "工程信息",
    "document_version": "板文档版本",
    "version": "版本",
    "formatVersion": "格式版本",
    "pcb_count": "板数",
    "created_at": "创建时间",
    "updated_at": "更新时间",
    "uuid": "标识",
    "source": "入口",
    "sink": "回流出口",
    "engine": "模型",
    "rho_ohm_m": "铜箔电阻率",
    "via_rho_ohm_m": "孔壁电阻率",
    "mode": "搜索方式",
    "radius_mm": "搜索半径",
    "step_mm": "候选步长",
    "refine": "细分数",
    "margin_mm": "边距",
    "width_mm": "线宽",
    "clearance_mm": "间距",
    "offset_mm": "扰动距离",
    "escape_mm": "退让距离",
    "top": "方案数",
    "max_move_mm": "最大移动",
    "allow": "允许区域",
    "exclude": "禁用区域",
    "fixed": "固定端",
    "contacts": "接触对照",
    "case_labels": "工况名称",
    "min_improvement_ma": "最低改善量",
    "merge_mm": "合并距离",
    "channel": "通道",
    "side": "侧别",
    "polygon_mm": "多边形",
    "xy_mm": "坐标",
    "edge_mm": "边界",
    "project": "工程说明",
    "assumed": "假设说明",
    "user": "用户记录",
    "input_sha256": "输入摘要",
    "axis": "截面方向",
    "mm": "位置",
    "effective_diameter_mm": "有效孔径",
    "shunt_in": "分流入口",
    "shunt_out": "分流出口",
    "sense_plus": "正取样端",
    "sense_minus": "负取样端",
    "sha256": "文件摘要",
    "edit_version": "编辑版本",
    "method": "核验方法",
    "drills": "钻孔",
    "count": "数量",
    "endpoints": "端点数",
    "units": "覆铜区数",
    "xor_ratio": "对称差比例",
    "cam_regions": "制造层区域",
    "regions": "铜区",
    "plated_contacts": "镀孔接触",
    "endpoint_contacts": "端点接触",
    "metal": "铜面",
    "pours": "覆铜",
    "unmatched": "未匹配数",
    "shunt": "分流阻值",
    "copper": "铜厚",
    "plating": "镀厚",
    "rho": "电阻率",
    "span": "层间距",
    "kelvinscope": "KelvinScope",
    "python": "Python",
    "numpy": "NumPy",
    "scipy": "SciPy",
    "shapely": "Shapely",
}
_TEXT = {
    "pad_edge": "焊盘边缘",
    "copper": "铜面",
    "both": "焊盘边缘与铜面",
    "plus": "正端",
    "minus": "负端",
    "differential": "差分 FEM",
    "fem": "多层 FEM",
    "local": "本机凭据",
    "explicit": "指定凭据",
}
_UNITS = {"A", "mm", "µm", "Ω", "Ω·m", "倍", "mA"}


def _num(value):
    if value is None:
        return "缺失"
    if isinstance(value, bool):
        return "是" if value else "否"
    return f"{value:.10g}" if isinstance(value, float) else str(value)


def _layer(layer):
    return f"L{layer}" if layer is not None else "层号缺失"


def _port(p):
    fields = []
    if p.get("pad") is not None:
        fields.append(f"{p['ref']}.{p['pad']}" if p.get("ref") else f"焊盘 {p['pad']}")
    elif "edge_mm" in p:
        fields.append(
            "边界 " + " → ".join(format_source_value(x) for x in p["edge_mm"]) + " mm"
        )
    if p.get("net"):
        fields.append(str(p["net"]))
    if p.get("layer") is not None:
        fields.append(_layer(p["layer"]))
    if p.get("weight") is not None:
        fields.append("权重 " + _num(p["weight"]))
    if p.get("id"):
        fields.append("图元 " + str(p["id"]))
    return " · ".join(fields)


def format_source_value(value):
    """按工程含义展示嵌套值，不把容器对象直接转为字符串。"""
    if isinstance(value, dict):
        if "pad" in value or "edge_mm" in value:
            return _port(value)
        if "z_mm" in value or "thickness_um" in value:
            return f"{_layer(value.get('layer'))}  层深 {_num(value.get('z_mm'))} mm，铜厚 {_num(value.get('thickness_um'))} µm"
        parts = []
        for k, v in value.items():
            key = str(k)
            title = _FIELDS.get(key, key.replace("_", " "))
            if key == "layers" and isinstance(v, list):
                content = " → ".join(_layer(x) for x in v)
            elif key == "layer":
                content = _layer(v)
            elif key == "max_move_mm" and v is None:
                content = "不限"
            else:
                content = format_source_value(v)
                if type(v) in (float, int):
                    if key.endswith("_mm") or key == "mm":
                        content += " mm"
                    elif key.endswith("_ma"):
                        content += " mA"
                    elif key.endswith("_ohm_m"):
                        content += " Ω·m"
            parts.append(f"{title}  {content}")
        return "，".join(parts) or "无"
    if isinstance(value, (tuple, list)):
        return "、".join(format_source_value(x) for x in value) or "无"
    if isinstance(value, str):
        return _TEXT.get(value, value)
    return _num(value)


def source_label(item):
    if not item.get("applicable", True):
        return "不适用"
    if item.get("key") == "software_version" and item.get("value"):
        return "运行环境"
    return SOURCE_LABELS.get(item.get("source"), "未记录")


def _lines(item, raw=False):
    key = item.get("key")
    v = item.get("raw_value" if raw else "value")
    unit = item.get("unit", "")
    if not item.get("applicable", True):
        return ["无覆铜区" if key == "pour_proof" else "本模型无需此项"]
    if v is None:
        if raw and item.get("source") == "assumption":
            return ["未单独指定"]
        return ["缺失"]
    if key == "engineering_layer_stack" and isinstance(v, (dict, list)):
        if raw:
            if isinstance(v, dict):
                v = v.get("physical") or []
            return [
                f"{_layer(r.get('layer'))}  层序号 {_num(r.get('zIndex'))}" for r in v
            ]
        return [" → ".join(_layer(i) for i in v["layers"])]
    if key == "layer_stack" and isinstance(v, dict):
        return [_layer(v.get("layer"))]
    if key == "copper_thickness" and isinstance(v, list):
        return [
            f"{_layer(r.get('layer'))}  {_num(r.get('thickness_um' if raw else 'value'))} µm"
            for r in v
        ]
    if key == "layer_spacing" and isinstance(v, list):
        if raw:
            return [
                f"{_layer(r.get('layer'))}  层深 {_num(r.get('z_mm'))} mm" for r in v
            ]
        return [
            f"{_layer(r['from_layer'])} → {_layer(r['to_layer'])}  {_num(r['value'])} mm"
            for r in v
        ]
    if key == "test_conditions" and isinstance(v, list):
        return [
            f"工况 {i}   " + "，".join(f"{n}  {_num(a)} A" for n, a in c.items())
            if isinstance(c, dict)
            else "工况缺失"
            for i, c in enumerate(v, 1)
        ]
    if key == "mesh" and isinstance(v, dict):
        lines = [format_source_value(v.get("steps_mm")) + " mm"]
        if v.get("adaptive_vertices"):
            lines.append("目标顶点数  " + format_source_value(v["adaptive_vertices"]))
        return lines
    if (
        key == "contact_area"
        and isinstance(v, list)
        and len(v) == 4
        and all(type(n) in (int, float) for n in v)
    ):
        x, y, w, h = map(_num, v)
        return [f"{w} × {h} mm", f"中心偏移  X {x} mm，Y {y} mm"]
    if key == "pour_proof" and not raw and isinstance(v, dict):
        return [f"已核验 {v['units']} 个覆铜区", "编辑版本 " + _num(v["edit_version"])]
    if key == "sampling_polarity" and type(v) is int:
        return ["+1" if v == 1 else str(v)]
    if isinstance(v, dict) and not ("pad" in v or "edge_mm" in v):
        return [format_source_value({k: x}) for k, x in v.items()] or ["无"]
    if isinstance(v, list):
        return [format_source_value(x) for x in v] or ["无"]
    suffix = " " + unit if unit in _UNITS and type(v) in (float, int) else ""
    return [format_source_value(v) + suffix]


def format_source_item(item):
    if item.get("records"):
        return "  /  ".join(
            r["channel"] + " · " + r["label"] + "  " + format_source_item(r)
            for r in item["records"]
        )
    return "  /  ".join(_lines(item))


def source_preview(item):
    """列表中保留短读数，点击后逐行查看全部内容。"""
    lines = _lines(item)
    key = item["key"]
    if key == "model_assumptions" and item.get("value"):
        return "查看工况附带的说明"
    if key == "input_digest" and item.get("value"):
        return item["value"][:16] + "…"
    if (
        key == "candidate_constraints"
        and isinstance(item.get("value"), dict)
        and item["value"]
    ):
        return f"已指定 {len(item['value'])} 项搜索条件"
    if key == "project_version" and isinstance(item.get("value"), dict):
        return str(item["value"].get("entry") or "查看工程信息")
    if key == "test_conditions" and len(lines) > 1:
        return f"{len(lines)} 组  ·  " + lines[0]
    if key == "layer_stack" and isinstance(item.get("value"), list):
        return " → ".join(
            _layer(r.get("layer")) for r in item["value"] if isinstance(r, dict)
        )
    if key == "software_version":
        return lines[0]
    if key == "copper_thickness" and len(lines) > 2:
        return " · ".join(line.removesuffix(" µm") for line in lines) + " µm"
    if key == "contact_area" and isinstance(item.get("value"), list) and lines:
        return lines[0]
    text = "  /  ".join(lines)
    return text if len(text) <= 48 else text[:46] + "…"


def source_location(item):
    obj = item.get("source_object") or {}
    if not item.get("applicable", True):
        return "—"
    if item.get("channel"):
        return str(item["channel"]) + " · " + item.get("contact", "端口与工况")
    if obj.get("kind") == "engineering":
        return _position(obj.get("source")) or obj.get("board_name") or "工程文档"
    if obj.get("kind") == "pour_proof":
        return "同版覆铜凭据"
    if obj.get("kind") == "software":
        return "本机运行环境"
    key = item.get("key")
    if key in (
        "layer_stack",
        "layer_spacing",
        "copper_thickness",
        "via_plating",
        "resistivity",
        "material",
        "via_resistivity",
    ):
        return "配置 · 材料与层栈"
    if key == "candidate_constraints":
        return "配置 · 取样优化"
    if key == "mesh":
        return "配置 · 网格"
    return "工况配置"


def _position(src):
    if not isinstance(src, dict):
        return ""
    return " · ".join(
        str(x)
        for x in (
            src.get("file"),
            f"第 {src['line']} 行" if src.get("line") else None,
            src.get("id"),
        )
        if x
    )


def _object_text(item):
    obj = item.get("source_object") or {}
    parts = [source_location(item)]
    if obj.get("ref"):
        parts.append("器件 " + obj["ref"])
        parts.append(_position(obj.get("source")))
    if obj.get("session_source"):
        parts.append(str(obj["session_source"]))
    if pad := obj.get("pad"):
        parts.extend(
            [
                str(pad.get("id") or ""),
                _position(pad.get("mapping")) or _position(pad.get("source")),
            ]
        )
    if obj.get("board_uuid"):
        parts.append("PCB " + obj["board_uuid"])
    if obj.get("sha256"):
        parts.append("SHA-256 " + obj["sha256"])
    if obj.get("record") and isinstance(obj["record"], str):
        record = obj["record"].split(".")
        if record[1:2] == ["channels"] and len(record) > 2 and record[2].isdigit():
            parts.append(f"第 {int(record[2]) + 1} 路 · {item['label']}")
        elif record[1:2] == ["stackup"]:
            parts.append("模型层栈中的逐层记录")
        elif record[1:2] == ["optimization"]:
            parts.append("候选约束与接触对照")
    if obj.get("field"):
        parts.append(obj["field"])
    return "\n".join(p for p in parts if p)


def source_details(item):
    current = "\n".join(_lines(item))
    fields = [("当前值", current), ("来源", source_label(item))]
    if item.get("missing_fields"):
        fields.append(("缺项", "、".join(item["missing_fields"])))
    if item.get("applicable", True):
        raw = "\n".join(_lines(item, True))
        basis = item.get("basis", "")
        if len(basis) > 90 and item.get("source") == "assumption":
            basis = "采用工况中的参考假设。完整说明见“模型假设记录”。"
        fields.extend(
            [
                ("原始值", "同当前值" if raw == current else raw),
                ("转换依据", item.get("conversion")),
                ("来源对象 / 用户记录", _object_text(item)),
                ("记录依据", basis),
            ]
        )
    fields.append(("影响范围", item.get("impact")))
    return [(k, v) for k, v in fields if v]


def format_source_detail(item):
    if item.get("records"):
        return "\n".join(
            f"{r['channel']} · {r['label']}\n{format_source_detail(r)}"
            for r in item["records"]
        )
    return "\n".join(k + "  " + v for k, v in source_details(item))


def display_items(summary):
    for item in (summary or {}).get("parameters", []):
        yield from item.get("records") or [item]


def source_html(summary, *, title="完整参数来源"):
    """每个参数一行，每个通道均可独立展开。所有动态文本均转义。"""
    rows = []
    for item in (summary or {}).get("parameters", []):
        records = item.get("records") or [item]
        cells = [[], [], []]
        for r in records:
            prefix = (
                (r["channel"] + " · " + r["label"] + "  ") if r.get("channel") else ""
            )
            cells[0].append("<div>" + escape(prefix + source_preview(r)) + "</div>")
            cells[1].append("<div>" + escape(source_label(r)) + "</div>")
            info = "".join(
                "<dt>" + escape(k) + "</dt><dd>" + escape(v) + "</dd>"
                for k, v in source_details(r)
            )
            cells[2].append(
                "<details><summary>"
                + escape(prefix or "查看详情")
                + "</summary><dl>"
                + info
                + "</dl></details>"
            )
        rows.append(
            "<tr><td>"
            + escape(item["label"])
            + "</td>"
            + "".join("<td>" + "".join(c) + "</td>" for c in cells)
            + "</tr>"
        )
    return (
        '<section class="source-summary"><style>'
        ".source-summary{margin:20px auto;padding:16px;max-width:1180px;overflow:auto;line-height:1.65}"
        ".source-summary table{width:100%;table-layout:fixed;border-collapse:collapse;min-width:680px}"
        ".source-summary td,.source-summary th{white-space:normal;text-align:left;vertical-align:top;"
        "font:inherit;padding:8px;border-bottom:1px solid #8999a94d;overflow-wrap:anywhere}"
        ".source-summary summary{cursor:pointer;text-decoration:underline;text-underline-offset:3px}"
        ".source-summary dt{font-weight:bold;margin-top:.55em}.source-summary dd{margin:0;white-space:pre-line}"
        "</style><h2>"
        + escape(title)
        + '</h2><table><tr><th style="width:16%">参数</th>'
        '<th style="width:32%">数值 / 单位</th><th style="width:16%">来源</th><th>依据与影响</th></tr>'
        + "".join(rows)
        + "</table></section>"
    )
