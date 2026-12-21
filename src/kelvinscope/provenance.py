"""从工程证据和实际工况建立记录。仅供追溯，不参与求解。"""

import itertools
import platform
from copy import deepcopy
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version

from . import __version__
from .source_display import (
    SOURCE_LABELS,
    format_source_detail,
    format_source_item,
    format_source_value,
    source_html,
)

__all__ = [
    "SOURCE_CATEGORIES",
    "SOURCE_LABELS",
    "SUMMARY_SCHEMA",
    "build_source_summary",
    "format_source_detail",
    "format_source_item",
    "format_source_value",
    "source_html",
]

SOURCE_CATEGORIES = ("extracted", "user", "assumption", "missing")
SUMMARY_SCHEMA = "kelvinscope.source-summary.2"
_UNSET = object()

_EFFECTS = {
    "engineering_version": "几何与单位标定",
    "engineering_layer_stack": "铜层顺序与跨层导通",
    "layer_stack": "各层片电阻与孔壁长度",
    "copper_thickness": "片电阻、压降和电流密度",
    "layer_spacing": "跨层电阻及孔壁损耗",
    "resistivity": "铜阻、压降和功耗",
    "material": "材料电阻及分流比例",
    "via_plating": "镀孔截面与跨层电阻",
    "via_resistivity": "孔壁压降和电流分配",
    "shunt_resistance": "电压换算电流及误差",
    "current_inlet": "注入位置及各支路电流",
    "current_outlet": "回流路径及参考电位",
    "shunt_terminals": "分流器两侧的电位差",
    "sampling_polarity": "测量方向及误差符号",
    "sampling_terminal": "差分电压、读数和串扰",
    "contact_area": "等电位范围及取样偏差",
    "test_conditions": "各工况的读数与最坏误差",
    "mesh": "离散精度及网格稳定性",
    "candidate_constraints": "候选可行域、排序及改善判断",
    "pour_proof": "覆铜导电区域及相关连通性",
    "software_version": "结果复现与版本兼容",
}


def _item(
    key,
    label,
    value,
    unit,
    source,
    basis,
    *,
    source_object,
    raw_value=_UNSET,
    conversion=None,
    impact=None,
    applicable=True,
    **extra,
):
    if source not in SOURCE_CATEGORIES:
        raise ValueError(f"未知来源分类 {source}")
    raw = value if raw_value is _UNSET else raw_value
    if not applicable or value is None:
        source = "missing"
    if not applicable:
        impact = "当前模型不需要此项"
    if not impact:
        impact = _EFFECTS.get(key, label + "的复核")
        if source == "missing":
            impact += "不可确认"
    conversion = conversion or ("未提供原始值" if raw is None else "按记录单位直接读取")
    return dict(
        key=key,
        label=label,
        value=value,
        unit=unit,
        source=source,
        source_type=source,
        basis=basis,
        source_object=source_object,
        raw_value=raw,
        original_value=raw,
        conversion=conversion,
        conversion_basis=conversion,
        impact=impact,
        applicable=applicable,
        **extra,
    )


def _config_source(config, state):
    hint = state.get("source") or ""
    origins = config.get("origins")
    assumed = origins.get("assumed") if isinstance(origins, dict) else None
    if assumed:
        return "assumption", str(assumed)
    if state.get("demo") or "参考假设" in hint or "参考参数" in hint:
        return "assumption", hint or "示范工况的参考参数"
    if state.get("confirmed") or "用户" in hint:
        return "user", hint or "用户在桌面确认的工况"
    return "user", "来自工况配置，未附独立制造凭据"


