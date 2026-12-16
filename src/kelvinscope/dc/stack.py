"""多层薄片和轴向孔壁模型。层顺序来自工程，尺度与材料由工况给定。"""

from dataclasses import dataclass
from math import pi

import shapely as sh

from ..geometry import GRID
from .model import Contact, DCError, options, pad_contact, scalar


@dataclass
class SheetModel:
    islands: list
    source: Contact
    sink: Contact
    probes: dict
    layers: dict
    barrels: list
    series: dict | None


def fem_options(cfg):
    base = {
        k: v
        for k, v in cfg.items()
        if k not in ("stackup", "via_plating_um", "via_rho_ohm_m", "engine", "section")
    }
    if cfg.get("engine", "fem") != "fem":
        raise DCError("CONFIG", "多层工况须使用 fem")
    if "stackup" in cfg:
        if "layer" in cfg or "thickness_um" in cfg:
            raise DCError("STACK", "stackup 与单层参数不能混用")
    elif "via_plating_um" in cfg or "via_rho_ohm_m" in cfg:
        raise DCError("STACK", "孔壁参数须配合 stackup")
    options(base, stacked="stackup" in cfg)
    if "section" in cfg:
        section = cfg["section"]
        if (
            not isinstance(section, dict)
            or set(section) != {"axis", "mm"}
            or section["axis"] not in ("x", "y")
        ):
            raise DCError("SECTION", "截面需指定 axis (x 或 y) 和 mm")
        scalar(section["mm"], "section.mm", signed=True)
    return cfg


def layers_for(board, cfg, *, unused=frozenset()):
    if "stackup" not in cfg:
        return {
            cfg["layer"]: {
                "layer": cfg["layer"],
                "z_mm": 0.0,
                "thickness_um": cfg["thickness_um"],
            }
        }
    layers = {}
    stack = cfg["stackup"]
    if not isinstance(stack, list) or len(stack) < 2:
        raise DCError("STACK", "需按从顶到底列出所有铜层")
    for s in stack:
        if (
            not isinstance(s, dict)
            or set(s) != {"layer", "z_mm", "thickness_um"}
            or type(s["layer"]) != int
            or s["layer"] in layers
        ):
            raise DCError("STACK", "每层须提供唯一整数 layer、z_mm 和 thickness_um")
        z = scalar(s["z_mm"], "z_mm", signed=True)
        t = scalar(s["thickness_um"], "thickness_um")
        if layers:
            last = next(reversed(layers.values()))
            if z - last["z_mm"] <= (last["thickness_um"] + t) * 0.0005:
                raise DCError("STACK", "铜层中心深度须递增，铜层不能重叠")
        layers[s["layer"]] = s
    if list(layers) != board["stack"]:
        raise DCError("STACK", f"层序与工程不一致，需 {board['stack']}")
    if board["stack"][0] != 1 or board["stack"][-1] != 2:
        raise DCError("STACK", "物理顺序未明确从顶到底")
    physical = {i["id"]: (i["physical"] or {}).get("zIndex") for i in board["layers"]}
    phys = [physical.get(k) for k in layers]
    present = [v for v in phys if v is not None]
    if (
        any(type(v) != int for v in present)
        or len(present) != len(set(present))
        or (
            present and any(z is None and k not in unused for k, z in zip(layers, phys))
        )
        or present != sorted(present)
    ):
        raise DCError("STACK", "工程铜层物理顺序缺项或冲突")
    if "via_plating_um" in cfg:
        scalar(cfg["via_plating_um"], "via_plating_um")
    if "via_rho_ohm_m" in cfg:
        scalar(cfg["via_rho_ohm_m"], "via_rho_ohm_m")
    return layers


def terminal(board, net, layers, selector, edge_ok=True):
    if not isinstance(selector, dict):
        raise DCError("PORT", "端子应为对象")
    layer = selector.get("layer", next(iter(layers)) if len(layers) == 1 else None)
    if type(layer) != int or layer not in layers:
        raise DCError("PORT", "请明确端子所属铜层 layer")
    spec = {k: v for k, v in selector.items() if k != "layer"}
    if not edge_ok or "edge_mm" not in spec:
        return pad_contact(board, net, layer, spec)
    pair = spec["edge_mm"]
    if (
        len(spec) != 1
        or not isinstance(pair, list)
        or len(pair) != 2
        or not all(isinstance(p, list) and len(p) == 2 for p in pair)
    ):
        raise DCError("EDGE", "edge_mm 需指定两个二维端点")
    line = sh.set_precision(
        sh.LineString([[scalar(x, "edge_mm", signed=True) for x in p] for p in pair]),
        GRID,
    )
    ids = [
        i["id"]
        for i in board["islands"]
        if i["layer"] == layer
        and i["net"] == net
        and i["geometry"].exterior.covers(line)
    ]
    if line.is_empty or line.length <= GRID or len(ids) != 1:
        raise DCError("EDGE", "端口必须完整贴合一段外边界")
    return Contact(line, {"edge_mm": pair, "layer": layer, "net": net}, ids[0])


