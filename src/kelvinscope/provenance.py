"""关键分析参数的来源摘要。

来源摘要只描述输入和依据，不参与任何求解公式、端口门禁或拒算判断。
"""

import itertools
from copy import deepcopy

SOURCE_CATEGORIES = ("extracted", "user", "assumption", "missing")
SOURCE_LABELS = {
    "extracted": "工程提取",
    "user": "用户输入/确认",
    "assumption": "模型假设",
    "missing": "缺失",
}


def _item(key, label, value, unit, source, basis):
    if source not in SOURCE_CATEGORIES:
        raise ValueError(f"未知来源分类 {source}")
    return {
        "key": key,
        "label": label,
        "value": value,
        "unit": unit,
        "source": source,
        "basis": basis,
    }


def _origin(config, key):
    origins = config.get("origins") if isinstance(config, dict) else None
    if not isinstance(origins, dict):
        return ""
    return str(origins.get(key) or "")


def _config_source(config, state, value, *, label):
    """配置值默认是模型假设，只有明确确认才标成用户来源。"""
    if value is None:
        return "missing", f"{label}未出现在工况配置中"
    state = state or {}
    hint = str(state.get("source") or "")
    if state.get("confirmed") and not state.get("demo"):
        return "user", "用户在 GUI 中确认的工况配置"
    if "用户" in hint or "导入" in hint:
        return "user", hint
    if state.get("demo") or "参考参数" in hint:
        return "assumption", hint or "示范工况中的参考参数"
    assumed = _origin(config or {}, "assumed")
    if assumed:
        return "assumption", assumed
    return "user", f"{label}来自工况配置文件，未附独立工程或制造凭据"


def _port_text(port):
    if not isinstance(port, dict) or not port:
        return None
    parts = []
    for key in ("ref", "pad", "net", "layer", "id"):
        if port.get(key) is not None:
            parts.append(f"{key}={port[key]}")
    return " / ".join(parts) or str(port)


def _board_pad(board, spec):
    if not board or not isinstance(spec, dict):
        return None
    candidates = board.get("pads", [])
    for pad in candidates:
        if all(
            pad.get(k) == spec.get(source)
            for k, source in (("id", "id"), ("num", "pad"), ("ref", "ref"), ("net", "net"))
            if spec.get(source) is not None
        ):
            return pad
    return None


def _contact_value(channel):
    values = {}
    for role in ("shunt_in", "shunt_out"):
        port = channel.get(role)
        if isinstance(port, dict) and port.get("contact_mm") is not None:
            values[role] = deepcopy(port["contact_mm"])
        else:
            values[role] = "整块有效焊盘"
    return values


def _shunt_value(board, channel):
    value = channel.get("ohm")
    if value is None:
        return None, None
    ref = None
    for role in ("shunt_in", "shunt_out"):
        if isinstance(channel.get(role), dict):
            ref = channel[role].get("ref") or ref
    for shunt in (board or {}).get("shunts", []):
        if ref and shunt.get("ref") != ref:
            continue
        resistance = shunt.get("resistance_ohm")
        if resistance is not None and abs(float(resistance) - float(value)) <= max(
            1e-12, abs(float(value)) * 1e-9
        ):
            return value, shunt
    return value, None


def _proof_item(board):
    checks = (board or {}).get("pour_checks", [])
    proof = (board or {}).get("pour_proof") or {}
    matched_input = not (
        proof.get("input_sha256")
        and (board or {}).get("input_sha256")
        and proof["input_sha256"] != board["input_sha256"]
    )
    if (
        proof.get("sha256")
        and checks
        and matched_input
        and all(x.get("accepted") is True for x in checks)
    ):
        return _item(
            "pour_proof",
            "覆铜凭据",
            {
                "sha256": proof["sha256"],
                "units": len(checks),
                "edit_version": (board or {}).get("edit_version"),
            },
            "JSON / 同版复验",
            "extracted",
            f"同版重铺与制造层核对通过，共 {len(checks)} 个覆铜区",
        )
    if checks:
        return _item(
            "pour_proof",
            "覆铜凭据",
            None,
            "JSON / 同版复验",
            "missing",
            f"工程发现 {len(checks)} 个覆铜区，但没有可采信的同版凭据",
        )
    return _item(
        "pour_proof",
        "覆铜凭据",
        "无覆铜区",
        "JSON / 同版复验",
        "missing",
        "当前工程没有同版覆铜凭据，工程也未发现覆铜区",
    )