def _proof_item(board):
    checks = board.get("pour_checks", [])
    proof = board.get("pour_proof") or {}
    valid = bool(
        proof.get("sha256")
        and checks
        and all(x.get("accepted") is True for x in checks)
        and (
            not board.get("input_sha256")
            or proof.get("input_sha256") == board["input_sha256"]
        )
    )
    bad = any(d.get("code") == "BAD_POUR_PROOF" for d in board.get("diagnostics", []))
    if valid:
        basis = f"同版重铺与制造层核对通过，共 {len(checks)} 个覆铜区"
        value = {
            "sha256": proof["sha256"],
            "units": len(checks),
            "edit_version": board.get("edit_version"),
        }
    else:
        basis = "未发现覆铜区" if not checks and not bad else "缺少可采信的同版凭据"
        value = None
    return _item(
        "pour_proof",
        "覆铜凭据",
        value,
        "同版复验",
        "extracted" if valid else "missing",
        basis,
        source_object={
            "kind": "pour_proof",
            "board_uuid": board.get("uuid"),
            "source": proof.get("source"),
            "sha256": proof.get("sha256"),
        },
        raw_value=proof or None,
        applicable=bool(checks or bad or proof or not board),
        conversion="按输入摘要和逐区核验结果采信",
    )


def _candidate(board, channel):
    """等值不足以定位分流器。要求两个端子属于同一位号且无料号冲突。"""
    ends = [channel.get(k) for k in ("shunt_in", "shunt_out")]
    if not all(
        isinstance(x, dict) and x.get("ref") and x.get("pad") is not None for x in ends
    ):
        return None
    if ends[0]["ref"] != ends[1]["ref"] or ends[0]["pad"] == ends[1]["pad"]:
        return None
    if board.get("pads") and not all(_pad_reference(board, p) for p in ends):
        return None
    matches = [s for s in board.get("shunts", []) if s.get("ref") == ends[0]["ref"]]
    if len(matches) != 1:
        return None
    s = matches[0]
    if (
        s.get("value_conflict")
        or s.get("source") == "config"
        or s.get("resistance_ohm") != channel.get("ohm")
    ):
        return None
    if not channel.get("ohm"):
        return None
    return s


def _pad_reference(board, port):
    if not isinstance(port, dict) or "pad" not in port:
        return None
    matches = [
        p
        for p in board.get("pads", [])
        if p.get("ref") == port.get("ref")
        and p.get("num") == str(port["pad"])
        and all(k not in port or port[k] == p.get(k) for k in ("net", "id"))
        and ("layer" not in port or port["layer"] in p.get("layers", [port["layer"]]))
    ]
    if len(matches) == 1:
        return {
            k: matches[0][k]
            for k in ("id", "source", "mapping", "center_mm")
            if k in matches[0]
        }
    return None