def barrels(board, cfg, layers, chosen):
    actual = {i["id"]: i for i in chosen}
    objects = {
        p["id"]: p
        for p in board["vias"] + board["pads"]
        if p["plated"] and p["net"] == cfg["net"]
    }
    result = []
    for link in board["links"]:
        if link["net"] != cfg["net"] or not actual.keys() & set(link["islands"]):
            continue
        if "via_plating_um" not in cfg:
            raise DCError("MISSING", "需输入孔壁镀铜厚度 via_plating_um")
        p = objects[link["id"]]
        t = cfg["via_plating_um"] * 0.001
        rho = cfg.get("via_rho_ohm_m", cfg["rho_ohm_m"])
        drill = sh.set_precision(p["drill"], GRID)
        perimeter = drill.length
        if "hole_mm" in p:
            perimeter = pi * p["hole_mm"]
        elif p["raw"]["hole"]["holeType"] == "ROUND":
            perimeter = pi * p["raw"]["hole"]["width"] * 0.0254
        # 成品孔的外向平行曲线截面；圆孔等价于 πt(D+t)。
        if drill.convex_hull.area - drill.area > 1e-8:
            raise DCError("VIA_SHAPE", "非凸孔截面未标定")
        area = t * (perimeter + pi * t)
        if area <= 0:
            raise DCError("VIA_SHAPE", "孔壁有效截面非正", id=p["id"])
        by_layer = {actual[i]["layer"]: i for i in link["islands"] if i in actual}
        if (
            len(by_layer) != len(link["islands"])
            or not set(p["layers"]).issubset(by_layer)
            or not set(by_layer).issubset(layers)
            or any(actual[i]["net"] != p["net"] for i in by_layer.values())
        ):
            raise DCError("VIA_CONTACT", "孔壁接触层不唯一或不完整", id=p["id"])
        contacts = []
        for layer in layers:
            if layer not in by_layer:
                for other in board["islands"]:
                    if other["layer"] == layer and other["geometry"].intersects(
                        drill.boundary
                    ):
                        raise DCError(
                            "VIA_CONTACT",
                            "缺少铜环的层存在孔壁接触，请独立确认",
                            id=p["id"],
                            layer=layer,
                        )
                continue
            i = by_layer[layer]
            if (
                abs(
                    actual[i]["geometry"].boundary.intersection(drill.boundary).length
                    - drill.length
                )
                > 1e-6
            ):
                raise DCError(
                    "VIA_CONTACT", "孔壁圆周接触不完整", id=p["id"], layer=layer
                )
            contacts.append((layer, i))
        result.append(
            {
                "id": p["id"],
                "kind": "VIA" if "hole_mm" in p else "PTH",
                "center_mm": list(drill.centroid.coords[0]),
                "source": p["source"],
                "rim": drill.boundary,
                "area_mm2": area,
                "rho_ohm_m": rho,
                "contacts": contacts,
            }
        )
    return result


def make_model(board, cfg):
    fem_options(cfg)
    if cfg["pcb"] not in (board["name"], board["uuid"]):
        raise DCError("PCB", "目标 PCB 不匹配")
    if board["blocked"]:
        errors = [d for d in board["diagnostics"] if d["level"] == "error"]
        raise DCError(
            "BLOCKED",
            "工程存在阻断项 " + ", ".join(d["code"] for d in errors),
            diagnostics=errors,
        )
    if board["outline"] is None:
        raise DCError("OUTLINE", "缺少有效板框")
    layers = layers_for(board, cfg)
    net = cfg["net"]
    islands = board["islands"]
    if any(i["net"] == net and i["layer"] not in layers for i in islands):
        raise DCError("MULTILAYER", "目标网络含其他铜层，请明确指定 stackup")
    src, sink = (terminal(board, net, layers, cfg[key]) for key in ("source", "sink"))
    region = islands[src.island]["region"]
    if islands[sink.island]["region"] != region:
        raise DCError("OPEN", "端子不在同一物理导电区")
    if src.island == sink.island and src.geometry.intersects(sink.geometry):
        raise DCError("SHORT", "同层两端接触区相交")
    selected = [i for i in islands if i["net"] == net and i["region"] == region]
    probes = {}
    for name, spec in cfg.get("probes", {}).items():
        if not name.strip():
            raise DCError("PORT", "探针缺少名称")
        probe = terminal(board, net, layers, spec, False)
        if islands[probe.island]["region"] != region:
            raise DCError("PROBE_OPEN", f"探针 {name} 断开")
        probes[name] = probe
    s = None
    if "series_shunt" in cfg:
        q = cfg["series_shunt"]
        if (
            not isinstance(q, dict)
            or set(q) != {"ohm", "positive", "sense_minus"}
            or src.edge
        ):
            raise DCError("SHUNT", "需指定串联电阻、正端、负探针与入口焊盘")
        pos = q["positive"]
        if (
            not isinstance(pos, dict)
            or not isinstance(pos.get("net"), str)
            or not pos["net"]
            or pos["net"] == net
            or not isinstance(q["sense_minus"], str)
            or q["sense_minus"] not in probes
        ):
            raise DCError("SHUNT", "正端需为独立网络，负取样点须指向高阻探针")
        plus = terminal(
            board,
            pos["net"],
            layers,
            {k: v for k, v in pos.items() if k != "net"},
            False,
        )
        s = {
            "ohm": scalar(q["ohm"], "ohm"),
            "positive": plus.spec,
            "negative": src.spec,
            "sense_minus": q["sense_minus"],
            "origin": "user_series_model",
        }
    links = barrels(board, cfg, layers, selected)
    if "section" in cfg:
        i = "xy".index(cfg["section"]["axis"])
        cut = cfg["section"]["mm"]
        if not any(
            g["geometry"].bounds[i] < cut < g["geometry"].bounds[i + 2]
            for g in selected
        ):
            raise DCError("SECTION", "截面未穿过铜域")
        for g in (src.geometry, sink.geometry, *(obj["rim"] for obj in links)):
            if g.bounds[i] <= cut <= g.bounds[i + 2]:
                raise DCError("SECTION", "截面经过端子或孔壁，请移动截面")
    return SheetModel(selected, src, sink, probes, layers, links, s)