def build_source_summary(board=None, config=None, state=None, result=None):
    """生成 GUI、CLI 结果和离线导出共用的来源摘要。

    `board` 可为解析后的 PCB，`config` 是当前工况。缺少输入时保留
    `missing` 项，不把默认值伪装成工程提取值。
    """
    state = state or {}
    config = config or (state.get("config") if isinstance(state, dict) else {}) or {}
    board = board or {}
    items = []

    stackup = config.get("stackup")
    if isinstance(stackup, list) and stackup:
        thickness = [
            {"layer": row.get("layer"), "value": row.get("thickness_um")}
            for row in stackup
        ]
        source, basis = _config_source(config, state, thickness, label="铜厚")
        items.append(_item("copper_thickness", "铜厚", thickness, "µm", source, basis))
        spacing = []
        for previous, row in itertools.pairwise(stackup):
            previous_z, current_z = previous.get("z_mm"), row.get("z_mm")
            if isinstance(previous_z, (int, float)) and isinstance(current_z, (int, float)):
                spacing.append(
                    {
                        "from_layer": previous.get("layer"),
                        "to_layer": row.get("layer"),
                        "value": current_z - previous_z,
                    }
                )
        source, basis = _config_source(config, state, spacing or None, label="层间距")
        items.append(_item("layer_spacing", "层间距", spacing or None, "mm", source, basis))
    elif config.get("thickness_um") is not None:
        source, basis = _config_source(config, state, config.get("thickness_um"), label="铜厚")
        items.append(_item("copper_thickness", "铜厚", config["thickness_um"], "µm", source, basis))
        items.append(
            _item(
                "layer_spacing",
                "层间距",
                None,
                "mm",
                "missing",
                "单层工况未提供层间距",
            )
        )
    else:
        items.append(_item("copper_thickness", "铜厚", None, "µm", "missing", "工况未提供铜厚或 stackup"))
        items.append(_item("layer_spacing", "层间距", None, "mm", "missing", "工况未提供层间距或 stackup"))

    value = config.get("rho_ohm_m")
    source, basis = _config_source(config, state, value, label="电阻率")
    items.append(_item("resistivity", "电阻率", value, "Ω·m", source, basis))

    channels = config.get("channels")
    if isinstance(channels, list) and channels:
        shunts = []
        inlets = []
        outlets = []
        polarities = []
        contacts = []
        inlet_specs = []
        for channel in channels:
            name = channel.get("name") or "未命名通道"
            value, _candidate = _shunt_value(board, channel)
            shunts.append({"channel": name, "value": value})
            source_specs = channel.get("sources")
            if source_specs is None:
                source_specs = [channel.get("source") or channel.get("positive")]
            inlet_specs.extend(x for x in source_specs if isinstance(x, dict))
            inlets.append(
                {
                    "channel": name,
                    "value": [_port_text(x) for x in source_specs if x],
                }
            )
            outlets.append(
                {
                    "channel": name,
                    "value": _port_text(channel.get("sink") or config.get("sink")),
                }
            )
            polarities.append({"channel": name, "value": channel.get("polarity"), "direction": channel.get("direction")})
            contacts.append({"channel": name, "value": _contact_value(channel)})
        matched = all(
            _shunt_value(board, channel)[1] is not None for channel in channels
        )
        source, basis = _config_source(config, state, shunts, label="分流电阻值")
        if matched:
            source, basis = "extracted", "工程提取的分流候选与工况阻值一致"
        items.append(_item("shunt_resistance", "分流电阻值", shunts, "Ω", source, basis))
        port_source, port_basis = _config_source(config, state, inlets, label="电流入口和出口")
        if any(
            token in str(state.get("source") or "") for token in ("双网表", "自动识别")
        ):
            port_source, port_basis = "extracted", str(state.get("source"))
        if not all(_board_pad(board, p) for p in inlet_specs):
            port_basis += "；部分端口未能在工程焊盘中定位"
        items.append(_item("current_inlet", "电流入口", inlets, "焊盘 / 网络", port_source, port_basis))
        items.append(_item("current_outlet", "电流出口", outlets, "焊盘 / 网络", port_source, port_basis))
        pol_source, pol_basis = _config_source(config, state, polarities, label="取样极性")
        items.append(_item("sampling_polarity", "取样极性", polarities, "±1", pol_source, pol_basis))
        con_source, con_basis = _config_source(config, state, contacts, label="接触区")
        if any(v == "整块有效焊盘" for row in contacts for v in row["value"].values()):
            con_source, con_basis = "assumption", "未填写 contact_mm，模型使用整块有效焊盘作为等电位接触区"
        items.append(_item("contact_area", "接触区", contacts, "mm / 矩形 [dx,dy,w,h]", con_source, con_basis))
    else:
        for key, label, unit in (
            ("shunt_resistance", "分流电阻值", "Ω"),
            ("current_inlet", "电流入口", "焊盘 / 网络"),
            ("current_outlet", "电流出口", "焊盘 / 网络"),
            ("sampling_polarity", "取样极性", "±1"),
            ("contact_area", "接触区", "mm / 矩形 [dx,dy,w,h]"),
        ):
            items.append(_item(key, label, None, unit, "missing", "工况未提供差分通道端口信息"))
        series_shunt = config.get("series_shunt") or {}
        if series_shunt.get("ohm") is not None:
            source, basis = _config_source(config, state, series_shunt["ohm"], label="分流电阻值")
            items[-5] = _item("shunt_resistance", "分流电阻值", series_shunt["ohm"], "Ω", source, basis)

    plating = config.get("via_plating_um")
    source, basis = _config_source(config, state, plating, label="过孔镀厚")
    items.append(_item("via_plating", "过孔镀厚", plating, "µm", source, basis))

    cases = config.get("cases_a")
    if cases is None and config.get("current_a") is not None:
        cases = [{"current_a": config["current_a"]}]
    source, basis = _config_source(config, state, cases, label="测试工况")
    items.append(_item("test_conditions", "测试工况", cases, "A", source, basis))
    items.append(_proof_item(board if board else (result or {}).get("board")))
    return {"schema": "kelvinscope.source-summary.1", "parameters": items}


def format_source_item(item):
    """用于 GUI/HTML 的稳定单行显示。"""
    value = item.get("value")
    if value is None:
        text = "缺失"
    elif isinstance(value, (dict, list)):
        import json

        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)
    return f"{text} {item.get('unit', '')}".strip()


def source_html(summary):
    """离线报告共用的来源摘要表格片段。"""
    import html

    rows = []
    for item in (summary or {}).get("parameters", []):
        rows.append(
            "<tr><td>"
            + html.escape(str(item.get("label", "")))
            + "</td><td>"
            + html.escape(format_source_item(item))
            + "</td><td>"
            + html.escape(
                SOURCE_LABELS.get(item.get("source"), str(item.get("source", "")))
            )
            + "</td><td>"
            + html.escape(str(item.get("basis", "")))
            + "</td></tr>"
        )
    return (
        '<section class="source-summary"><h2>关键参数来源</h2>'
        '<table><tr><th>参数</th><th>数值</th><th>来源</th><th>依据</th></tr>'
        + "".join(rows)
        + "</table></section>"
    )