def _channel_items(board, cfg, state, record):
    """逐项定位到通道和端子。汇总兼容旧键，缺项绝不被其他通道掩盖。"""
    diff = cfg.get("engine") == "differential"
    groups = {}
    channels = cfg.get("channels")
    for index, ch in enumerate(
        channels if isinstance(channels, list) and channels else [{}]
    ):
        ch = ch if isinstance(ch, dict) else {}
        name = ch.get("name")
        if not isinstance(name, str) or not name.strip():
            name = f"通道 {index + 1}"

        def add(
            key,
            label,
            value,
            unit,
            path,
            *,
            role="",
            missing=False,
            port=None,
            index=index,
            name=name,
            **kwargs,
        ):
            path = (
                path
                if path.startswith("config.")
                else f"config.channels.{index}.{path}"
            )
            if missing or value is None:
                kwargs.update(source="missing", basis=f"{name} 未提供有效的{label}")
                if kwargs.get("missing_fields"):
                    kwargs["basis"] += "，请核对" + "、".join(kwargs["missing_fields"])
                kwargs.setdefault("raw_value", value)
                value = None
            row = record(
                key, label, value, unit, path, channel=name, role=role, **kwargs
            )
            if ref := _pad_reference(board, port):
                row["source_object"]["pad"] = ref
            groups.setdefault(key, []).append(row)
            return row

        candidate = _candidate(board, ch)
        row = add(
            "shunt_resistance",
            "分流电阻值",
            ch.get("ohm"),
            "Ω",
            "ohm",
            missing=type(ch.get("ohm")) not in (int, float) or ch["ohm"] <= 0,
        )
        if candidate and row["source"] != "missing":
            comp = next(
                (
                    c
                    for c in board.get("components", [])
                    if c.get("ref") == candidate["ref"]
                ),
                {},
            )
            raw = comp.get("value") or candidate["resistance_ohm"]
            row.update(
                source="extracted",
                source_type="extracted",
                raw_value=raw,
                original_value=raw,
                basis=f"工程候选 {candidate['ref']} 与通道阻值一致",
                conversion="按电阻标记解析为 Ω，与配置逐路核对",
                conversion_basis="按电阻标记解析为 Ω，与配置逐路核对",
            )
            row["source_object"].update(
                kind="engineering",
                ref=candidate["ref"],
                source=comp.get("source"),
                configured_ohm=ch["ohm"],
            )
        for field, role in (("direction", "电流方向"), ("polarity", "取样极性")):
            if diff or field in ch or field == "direction":
                add(
                    "sampling_polarity",
                    role,
                    ch.get(field),
                    "±1",
                    field,
                    role=field,
                    missing=type(ch.get(field)) is not int or ch[field] not in (-1, 1),
                )

        def port_row(key, label, p, path, role, *, feed=False, **kwargs):
            fields = p if isinstance(p, dict) else {}
            absent = []
            if fields.get("pad") in (None, ""):
                absent.append("焊盘编号")
            if isinstance(p, dict) and "contact_mm" in p:
                # 接触矩形按实际选中的接触组另列，避免在端子行重复主接触。
                p = {k: v for k, v in p.items() if k != "contact_mm"}
            if (diff or role == "positive") and not fields.get("net"):
                absent.append("网络")
            if diff and type(fields.get("layer")) is not int:
                absent.append("铜层")
            if feed and (
                type(fields.get("weight")) not in (float, int) or fields["weight"] <= 0
            ):
                absent.append("入口权重")
            add(
                key,
                label,
                p,
                "焊盘",
                path,
                role=role,
                port=p,
                missing=bool(absent),
                missing_fields=absent,
                **kwargs,
            )

        if diff:
            feeds = ch.get("sources")
            if not isinstance(feeds, list) or not feeds:
                add("current_inlet", "电流入口", feeds, "焊盘", "sources", missing=True)
            else:
                for j, p in enumerate(feeds):
                    port_row(
                        "current_inlet",
                        "电流入口",
                        p,
                        f"sources.{j}",
                        f"入口 {j + 1}",
                        feed=True,
                    )
            port_row("current_outlet", "回流出口", ch.get("sink"), "sink", "sink")
            for field, label in (("shunt_in", "分流入口"), ("shunt_out", "分流出口")):
                p = ch.get(field)
                port_row("shunt_terminals", label, p, field, field)
                selected = state.get("contact", "主接触")
                overrides = (
                    (cfg.get("optimization") or {}).get("contacts", {})
                    if isinstance(cfg.get("optimization"), dict)
                    else {}
                )
                override = (
                    overrides.get(selected, {}).get(name, {})
                    if isinstance(overrides, dict)
                    and isinstance(overrides.get(selected, {}), dict)
                    else {}
                )
                rect = p.get("contact_mm") if isinstance(p, dict) else None
                path = field + ".contact_mm"
                if isinstance(override, dict) and field in override:
                    rect = override[field]
                    path = f"config.optimization.contacts.{selected}.{name}.{field}"
                whole = (
                    isinstance(p, dict)
                    and p.get("pad") is not None
                    and "contact_mm" not in p
                    and rect is None
                )
                extra = (
                    {
                        "source": "assumption",
                        "basis": "未指定接触矩形，按整块有效焊盘等电位处理",
                        "raw_value": None,
                    }
                    if whole
                    else {}
                )
                add(
                    "contact_area",
                    label + "接触区",
                    "整块有效焊盘" if whole else rect,
                    "mm",
                    path,
                    role=field,
                    port=p,
                    contact=selected,
                    missing=not whole
                    and (not isinstance(rect, list) or len(rect) != 4),
                    conversion="相对焊盘中心的横移、纵移、宽度和高度"
                    if not whole
                    else "采用扣除钻孔后的焊盘铜面",
                    **extra,
                )
        else:
            port_row("current_inlet", "电流入口", ch.get("source"), "source", "source")
            port_row(
                "current_outlet", "回流出口", cfg.get("sink"), "config.sink", "sink"
            )
            port_row(
                "shunt_terminals",
                "分流正端",
                ch.get("positive"),
                "positive",
                "positive",
            )
        for field, label in (("sense_plus", "正取样端"), ("sense_minus", "负取样端")):
            if not diff and field == "sense_plus" and field not in ch:
                port_row(
                    "sampling_terminal",
                    label,
                    ch.get("positive"),
                    "positive",
                    field,
                    source="assumption",
                    basis="共享回流模型未另指定正取样端，采用分流正端",
                    raw_value=None,
                )
            else:
                port_row("sampling_terminal", label, ch.get(field), field, field)
        if "output" in ch or "adc" in ch:
            for field, label in (("output", "放大器输出"), ("adc", "ADC 输入")):
                port_row("signal_terminals", label, ch.get(field), field, field)
        if ch.get("evidence"):
            add("channel_evidence", "识别依据", ch["evidence"], "记录", "evidence")

    titles = {
        "sampling_terminal": "取样端",
        "sampling_polarity": "方向与极性",
        "contact_area": "接触区",
        "shunt_terminals": "分流端口",
        "signal_terminals": "信号端口",
    }
    for key, records in groups.items():
        first = records[0]
        missing = [
            f"{r['channel']} · {r['label']}"
            for r in records
            if r["source"] == "missing"
        ]
        sources = {r["source"] for r in records}
        source = (
            "missing"
            if missing
            else next(k for k in ("assumption", "user", "extracted") if k in sources)
        )
        values = [
            {
                "channel": r["channel"],
                "role": r["role"],
                "value": r["value"],
                "source": r["source"],
            }
            for r in records
        ]
        yield _item(
            key,
            titles.get(key, first["label"]),
            values,
            first["unit"],
            source,
            "缺少 " + "、".join(missing) if missing else "按通道和端子分别记录",
            source_object={"kind": "channels", "record": "config.channels"},
            raw_value=[r["raw_value"] for r in records],
            conversion="逐项见各通道记录",
            records=records,
            missing_fields=missing,
        )


