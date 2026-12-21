"""端口选择及模型适用性。所有实际几何来自已完成物理连通检查的 PCB。"""

import itertools
from dataclasses import dataclass
from math import isfinite

import shapely as sh
from shapely.geometry.base import BaseGeometry

from ..detection import port
from ..geometry import GRID


class DCError(ValueError):
    def __init__(self, code: str, message: str, **context):
        self.code = code
        self.detail = {"code": code, "message": message, **context}
        super().__init__(f"{code} · {message}")


def scalar(value, name, *, signed=False):
    if (
        type(value) not in (float, int)
        or abs(value) > 1e100
        or not isfinite(value)
        or not signed
        and value <= 0
    ):
        raise DCError("PARAMETER", f"{name} 需要有限" + ("数" if signed else "正数"))
    return float(value)


def options(data, *, stacked=False, response=False):
    required = {
        "pcb",
        "net",
        "sink",
        "rho_ohm_m",
        "steps_mm",
    }
    required.update(("channels", "cases_a") if response else ("source", "current_a"))
    optional = set() if response else {"probes", "series_shunt"}
    if not stacked:
        required.update(("layer", "thickness_um"))
    if not isinstance(data, dict):
        raise DCError("CONFIG", "需要 JSON 对象")
    if "origins" in data and not isinstance(data["origins"], dict):
        raise DCError("CONFIG", "origins 需要对象")
    optional.add("origins")
    if missing := required - data.keys():
        raise DCError("MISSING", "缺少参数 " + ", ".join(sorted(missing)))
    if extra := data.keys() - required - optional:
        raise DCError("CONFIG", "未知字段 " + ", ".join(sorted(extra)))
    for field in ("pcb", "net"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise DCError("CONFIG", f"请指定非空 {field}")
    if not stacked:
        if type(data["layer"]) != int or data["layer"] <= 0:
            raise DCError("CONFIG", "layer 应为正整数")
        scalar(data["thickness_um"], "thickness_um")
    scalar(data["rho_ohm_m"], "rho_ohm_m")
    if not response:
        scalar(data["current_a"], "current_a", signed=True)
    steps = data["steps_mm"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise DCError("MESH_STEP", "steps_mm 需要 1 至 8 档网格")
    for step in steps:
        scalar(step, "steps_mm")
    if any(fine >= coarse for coarse, fine in itertools.pairwise(steps)):
        raise DCError("MESH_STEP", "网格步长须从粗到细严格递减，单位 mm")
    if not isinstance(data.get("probes", {}), dict):
        raise DCError("CONFIG", "probes 应为名称到焊盘的映射")
    return data


@dataclass(frozen=True)
class Contact:
    geometry: BaseGeometry
    spec: dict
    island: int

    @property
    def edge(self):
        return self.geometry.geom_type == "LineString"


@dataclass(frozen=True)
class Domain:
    copper: sh.Polygon
    source: Contact
    sink: Contact
    probes: dict[str, Contact]
    series: dict | None
    extra_sources: tuple[Contact, ...] = ()

    @property
    def terminals(self):
        # 保留单路节点 0、1 的语义。新入口从 2 开始编号。
        return (self.source, self.sink, *self.extra_sources)


def pad_contact(board, net, layer, selector):
    if (
        not isinstance(selector, dict)
        or "pad" not in selector
        or set(selector) - {"pad", "ref", "id"}
    ):
        raise DCError(
            "PORT", "焊盘端口需指定 pad，可附 ref、id；网络和层由工况统一指定"
        )
    try:
        resolved = port(board, dict(selector, net=net, layer=layer))
    except (ValueError, TypeError, KeyError) as exc:
        raise DCError(
            "PORT", str(exc), selector=selector, net=net, layer=layer
        ) from exc
    if len(resolved["islands"]) != 1:
        raise DCError("PORT_SPLIT", "端子焊盘不在唯一铜岛上")
    idx = resolved["islands"][0]
    shape = next(
        (
            p
            for p in board["primitives"]
            if p["type"] == "PAD" and p["id"] == resolved["id"] and p["layer"] == layer
        ),
        None,
    )
    if shape is None or shape["net"] != net:
        raise DCError("PORT", "缺少焊盘实例几何")
    metal = board["islands"][idx]["geometry"]
    area = sh.set_precision(shape["geometry"], GRID).intersection(metal)
    if area.geom_type != "Polygon" or area.is_empty or not area.area:
        raise DCError("PORT_SPLIT", "焊盘接触面为空或被切断")
    return Contact(area, {**resolved, "source": shape["source"]}, idx)


def contact(board, net, layer, selector):
    if not isinstance(selector, dict) or "edge_mm" not in selector:
        return pad_contact(board, net, layer, selector)
    pair = selector["edge_mm"]
    if (
        len(selector) != 1
        or not isinstance(pair, list)
        or len(pair) != 2
        or not all(isinstance(q, list) and len(q) == 2 for q in pair)
    ):
        raise DCError("EDGE", "edge_mm 需要两个二维端点")
    line = sh.LineString([[scalar(v, "edge_mm", signed=True) for v in p] for p in pair])
    line = sh.set_precision(line, GRID)
    if (
        line.is_empty
        or not line.length
        or line.bounds[0] != line.bounds[2]
        and line.bounds[1] != line.bounds[3]
    ):
        raise DCError("EDGE", "边界端口必须是水平或竖直的非零线段")
    found = [
        i["id"]
        for i in board["islands"]
        if i["net"] == net
        and i["layer"] == layer
        and i["geometry"].exterior.covers(line)
    ]
    if len(found) != 1:
        raise DCError("EDGE", "电极须完整落在唯一铜岛的外边界上", edge_mm=pair)
    return Contact(line, {"edge_mm": pair, "layer": layer, "net": net}, found[0])


def check_layer(board, config):
    if config["pcb"] not in (board["name"], board["uuid"]):
        raise DCError("PCB", "目标 PCB 不匹配")
    if board["blocked"]:
        errors = [d for d in board["diagnostics"] if d["level"] == "error"]
        raise DCError(
            "BLOCKED",
            "工程存在阻断项 " + ", ".join(d["code"] for d in errors),
            diagnostics=errors,
        )
    net, layer = config["net"], config["layer"]
    if board["outline"] is None:
        raise DCError("OUTLINE", "无可信板框，无法限定铜域")
    if not any(i["net"] == net and i["layer"] == layer for i in board["islands"]):
        raise DCError("NET", "所选网络和层上没有铜箔")
    if any(i["net"] == net and i["layer"] != layer for i in board["islands"]) or any(
        p["net"] == net and p["plated"] for p in board["pads"] + board["vias"]
    ):
        raise DCError("MULTILAYER", "目标网络存在跨层或镀孔路径，超出单层模型")


def domain(board, config):
    options(config)
    check_layer(board, config)
    net, layer = config["net"], config["layer"]
    src, sink = (contact(board, net, layer, config[k]) for k in ("source", "sink"))
    if src.island != sink.island:
        raise DCError(
            "OPEN", "入口与出口分属断开的铜岛", islands=[src.island, sink.island]
        )
    if src.geometry.intersects(sink.geometry):
        raise DCError("SHORT", "入口与出口重合或直接相接，无法定义独立端子")
    probes = {}
    for name, spec in config.get("probes", {}).items():
        if not isinstance(name, str) or not name.strip():
            raise DCError("PORT", "取样点缺少名称")
        probe = pad_contact(board, net, layer, spec)
        if probe.island != src.island:
            raise DCError("PROBE_OPEN", f"取样端 {name} 不在载流铜岛上")
        probes[name] = probe
    series = None
    if "series_shunt" in config:
        s = config["series_shunt"]
        if (
            not isinstance(s, dict)
            or set(s) != {"ohm", "positive", "sense_minus"}
            or src.edge
        ):
            raise DCError("SHUNT", "串联模型需要焊盘入口、ohm、positive 和 sense_minus")
        ohm = scalar(s["ohm"], "ohm")
        if not isinstance(s["sense_minus"], str) or s["sense_minus"] not in probes:
            raise DCError("SHUNT", "负取样点须指向已解析的高阻探针")
        pos = s["positive"]
        if (
            not isinstance(pos, dict)
            or not isinstance(pos.get("net"), str)
            or not pos["net"]
            or pos["net"] == net
        ):
            raise DCError("SHUNT", "串联电阻正端需在独立的非空网络")
        positive = pad_contact(
            board, pos["net"], layer, {k: v for k, v in pos.items() if k != "net"}
        )
        if any(
            x["net"] == pos["net"] and x["layer"] != layer for x in board["islands"]
        ):
            raise DCError("MULTILAYER", "串联正端不支持多层路径")
        series = {
            "ohm": ohm,
            "positive": positive.spec,
            "negative": src.spec,
            "sense_minus": s["sense_minus"],
            "origin": "user_series_model",
        }
    chosen = board["islands"][src.island]["geometry"]
    return Domain(chosen, src, sink, probes, series)