@lru_cache(maxsize=1)
def _versions():
    data = {"kelvinscope": __version__, "python": platform.python_version()}
    for name in ("numpy", "scipy", "shapely"):
        try:
            data[name] = version(name)
        except PackageNotFoundError:
            data[name] = None
    return data


def build_source_summary(board=None, config=None, state=None, result=None):
    """不从其他通道、显示文本或上次的计算结果推断本次缺失的输入。"""
    state = state or {}
    result = result or {}
    board = board or result.get("board") or {}
    if config is None:
        config = state.get("config")
    cfg = config if isinstance(config, dict) else {}
    if "optimization" not in cfg and "planned_optimization" in state:
        # GUI 只把求解参数交给内核。独立记录工作区的搜索计划和选中的接触。
        cfg = dict(cfg, optimization=state["planned_optimization"])
    source_kind, origin = _config_source(cfg, state)
    items = []

    def record(key, label, value, unit, path, *, source=None, basis=None, **kwargs):
        if value is None:
            basis = basis or f"工况未提供{label}"
        obj = {"kind": "user_record", "record": path, "key": key}
        if state.get("source") and source_kind == "user":
            obj["session_source"] = state["source"]
        return _item(
            key,
            label,
            value,
            unit,
            source or source_kind,
            basis or origin,
            source_object=obj,
            **kwargs,
        )

    def config_item(key, label, value, unit, path, **kwargs):
        items.append(record(key, label, value, unit, "config." + path, **kwargs))

    def engineering(key, label, value, unit, field, basis, **kwargs):
        obj = {
            "kind": "engineering",
            "field": field,
            "board_uuid": board.get("uuid"),
            "board_name": board.get("name"),
            "source": {"file": board["project_info"]["entry"]}
            if key in ("project_version", "input_digest")
            and board.get("project_info", {}).get("entry")
            else board.get("source"),
        }
        items.append(
            _item(
                key, label, value, unit, "extracted", basis, source_object=obj, **kwargs
            )
        )

    edit = board.get("edit_version")
    engineering(
        "engineering_version",
        "工程版本",
        edit,
        "版本",
        "DOCHEAD.editVersion",
        "来自 PCB 文档头" if edit else "缺少编辑器版本",
    )
    project = board.get("project_info") or {}
    if project:
        engineering(
            "project_version",
            "项目版本",
            project,
            "记录",
            "project.metadata",
            "工程入口、版本信息和板文档版本",
        )
    if board.get("input_sha256"):
        engineering(
            "input_digest",
            "工程输入摘要",
            board["input_sha256"],
            "SHA-256",
            "project.files",
            "按相对路径和文件摘要复核工程身份",
        )
    stack = board.get("stack") or []
    phys = {
        x["id"]: (x.get("physical") or {}).get("zIndex")
        for x in board.get("layers", [])
        if "id" in x
    }
    layers = [{"layer": k, "zIndex": phys.get(k)} for k in stack]
    complete = bool(stack) and all(type(phys.get(k)) is int for k in stack)
    items.append(
        _item(
            "engineering_layer_stack",
            "工程层栈",
            {"layers": stack, "physical": layers} if stack else None,
            "铜层",
            "extracted" if complete else "assumption",
            "按工程物理层序排列"
            if complete
            else "缺少完整物理层序，按解析器的层号规则排列"
            if stack
            else "未取得工程层序",
            source_object={
                "kind": "engineering",
                "field": "LAYER / LAYER_PHYS",
                "source": board.get("source"),
                "board_uuid": board.get("uuid"),
            },
            conversion="仅列参与导电的铜层，层序号不代表厚度",
            raw_value=layers or None,
        )
    )

    diff = cfg.get("engine") == "differential"
    multi = diff or "channels" in cfg or "cases_a" in cfg
    stacked = diff or "stackup" in cfg
    single = bool(cfg.get("layer")) and not stacked
    if cfg.get("pcb") or cfg.get("net"):
        config_item(
            "domain",
            "计算对象",
            {k: cfg[k] for k in ("pcb", "net", "layer", "engine") if k in cfg},
            "工程",
            "pcb",
            basis="所选板、网络与模型",
        )
    if "pcbs" in cfg:
        config_item("port_config", "工程端口与识别条件", cfg["pcbs"], "记录", "pcbs")
    rows = cfg.get("stackup")
    if isinstance(rows, list) and rows:
        layers = [r if isinstance(r, dict) else {} for r in rows]
        valid_z = all(type(r.get("z_mm")) in (float, int) for r in layers)
        valid_t = all(
            type(r.get("thickness_um")) in (float, int) and r["thickness_um"] > 0
            for r in layers
        )
        valid_l = all(type(r.get("layer")) is int for r in layers)
        config_item(
            "layer_stack",
            "模型层栈",
            rows,
            "铜层",
            "stackup",
            source=None if valid_z and valid_l and valid_t else "missing",
            conversion="层深为铜层中心到参考面的距离，单位 mm",
        )
        thickness = [
            {"layer": r.get("layer"), "value": r.get("thickness_um")} for r in layers
        ]
        config_item(
            "copper_thickness",
            "铜厚",
            thickness,
            "µm",
            "stackup",
            source=None if valid_t else "missing",
            raw_value=rows,
            conversion="按每层铜厚读取，计算片电阻时由微米换算为米",
        )
        spacing = (
            [
                {
                    "from_layer": a.get("layer"),
                    "to_layer": b.get("layer"),
                    "value": b["z_mm"] - a["z_mm"],
                }
                for a, b in itertools.pairwise(layers)
            ]
            if valid_z
            else []
        )
        config_item(
            "layer_spacing",
            "层间距",
            spacing or None,
            "mm",
            "stackup",
            raw_value=rows,
            conversion="下一铜层中心深度减去上一铜层中心深度",
        )
    else:
        config_item(
            "layer_stack",
            "模型层栈",
            {"layer": cfg["layer"]} if single else None,
            "铜层",
            "layer" if single else "stackup",
        )
        config_item(
            "copper_thickness",
            "铜厚",
            cfg.get("thickness_um") if not stacked else None,
            "µm",
            "thickness_um",
            conversion="计算片电阻时由微米换算为米",
        )
        config_item(
            "layer_spacing", "层间距", None, "mm", "stackup", applicable=not single
        )
    rho = cfg.get("rho_ohm_m")
    config_item("resistivity", "材料电阻率", rho, "Ω·m", "rho_ohm_m")
    config_item(
        "material",
        "材料模型",
        "铜箔采用均匀电阻率" if rho is not None else None,
        "模型",
        "rho_ohm_m",
        raw_value={"rho_ohm_m": rho} if rho is not None else None,
        source="assumption",
        basis="各铜层共用工况给定的电阻率",
        conversion="按恒定电阻率计算，未引入温度修正",
    )
    # 有跨层导通的模型才以孔壁作为电路元件。
    plated = not single and (not board or "links" not in board or bool(board["links"]))
    config_item(
        "via_plating",
        "孔壁镀厚",
        cfg.get("via_plating_um"),
        "µm",
        "via_plating_um",
        applicable=plated or "via_plating_um" in cfg,
        conversion="计算孔壁截面时由微米换算为毫米",
    )
    if stacked and (plated or "via_rho_ohm_m" in cfg):
        if "via_rho_ohm_m" in cfg:
            config_item(
                "via_resistivity",
                "孔壁电阻率",
                cfg["via_rho_ohm_m"],
                "Ω·m",
                "via_rho_ohm_m",
            )
        else:
            config_item(
                "via_resistivity",
                "孔壁电阻率",
                rho,
                "Ω·m",
                "rho_ohm_m",
                source="assumption",
                raw_value=None,
                basis="未指定独立孔壁电阻率，沿用铜箔电阻率",
                conversion="与铜箔取相同值",
            )
    if multi:
        items.extend(_channel_items(board, cfg, state, record))
    else:
        shunt = cfg.get("series_shunt")
        series = shunt if isinstance(shunt, dict) else {}
        for k, label, path in (
            ("current_inlet", "电流入口", "source"),
            ("current_outlet", "回流出口", "sink"),
        ):
            config_item(k, label, cfg.get(path) or None, "焊盘", path)
        sampling = bool(series or cfg.get("probes") or not cfg)
        config_item(
            "shunt_resistance",
            "分流电阻值",
            series.get("ohm"),
            "Ω",
            "series_shunt.ohm",
            applicable=bool(series or not cfg),
        )
        if series:
            config_item(
                "shunt_terminals",
                "分流正端",
                series.get("positive"),
                "焊盘",
                "series_shunt.positive",
            )
        config_item(
            "sampling_polarity",
            "取样极性",
            "正端减负端" if series else None,
            "方向",
            "series_shunt",
            source="assumption",
            basis="串联分流模型的电压方向",
            raw_value=None,
            applicable=bool(series or not cfg),
        )
        config_item(
            "sampling_terminal",
            "取样端",
            cfg.get("probes") or None,
            "焊盘",
            "probes",
            applicable=sampling,
        )
        if series:
            config_item(
                "series_minus",
                "负取样探针",
                series.get("sense_minus"),
                "探针",
                "series_shunt.sense_minus",
            )
        contacts = {k: cfg[k] for k in ("source", "sink") if cfg.get(k)}
        config_item(
            "contact_area",
            "接触区",
            contacts or None,
            "边界",
            "source / sink",
            source="assumption",
            basis="指定端子为等电位边界，焊盘采用有效铜面",
        )
    for path, label, unit in (
        ("hole_scale", "孔径系数", "倍"),
        ("via_diameters_mm", "指定成品孔径", "mm"),
        ("external_return", "域外平衡端", "焊盘"),
        ("section", "检查截面", "mm"),
        ("sensitivity", "材料变化系数", "倍"),
        ("comparison", "对比条件", "记录"),
        ("input_sha256", "端口绑定摘要", "SHA-256"),
    ):
        if path in cfg:
            config_item(path, label, cfg[path], unit, path)
    if diff and plated and "hole_scale" not in cfg:
        config_item(
            "hole_scale",
            "孔径系数",
            1,
            "倍",
            "hole_scale",
            raw_value=None,
            source="assumption",
            basis="无单孔覆盖时采用标称孔径",
            conversion="标称孔径乘以 1",
        )
    if multi:
        cases = cfg.get("cases_a")
        names = (
            [ch.get("name") for ch in cfg.get("channels") or [] if isinstance(ch, dict)]
            if isinstance(cfg.get("channels"), list)
            else []
        )
        missing = [
            f"工况 {i} · {name}"
            for i, c in enumerate(cases if isinstance(cases, list) else [], 1)
            for name in names
            if not isinstance(c, dict)
            or not isinstance(name, str)
            or c.get(name) is None
        ]
        config_item(
            "test_conditions",
            "测试工况",
            cases or None,
            "A",
            "cases_a",
            source="missing" if missing else None,
            missing_fields=missing,
            basis="缺少 " + "、".join(missing) if missing else None,
        )
    else:
        config_item(
            "test_conditions", "测试工况", cfg.get("current_a"), "A", "current_a"
        )
    mesh = {k: cfg[k] for k in ("steps_mm", "adaptive_vertices") if k in cfg}
    config_item(
        "mesh",
        "网格",
        mesh or None,
        "mm",
        "steps_mm",
        source=None if cfg.get("steps_mm") else "missing",
        conversion="步长以毫米给出，自适应目标按顶点数记录",
    )
    opt = cfg.get("optimization")
    if isinstance(opt, dict):
        config_item(
            "candidate_constraints",
            "候选约束",
            opt or "使用模型默认约束",
            "配置",
            "optimization",
            source=None if opt else "assumption",
            raw_value=opt,
            impact="约束候选搜索及排序，直流分析只使用选定的接触组",
            conversion="长度以毫米给出，最低改善量以毫安给出",
        )
    else:
        config_item(
            "candidate_constraints",
            "候选约束",
            None,
            "配置",
            "optimization",
            applicable=not cfg,
        )
    if (
        result.get("schema") == "kelvinscope.optimization.1"
        and result.get("status") == "evaluated"
    ):
        effective = result["settings"]["optimization"]
        defaults = {
            k: v
            for k, v in effective.items()
            if k not in (opt or {}) or (opt or {}).get(k) is None and v is not None
        }
        if defaults:
            config_item(
                "search_defaults",
                "候选默认约束",
                defaults,
                "配置",
                "optimization",
                source="assumption",
                raw_value=None,
                basis="优化器实际采用的未指定参数",
                conversion="合并距离按候选步长除以细分数计算，未限层时采用工程铜层",
            )
    origins = cfg.get("origins")
    config_item(
        "model_assumptions",
        "模型假设记录",
        origins or None,
        "记录",
        "origins",
        applicable=bool(origins or not cfg),
        source="assumption",
        basis="工况附带的来源说明",
    )
    items.append(_proof_item(board))
    software = dict(_versions())
    for data in (result.get("input"), result):
        if isinstance(data, dict):
            for k in ("numpy", "scipy", "python", "shapely"):
                if data.get(k):
                    software[k] = data[k]
    software["kelvinscope"] = result.get("version", __version__)
    items.append(
        _item(
            "software_version",
            "软件版本",
            software if board or result or cfg else None,
            "版本",
            "extracted",
            "分析程序和数值库版本",
            source_object={"kind": "software", "package": "kelvinscope"},
        )
    )
    return {"schema": SUMMARY_SCHEMA, "parameters": deepcopy(items)}
