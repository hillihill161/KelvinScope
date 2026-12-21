"""受控稳态电热交替求解。

本模块故意与 :mod:`kelvinscope.dc` 分开。首版使用离散热网络表示板、安装结构和
边界，电场部分可以使用内置的电阻元件模型，也可以注入已经完成网格和守恒检查的
电场求解器。这样可以把热耦合的收敛、能量收支和输入证据单独验收。

模块不推断缺失的散热条件，也不会把数值收敛解释为器件安全、载流能力或可投产。
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

SCHEMA = "kelvinscope.electrothermal.1"
PREFLIGHT_SCHEMA = "kelvinscope.electrothermal.preflight.1"


class ElectroThermalError(ValueError):
    """电热输入或受控模型失败。"""

    def __init__(self, code: str, message: str, **context: Any):
        self.code = code
        self.detail = {"code": code, "message": message, **context}
        super().__init__(f"{code} · {message}")


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _positive(value: Any) -> bool:
    return _finite(value) and float(value) > 0


def _nonnegative(value: Any) -> bool:
    return _finite(value) and float(value) >= 0


def _validate_thermal_resistance_boundary(boundary: Mapping[str, Any], *, node: str = "") -> None:
    """检查热阻边界的字段是否互斥且没有含义冲突。"""

    if str(boundary.get("type", "convection")).lower() != "thermal_resistance":
        return
    resistance_names = [
        name
        for name in ("resistance_k_per_w", "thermal_resistance_k_per_w")
        if name in boundary
    ]
    conductance_names = [
        name
        for name in (
            "conductance_w_per_k",
            "conductance",
            "g_w_per_k",
            "h_w_m2k",
            "h_w_per_m2k",
        )
        if name in boundary
    ]
    if len(resistance_names) > 1:
        first, second = resistance_names[:2]
        if boundary[first] != boundary[second]:
            raise ElectroThermalError(
                "THERMAL_BOUNDARY",
                "thermal_resistance 边界的热阻别名值不一致",
                node=node,
                fields=resistance_names,
            )
    if resistance_names and conductance_names:
        raise ElectroThermalError(
            "THERMAL_BOUNDARY",
            "thermal_resistance 边界不能同时提供热阻和导热/对流参数",
            node=node,
            resistance_fields=resistance_names,
            conductance_fields=conductance_names,
        )


def _source(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    value = item.get("source")
    return dict(value) if isinstance(value, Mapping) else None


def _has_number(item: Any, *names: str) -> bool:
    return isinstance(item, Mapping) and any(_finite(item.get(name)) for name in names)


def _value(item: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in item:
            return item[name]
    return default


def _diag(code: str, message: str, *, severity: str = "error", **context: Any) -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": message, **context}


def check_inputs(config: Mapping[str, Any] | None, *, electrical_solver: Callable | None = None) -> dict[str, Any]:
    """检查稳态电热所需输入。

    ``ready`` 为真才允许定量迭代。空列表是对“没有该类热源”的显式声明，缺少字段
    则仍然属于缺项。来源缺失会阻断严格的首版验收，同时给出可控假设方案。
    """

    missing: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    assumptions: list[str] = []
    provided: dict[str, dict[str, Any]] = {}
    cfg = config if isinstance(config, Mapping) else {}

    def require(condition: bool, code: str, message: str, *, context: Mapping[str, Any] | None = None) -> None:
        if not condition:
            missing.append(code)
            diagnostics.append(_diag(code, message, **(dict(context) if context else {})))

    def source_required(item: Any, code: str, label: str) -> None:
        if _source(item) is None:
            diagnostics.append(_diag(code, f"{label} 缺少可追溯来源", severity="error"))
            missing.append(code)

    material = cfg.get("material")
    require(isinstance(material, Mapping), "MATERIAL", "缺少 material 材料数据")
    if isinstance(material, Mapping):
        rho = _value(material, "rho_ohm_m", "resistivity_ohm_m")
        alpha = _value(material, "temperature_coefficient_per_c", "alpha_per_c", "tempco_per_c")
        require(_positive(rho), "MATERIAL_RESISTIVITY", "缺少正的材料电阻率 rho_ohm_m")
        require(_finite(alpha), "MATERIAL_TEMP_COEFFICIENT", "缺少材料电阻率温度系数 alpha_per_c")
        if _positive(rho):
            provided["material.resistivity"] = {"value": float(rho), "unit": "ohm_m", "source": _source(material)}
        if _finite(alpha):
            provided["material.temperature_coefficient"] = {"value": float(alpha), "unit": "1/K", "source": _source(material)}
        source_required(material, "MATERIAL_SOURCE", "材料电阻率和温度系数")

    copper = cfg.get("copper")
    require(isinstance(copper, Mapping), "COPPER", "缺少 copper 铜箔数据")
    if isinstance(copper, Mapping):
        thickness = _value(copper, "thickness_um", "thickness_micrometre", "thickness_micrometer")
        require(_positive(thickness), "COPPER_THICKNESS", "缺少正的铜厚 thickness_um")
        if _positive(thickness):
            provided["copper.thickness"] = {"value": float(thickness), "unit": "um", "source": _source(copper)}
        source_required(copper, "COPPER_SOURCE", "铜厚")

    shunts = cfg.get("shunts")
    require(isinstance(shunts, list), "SHUNT_HEAT", "需要 shunts 列表，显式列出分流器发热或 []")
    if isinstance(shunts, list):
        for index, shunt in enumerate(shunts):
            ok = isinstance(shunt, Mapping) and bool(str(shunt.get("id", "")).strip()) and bool(
                str(shunt.get("region", "")).strip()
            )
            has_heat = _has_number(shunt, "power_w") or (
                _has_number(shunt, "current_a") and _has_number(shunt, "resistance_ohm", "r_ohm")
            )
            require(ok and has_heat, "SHUNT_HEAT", f"shunts[{index}] 缺少 id、region 或可计算的发热功率")
            if ok and has_heat:
                source_required(shunt, f"SHUNT_SOURCE_{index}", f"分流器 {shunt['id']} 发热")

    components = cfg.get("components")
    require(isinstance(components, list), "COMPONENT_HEAT", "需要 components 列表，显式列出元件热源或 []")
    if isinstance(components, list):
        for index, component in enumerate(components):
            ok = isinstance(component, Mapping) and bool(str(component.get("id", "")).strip()) and bool(
                str(component.get("region", "")).strip()
            ) and _nonnegative(_value(component, "heat_w", "power_w"))
            require(ok, "COMPONENT_HEAT", f"components[{index}] 缺少 id、region 或非负 heat_w")
            if ok:
                source_required(component, f"COMPONENT_SOURCE_{index}", f"元件 {component['id']} 热源")

    thermal = cfg.get("thermal")
    require(isinstance(thermal, Mapping), "THERMAL_MODEL", "缺少 thermal 热模型")
    if isinstance(thermal, Mapping):
        nodes = thermal.get("nodes")
        edges = thermal.get("edges")
        boundaries = thermal.get("boundaries")
        require(isinstance(nodes, list) and bool(nodes), "THERMAL_NODES", "thermal.nodes 不能为空")
        require(isinstance(edges, list), "THERMAL_EDGES", "thermal.edges 需要列表")
        require(isinstance(boundaries, list) and bool(boundaries), "THERMAL_BOUNDARY", "需要至少一个散热边界")
        if isinstance(boundaries, list) and boundaries:
            for index, boundary in enumerate(boundaries):
                if not isinstance(boundary, Mapping):
                    diagnostics.append(_diag("THERMAL_BOUNDARY", f"thermal.boundaries[{index}] 不是对象"))
                    continue
                source_required(boundary, f"THERMAL_BOUNDARY_SOURCE_{index}", f"散热边界 {index}")
        board = thermal.get("board", cfg.get("board"))
        mounting = thermal.get("mounting", cfg.get("mounting_structure"))
        require(isinstance(board, Mapping), "BOARD_STRUCTURE", "缺少板结构 thermal.board")
        require(isinstance(mounting, Mapping), "MOUNTING_STRUCTURE", "缺少安装结构 thermal.mounting")
        if isinstance(board, Mapping):
            source_required(board, "BOARD_STRUCTURE_SOURCE", "板结构")
        if isinstance(mounting, Mapping):
            source_required(mounting, "MOUNTING_STRUCTURE_SOURCE", "安装结构")
    else:
        # 热模型整体缺失时仍列出可执行的逐项补齐清单。
        for code, message in (
            ("THERMAL_NODES", "缺少 thermal.nodes 热节点"),
            ("THERMAL_EDGES", "缺少 thermal.edges 热连接"),
            ("THERMAL_BOUNDARY", "缺少散热边界"),
            ("BOARD_STRUCTURE", "缺少板结构"),
            ("MOUNTING_STRUCTURE", "缺少安装结构"),
        ):
            missing.append(code)
            diagnostics.append(_diag(code, message))

    ambient = cfg.get("ambient")
    require(isinstance(ambient, Mapping) and _finite(ambient.get("temperature_c")), "AMBIENT", "缺少环境温度 ambient.temperature_c")
    if isinstance(ambient, Mapping) and _finite(ambient.get("temperature_c")):
        provided["ambient"] = {"value": float(ambient["temperature_c"]), "unit": "degC", "source": _source(ambient)}
        source_required(ambient, "AMBIENT_SOURCE", "环境温度")

    measurements = cfg.get("temperature_measurements", cfg.get("measurements"))
    require(isinstance(measurements, list) and bool(measurements), "TEMPERATURE_MEASUREMENT", "需要可用于对照的温度测量列表")
    if isinstance(measurements, list):
        for index, measurement in enumerate(measurements):
            ok = isinstance(measurement, Mapping) and bool(str(measurement.get("region", "")).strip()) and _finite(
                _value(measurement, "temperature_c", "value_c")
            )
            require(ok, "TEMPERATURE_MEASUREMENT", f"temperature_measurements[{index}] 缺少 region 或温度值")
            if ok:
                source_required(measurement, f"MEASUREMENT_SOURCE_{index}", f"温度测量 {measurement['region']}")

    mesh = cfg.get("mesh")
    require(isinstance(mesh, Mapping) and bool(mesh), "MESH", "需要 mesh 网格摘要和单位")
    if isinstance(mesh, Mapping) and not any(
        _positive(mesh.get(key)) for key in ("element_size_mm", "step_mm", "elements", "nodes")
    ):
            diagnostics.append(_diag("MESH", "mesh 缺少可复查的步长、单元数或节点数"))
            missing.append("MESH")

    electrical = cfg.get("electrical")
    if electrical_solver is None:
        require(isinstance(electrical, Mapping), "ELECTRICAL_MODEL", "缺少 electrical 电场模型")
        if isinstance(electrical, Mapping):
            elements = electrical.get("elements", electrical.get("resistors"))
            require(isinstance(elements, list) and bool(elements), "ELECTRICAL_ELEMENTS", "需要 electrical.elements 电阻/电场损耗列表")
    else:
        provided["electrical.solver"] = {"value": getattr(electrical_solver, "__name__", type(electrical_solver).__name__), "source": "runtime callback"}

    # 温度参考值可由材料、顶层设置或环境温度提供。缺失时使用环境温度，并明确记为假设。
    if (
        isinstance(material, Mapping)
        and not _finite(_value(material, "reference_temperature_c", "reference_temperature"))
        and not _finite(cfg.get("reference_temperature_c"))
    ):
        assumptions.append("材料参考温度未单独提供，使用环境温度作为参考温度")

    # 去重但保留首个出现位置，便于 UI 定位。
    missing = list(dict.fromkeys(missing))
    ready = not missing and not any(d["severity"] == "error" for d in diagnostics)
    plan = [
        "补齐材料电阻率、温度系数、铜厚和每项来源后重新执行输入门禁",
        "在隔离副本中确认板结构、安装结构、网格和同版热边界",
        "用热电偶、热像仪或贴片传感器记录与模型区域一致的稳态温度，并保留不确定度和测试条件",
        "先通过能量收支、边界敏感性和温度对照验收，再讨论模型适用范围",
    ]
    limitations = [
        "本模型是受控稳态直流交替迭代，不覆盖瞬态、PWM、交流阻抗或三维流体散热",
        "数值收敛和能量守恒不能替代实板测温，也不构成器件安全、载流能力或产品可投产结论",
    ]
    return {
        "schema": PREFLIGHT_SCHEMA,
        "ready": ready,
        "missing": missing,
        "diagnostics": diagnostics,
        "provided": provided,
        "assumptions": assumptions,
        "controlled_assumption_plan": plan,
        "acceptance_plan": plan,
        "limitations": limitations,
    }


validate_inputs = check_inputs
preflight_inputs = check_inputs


def _reference_temperature(config: Mapping[str, Any]) -> float:
    material = config.get("material", {})
    ambient = config.get("ambient", {})
    return float(
        _value(
            material,
            "reference_temperature_c",
            "reference_temperature",
            default=_value(config, "reference_temperature_c", default=_value(ambient, "temperature_c", default=25.0)),
        )
    )


def _temperature_coefficient(config: Mapping[str, Any]) -> float:
    material = config.get("material", {})
    value = _value(material, "temperature_coefficient_per_c", "alpha_per_c", "tempco_per_c")
    if not _finite(value):
        raise ElectroThermalError("MATERIAL_TEMP_COEFFICIENT", "温度系数缺失或不是有限数")
    return float(value)


def _nodes(config: Mapping[str, Any]) -> tuple[list[str], dict[str, dict[str, Any]]]:
    thermal = config.get("thermal", {})
    raw = thermal.get("nodes", []) if isinstance(thermal, Mapping) else []
    ids: list[str] = []
    details: dict[str, dict[str, Any]] = {}
    for item in raw:
        if isinstance(item, str):
            node_id = item
            detail = {"id": item}
        elif isinstance(item, Mapping):
            node_id = str(item.get("id", item.get("name", ""))).strip()
            detail = dict(item)
        else:
            continue
        if node_id and node_id not in details:
            ids.append(node_id)
            details[node_id] = detail
    if not ids:
        raise ElectroThermalError("THERMAL_NODES", "热网络没有有效节点")
    return ids, details


def _edges(config: Mapping[str, Any], index: Mapping[str, int]) -> list[tuple[int, int, float, dict[str, Any]]]:
    thermal = config.get("thermal", {})
    raw = thermal.get("edges", []) if isinstance(thermal, Mapping) else []
    result = []
    for edge in raw:
        if not isinstance(edge, Mapping):
            raise ElectroThermalError("THERMAL_EDGE", "热网络边不是对象")
        a = str(_value(edge, "from", "node_a", "a", default="")).strip()
        b = str(_value(edge, "to", "node_b", "b", default="")).strip()
        g = _value(edge, "conductance_w_per_k", "conductance", "g_w_per_k")
        if a not in index or b not in index or a == b or not _positive(g):
            raise ElectroThermalError("THERMAL_EDGE", "热网络边需要两个不同节点和正的 W/K 导热系数", edge=dict(edge))
        result.append((index[a], index[b], float(g), dict(edge)))
    return result


def _boundary_data(config: Mapping[str, Any], index: Mapping[str, int]) -> tuple[dict[int, float], list[tuple[int, float, float, dict[str, Any]]]]:
    thermal = config.get("thermal", {})
    ambient = config.get("ambient", {})
    default_ambient = float(_value(ambient, "temperature_c", default=25.0))
    fixed: dict[int, float] = {}
    conductance: list[tuple[int, float, float, dict[str, Any]]] = []
    for boundary in thermal.get("boundaries", []) if isinstance(thermal, Mapping) else []:
        if not isinstance(boundary, Mapping):
            raise ElectroThermalError("THERMAL_BOUNDARY", "散热边界不是对象")
        node = str(_value(boundary, "node", "region", default="")).strip()
        if node not in index:
            raise ElectroThermalError("THERMAL_BOUNDARY", f"边界节点 {node!r} 不在热网络")
        kind = str(boundary.get("type", "convection")).lower()
        if kind in {"fixed", "fixed_temperature", "dirichlet"}:
            temperature = _value(boundary, "temperature_c", "temperature", default=default_ambient)
            if not _finite(temperature):
                raise ElectroThermalError("THERMAL_BOUNDARY", "固定温度边界需要有限温度")
            if index[node] in fixed and not math.isclose(fixed[index[node]], float(temperature), rel_tol=0, abs_tol=1e-12):
                raise ElectroThermalError("THERMAL_BOUNDARY", f"节点 {node} 存在冲突的固定温度边界")
            fixed[index[node]] = float(temperature)
            continue
        if kind not in {"convection", "conductance", "thermal_resistance"}:
            raise ElectroThermalError("THERMAL_BOUNDARY", f"不支持的热边界类型 {kind}")
        _validate_thermal_resistance_boundary(boundary, node=node)
        g = None
        resistance_name = next(
            (
                name
                for name in ("resistance_k_per_w", "thermal_resistance_k_per_w")
                if name in boundary
            ),
            None,
        )
        if kind == "thermal_resistance" and resistance_name is not None:
            resistance = boundary[resistance_name]
            if not _positive(resistance):
                raise ElectroThermalError(
                    "THERMAL_BOUNDARY",
                    "热阻需要有限且严格为正",
                    node=node,
                    resistance_k_per_w=resistance,
                )
            g = 1.0 / float(resistance)
            if not _finite(g):
                raise ElectroThermalError(
                    "THERMAL_BOUNDARY",
                    "热阻换算后的导热系数不是有限数",
                    node=node,
                    resistance_k_per_w=resistance,
                )
        if g is None:
            g = _value(boundary, "conductance_w_per_k", "conductance", "g_w_per_k")
        if not _positive(g):
            h = _value(boundary, "h_w_m2k", "h_w_per_m2k")
            area = _value(boundary, "area_m2")
            if _positive(h) and _positive(area):
                g = float(h) * float(area)
        temperature = _value(boundary, "ambient_temperature_c", "temperature_c", "ambient_c", default=default_ambient)
        if not _positive(g) or not _finite(temperature):
            raise ElectroThermalError("THERMAL_BOUNDARY", "对流边界需要正的 conductance 或 h×area，以及有限环境温度")
        conductance.append((index[node], float(g), float(temperature), dict(boundary)))
    return fixed, conductance


def _solve_thermal(config: Mapping[str, Any], powers: Mapping[str, float]) -> dict[str, Any]:
    ids, _ = _nodes(config)
    index = {node: i for i, node in enumerate(ids)}
    edge_data = _edges(config, index)
    fixed, boundaries = _boundary_data(config, index)
    n = len(ids)
    matrix = np.zeros((n, n), dtype=float)
    rhs = np.zeros(n, dtype=float)
    for region, power in powers.items():
        if region not in index:
            raise ElectroThermalError("THERMAL_SOURCE_REGION", f"热源区域 {region!r} 不在 thermal.nodes")
        if not _finite(power):
            raise ElectroThermalError("THERMAL_SOURCE", f"区域 {region!r} 热源不是有限数")
        rhs[index[region]] += float(power)
    for a, b, g, _ in edge_data:
        matrix[a, a] += g
        matrix[b, b] += g
        matrix[a, b] -= g
        matrix[b, a] -= g
    for node, g, temperature, _ in boundaries:
        matrix[node, node] += g
        rhs[node] += g * temperature

    if not fixed and not boundaries:
        raise ElectroThermalError("THERMAL_UNBOUNDED", "没有固定温度或对流/导热散热边界")
    fixed_indices = sorted(fixed)
    free = [i for i in range(n) if i not in fixed]
    temperatures = np.zeros(n, dtype=float)
    for node, temperature in fixed.items():
        temperatures[node] = temperature
    try:
        if free:
            sub = matrix[np.ix_(free, free)]
            sub_rhs = rhs[free]
            if fixed_indices:
                sub_rhs = sub_rhs - matrix[np.ix_(free, fixed_indices)] @ temperatures[fixed_indices]
            temperatures[free] = np.linalg.solve(sub, sub_rhs)
    except np.linalg.LinAlgError as exc:
        raise ElectroThermalError("THERMAL_SINGULAR", "热网络没有唯一稳态温度", matrix_rank=int(np.linalg.matrix_rank(matrix))) from exc
    if not np.all(np.isfinite(temperatures)):
        raise ElectroThermalError("THERMAL_NONFINITE", "热场出现非有限温度")

    # 记录边界带走的热量。固定温度边界由节点热平衡残差给出：P + ΣG_ij(T_j - T_i) - G_conv(T_i - T_inf) = rhs - M·T。
    fluxes: list[dict[str, Any]] = []
    for node, temperature in fixed.items():
        flux = float(rhs[node] - matrix[node] @ temperatures)
        fluxes.append({"node": ids[node], "type": "fixed_temperature", "power_w": flux})
    for node, conductance_value, ambient_temperature, detail in boundaries:
        flux = conductance_value * (float(temperatures[node]) - ambient_temperature)
        fluxes.append({"node": ids[node], "type": detail.get("type", "convection"), "power_w": flux})
    generated = float(sum(float(value) for value in powers.values()))
    removed = float(sum(item["power_w"] for item in fluxes))
    return {
        "temperatures_c": {node: float(temperatures[i]) for i, node in enumerate(ids)},
        "boundary_fluxes": fluxes,
        "generated_power_w": generated,
        "boundary_removed_power_w": removed,
        "energy_balance_error_w": generated - removed,
        "matrix_shape": [n, n],
        "mesh": copy.deepcopy(config.get("mesh", {})),
    }


def _fixed_heat(config: Mapping[str, Any]) -> dict[str, float]:
    heat: dict[str, float] = {}
    for item in config.get("shunts", []) or []:
        if not isinstance(item, Mapping):
            continue
        region = str(item.get("region", "")).strip()
        power = _value(item, "power_w")
        if not _finite(power):
            current = _value(item, "current_a")
            resistance = _value(item, "resistance_ohm", "r_ohm")
            if _finite(current) and _positive(resistance):
                power = float(current) ** 2 * float(resistance)
        if region and _finite(power):
            heat[region] = heat.get(region, 0.0) + float(power)
    for item in config.get("components", []) or []:
        if not isinstance(item, Mapping):
            continue
        region = str(item.get("region", "")).strip()
        power = _value(item, "heat_w", "power_w")
        if region and _finite(power):
            heat[region] = heat.get(region, 0.0) + float(power)
    thermal = config.get("thermal", {})
    if isinstance(thermal, Mapping):
        for item in thermal.get("sources", []) or []:
            if isinstance(item, Mapping):
                region = str(item.get("region", "")).strip()
                power = _value(item, "power_w", "heat_w")
                if region and _finite(power):
                    heat[region] = heat.get(region, 0.0) + float(power)
    return heat


def _default_electrical(config: Mapping[str, Any], temperatures: Mapping[str, float]) -> dict[str, Any]:
    electrical = config.get("electrical", {})
    elements = electrical.get("elements", electrical.get("resistors", [])) if isinstance(electrical, Mapping) else []
    material = config.get("material", {})
    global_alpha = _temperature_coefficient(config)
    reference = _reference_temperature(config)
    powers: dict[str, float] = {}
    resistances: dict[str, float] = {}
    resistivities: dict[str, float] = {}
    input_power = 0.0
    for element in elements:
        if not isinstance(element, Mapping):
            raise ElectroThermalError("ELECTRICAL_ELEMENT", "电场元件不是对象")
        element_id = str(element.get("id", "")).strip() or f"element_{len(resistances)}"
        region = str(element.get("region", "")).strip()
        if not region:
            raise ElectroThermalError("ELECTRICAL_ELEMENT", f"{element_id} 缺少热源区域")
        temp = float(temperatures.get(region, temperatures.get("board", reference)))
        alpha = _value(element, "temperature_coefficient_per_c", "alpha_per_c", default=global_alpha)
        tref = _value(element, "reference_temperature_c", "reference_temperature", default=reference)
        resistance = _value(element, "resistance_ohm", "r_ohm")
        if not _positive(resistance):
            rho = _value(element, "rho_ohm_m", default=_value(material, "rho_ohm_m", "resistivity_ohm_m"))
            length_mm = _value(element, "length_mm")
            width_mm = _value(element, "width_mm")
            thickness_um = _value(element, "thickness_um", default=_value(config.get("copper", {}), "thickness_um"))
            if _positive(rho) and _positive(length_mm) and _positive(width_mm) and _positive(thickness_um):
                resistance = float(rho) * float(length_mm) / 1000 / (float(width_mm) / 1000 * float(thickness_um) / 1e6)
        if not _positive(resistance) or not _finite(alpha) or not _finite(tref):
            raise ElectroThermalError("ELECTRICAL_ELEMENT", f"{element_id} 缺少正电阻或有限温度系数")
        rho_ref = _value(element, "rho_ohm_m", default=_value(material, "rho_ohm_m", "resistivity_ohm_m"))
        if _positive(rho_ref):
            resistivities[element_id] = float(rho_ref) * (1.0 + float(alpha) * (temp - float(tref)))
        resistance = float(resistance) * (1.0 + float(alpha) * (temp - float(tref)))
        if not _positive(resistance):
            raise ElectroThermalError("THERMAL_RUNAWAY", f"{element_id} 温度导致电阻非正", resistance_ohm=resistance, temperature_c=temp)
        if _finite(element.get("current_a")):
            current = float(element["current_a"])
            power = current * current * resistance
        elif _finite(element.get("voltage_v")):
            voltage = float(element["voltage_v"])
            power = voltage * voltage / resistance
        elif _finite(element.get("power_w")):
            power = float(element["power_w"])
        else:
            raise ElectroThermalError("ELECTRICAL_ELEMENT", f"{element_id} 缺少 current_a、voltage_v 或 power_w")
        if not _nonnegative(power):
            raise ElectroThermalError("ELECTRICAL_POWER", f"{element_id} 功率必须非负")
        powers[region] = powers.get(region, 0.0) + power
        resistances[element_id] = resistance
        input_power += power
    return {
        "power_by_region_w": powers,
        "resistance_ohm": resistances,
        "resistivity_ohm_m": resistivities,
        "input_power_w": input_power,
        "dissipated_power_w": input_power,
        "electrical_energy_error_w": input_power - input_power,
        "diagnostics": [],
    }


def _call_electrical_solver(solver: Callable, temperatures: Mapping[str, float], config: Mapping[str, Any]) -> dict[str, Any]:
    try:
        value = solver(dict(temperatures), config)
    except TypeError as first:
        try:
            value = solver(dict(temperatures))
        except TypeError:
            raise first
    if not isinstance(value, Mapping):
        raise ElectroThermalError("ELECTRICAL_SOLVER", "电场求解器必须返回对象")
    powers = _value(value, "power_by_region_w", "power_w", "loss_w", default={})
    if not isinstance(powers, Mapping):
        raise ElectroThermalError("ELECTRICAL_SOLVER", "电场结果缺少区域功率映射")
    powers = {str(k): float(v) for k, v in powers.items() if _finite(v)}
    total = float(sum(powers.values()))
    input_power = _value(value, "input_power_w", default=total)
    dissipated = _value(value, "dissipated_power_w", "loss_power_w", default=total)
    if not _finite(input_power) or not _finite(dissipated):
        raise ElectroThermalError("ELECTRICAL_SOLVER", "电场输入功率或损耗不是有限数")
    return {
        "power_by_region_w": powers,
        "resistance_ohm": dict(_value(value, "resistance_ohm", "resistances_ohm", default={})),
        "resistivity_ohm_m": dict(_value(value, "resistivity_ohm_m", "resistivities_ohm_m", default={})),
        "input_power_w": float(input_power),
        "dissipated_power_w": float(dissipated),
        "electrical_energy_error_w": float(input_power) - float(dissipated),
        "diagnostics": list(value.get("diagnostics", [])) if isinstance(value.get("diagnostics", []), list) else [],
    }


def make_dc_electrical_solver(board: Mapping[str, Any], settings: Mapping[str, Any], *, region: str = "board") -> Callable:
    """把现有单层直流求解器适配成电热迭代的电场回调。

    回调每轮按材料温度更新 ``rho_ohm_m``，调用 :func:`dc.solve_board`，并只返回
    功率、电阻和守恒摘要。直流完整场仍由调用方单独保存，电热输出不会覆盖它。
    """

    from .dc.solve import solve_board

    base_settings = copy.deepcopy(dict(settings))

    def solve_at_temperature(temperatures: Mapping[str, float], config: Mapping[str, Any]) -> dict[str, Any]:
        material = config.get("material", {})
        rho_ref = _value(material, "rho_ohm_m", "resistivity_ohm_m")
        alpha = _value(material, "temperature_coefficient_per_c", "alpha_per_c", "tempco_per_c")
        if not _positive(rho_ref) or not _finite(alpha):
            raise ElectroThermalError("MATERIAL_TEMP_COEFFICIENT", "直流适配器缺少材料电阻率或温度系数")
        reference = _reference_temperature(config)
        temperature = float(temperatures.get(region, reference))
        adjusted = copy.deepcopy(base_settings)
        adjusted["rho_ohm_m"] = float(rho_ref) * (1.0 + float(alpha) * (temperature - reference))
        if not _positive(adjusted["rho_ohm_m"]):
            raise ElectroThermalError("THERMAL_RUNAWAY", "温度更新后直流电阻率非正", temperature_c=temperature)
        result = solve_board(dict(board), adjusted)
        levels = result.get("levels") or []
        if not levels:
            raise ElectroThermalError("ELECTRICAL_SOLVER", "直流适配器没有返回网格层结果")
        level = levels[-1]
        resistance = float(level["r_ohm"])
        power = float(level.get("copper_power_w", resistance * float(adjusted["current_a"]) ** 2))
        return {
            "power_by_region_w": {region: power},
            "resistance_ohm": {str(adjusted.get("net", region)): resistance},
            "resistivity_ohm_m": {str(adjusted.get("net", region)): float(adjusted["rho_ohm_m"])},
            "input_power_w": power,
            "dissipated_power_w": power,
            "diagnostics": [{"source": "kelvinscope.dc.solve_board", "status": result.get("status")}],
        }

    return solve_at_temperature


def _relative_change(current: Mapping[str, float], previous: Mapping[str, float] | None) -> float:
    if previous is None:
        return 0.0
    keys = set(current) | set(previous)
    return max(
        (abs(float(current.get(key, 0.0)) - float(previous.get(key, 0.0))) / max(abs(float(previous.get(key, 0.0))), 1e-30) for key in keys),
        default=0.0,
    )


def _power_change(current: float, previous: float | None) -> float:
    if previous is None:
        return 0.0
    return abs(current - previous) / max(abs(previous), 1e-30)


def compare_temperatures(result: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
    """将最终热场与实测温度逐点对照。"""

    measurements = config.get("temperature_measurements", config.get("measurements"))
    if not isinstance(measurements, list) or not measurements:
        return {"status": "blocked_missing_measurements", "comparisons": [], "summary": {}}
    temperatures = result.get("temperatures_c", {})
    rows = []
    for measurement in measurements:
        if not isinstance(measurement, Mapping):
            continue
        region = str(measurement.get("region", "")).strip()
        measured = _value(measurement, "temperature_c", "value_c")
        predicted = temperatures.get(region)
        if not _finite(measured) or not _finite(predicted):
            rows.append({"region": region, "status": "missing_model_region", "measured_c": measured, "predicted_c": predicted})
            continue
        delta = float(predicted) - float(measured)
        uncertainty = _value(measurement, "uncertainty_c", "tolerance_c")
        within = bool(_finite(uncertainty) and abs(delta) <= float(uncertainty)) if _finite(uncertainty) else None
        rows.append({
            "region": region,
            "status": "compared",
            "measured_c": float(measured),
            "predicted_c": float(predicted),
            "delta_c": delta,
            "absolute_error_c": abs(delta),
            "uncertainty_c": float(uncertainty) if _finite(uncertainty) else None,
            "within_uncertainty": within,
            "source": _source(measurement),
        })
    valid = [row for row in rows if row["status"] == "compared"]
    return {
        "status": "compared" if valid else "blocked_missing_model_region",
        "comparisons": rows,
        "summary": {
            "count": len(valid),
            "max_absolute_error_c": max((row["absolute_error_c"] for row in valid), default=None),
            "rmse_c": math.sqrt(sum(row["delta_c"] ** 2 for row in valid) / len(valid)) if valid else None,
            "within_uncertainty_count": sum(row["within_uncertainty"] is True for row in valid),
        },
    }


def run_electrothermal(
    config: Mapping[str, Any],
    *,
    electrical_solver: Callable | None = None,
    output_dir: str | Path | None = None,
    perform_sensitivity: bool = True,
    initial_temperature_c: Mapping[str, float] | float | None = None,
) -> dict[str, Any]:
    """运行受控稳态电热交替迭代。

    返回对象始终含有 ``preflight``。输入不齐时返回 ``status=blocked``，不调用热场或
    电场定量求解。所有结果都带有温度、电阻、功率和能量停止信息。
    """

    if not isinstance(config, Mapping):
        config = {}
    preflight = check_inputs(config, electrical_solver=electrical_solver)
    base = {
        "schema": SCHEMA,
        "status": "blocked",
        "preflight": preflight,
        "model_boundary": {
            "scope": "controlled steady DC electrothermal alternating iteration",
            "electrical": "injected field solver or lumped resistor loss model",
            "thermal": "steady linear thermal network with fixed/conductive boundaries",
            "safety_claim": False,
            "production_claim": False,
        },
        "iterations": [],
        "temperatures_c": {},
        "resistance_ohm": {},
        "total_power_w": None,
        "energy": {},
        "temperature_comparison": {"status": "blocked"},
        "boundary_sensitivity": {"status": "not_run"},
        "input_summary": {
            "material": copy.deepcopy(config.get("material", {})),
            "copper": copy.deepcopy(config.get("copper", {})),
            "shunts": copy.deepcopy(config.get("shunts", [])),
            "components": copy.deepcopy(config.get("components", [])),
            "mesh": copy.deepcopy(config.get("mesh", {})),
            "electrical": copy.deepcopy(config.get("electrical", {})),
            "thermal": copy.deepcopy(config.get("thermal", {})),
            "ambient": copy.deepcopy(config.get("ambient", {})),
            "temperature_measurements": copy.deepcopy(
                config.get("temperature_measurements", config.get("measurements", []))
            ),
        },
        "limitations": list(preflight.get("limitations", [])),
    }
    if not preflight["ready"]:
        base["stop_reason"] = "input_incomplete"
        base["acceptance_plan"] = preflight["acceptance_plan"]
        if output_dir is not None:
            write_results(output_dir, base)
        return base

    ambient = float(config["ambient"]["temperature_c"])
    ids, _ = _nodes(config)
    initial = (
        config.get("initial_temperature_c", ambient)
        if initial_temperature_c is None
        else initial_temperature_c
    )
    if isinstance(initial, Mapping):
        temperatures = {node: float(initial.get(node, ambient)) for node in ids}
    else:
        if not _finite(initial):
            raise ElectroThermalError("INITIAL_TEMPERATURE", "初始温度不是有限数")
        temperatures = {node: float(initial) for node in ids}
    solver_cfg = config.get("solver", {}) if isinstance(config.get("solver", {}), Mapping) else {}
    max_iterations = int(_value(solver_cfg, "max_iterations", default=config.get("max_iterations", 100)))
    if max_iterations < 1:
        raise ElectroThermalError("SOLVER_CONFIG", "max_iterations 必须为正整数")
    temp_tol = float(_value(solver_cfg, "temperature_tolerance_c", default=config.get("temperature_tolerance_c", 1e-4)))
    resistance_tol = float(_value(solver_cfg, "resistance_tolerance_rel", default=config.get("resistance_tolerance_rel", 1e-5)))
    power_tol = float(_value(solver_cfg, "power_tolerance_rel", default=config.get("power_tolerance_rel", 1e-5)))
    energy_tol = float(_value(solver_cfg, "energy_tolerance_w", default=config.get("energy_tolerance_w", 1e-8)))
    energy_tol_rel = float(_value(solver_cfg, "energy_tolerance_rel", default=config.get("energy_tolerance_rel", 1e-6)))
    relaxation = float(_value(solver_cfg, "relaxation", default=config.get("relaxation", 1.0)))
    divergence_factor = float(_value(solver_cfg, "divergence_factor", default=config.get("divergence_factor", 2.0)))
    max_temperature = float(_value(solver_cfg, "max_temperature_c", default=config.get("max_temperature_c", 1e6)))
    if (
        not 0 < relaxation <= 1
        or temp_tol < 0
        or resistance_tol < 0
        or power_tol < 0
        or energy_tol < 0
        or energy_tol_rel < 0
    ):
        raise ElectroThermalError("SOLVER_CONFIG", "收敛阈值和 relaxation 不合法")

    fixed_heat = _fixed_heat(config)
    solver = electrical_solver or _default_electrical
    previous_resistance: dict[str, float] | None = None
    previous_power: float | None = None
    previous_temp_delta: float | None = None
    growth_count = 0
    status = "nonconverged"
    stop_reason = "max_iterations"
    last_electrical: dict[str, Any] | None = None
    last_thermal: dict[str, Any] | None = None

    for iteration in range(1, max_iterations + 1):
        try:
            electrical = _default_electrical(config, temperatures) if solver is _default_electrical else _call_electrical_solver(solver, temperatures, config)
            electrical_power = dict(electrical["power_by_region_w"])
            for region, power in fixed_heat.items():
                electrical_power[region] = electrical_power.get(region, 0.0) + power
            thermal = _solve_thermal(config, electrical_power)
        except ElectroThermalError as exc:
            status = "diverged" if exc.code in {"THERMAL_RUNAWAY", "THERMAL_NONFINITE"} else "failed"
            stop_reason = exc.code
            base["diagnostics"] = [exc.detail]
            break
        raw_temperatures = thermal["temperatures_c"]
        updated = {
            node: temperatures[node] + relaxation * (float(raw_temperatures[node]) - temperatures[node]) for node in ids
        }
        temp_delta = max(abs(updated[node] - temperatures[node]) for node in ids)
        resistance_delta = _relative_change(electrical.get("resistance_ohm", {}), previous_resistance)
        total_power = float(sum(electrical_power.values()))
        power_delta = _power_change(total_power, previous_power)
        electrical_error = float(electrical.get("electrical_energy_error_w", 0.0))
        thermal_error = float(thermal.get("energy_balance_error_w", 0.0))
        energy_error = max(abs(electrical_error), abs(thermal_error))
        fixed_heat_power = float(sum(fixed_heat.values()))
        energy_limit = energy_tol + energy_tol_rel * max(
            abs(float(electrical.get("input_power_w", 0.0))),
            abs(float(thermal.get("generated_power_w", 0.0))),
            abs(float(thermal.get("boundary_removed_power_w", 0.0))),
            1.0,
        )
        record = {
            "iteration": iteration,
            "temperatures_c": dict(updated),
            "max_temperature_c": max(updated.values()),
            "temperature_change_c": temp_delta,
            "resistance_ohm": dict(electrical.get("resistance_ohm", {})),
            "resistivity_ohm_m": dict(electrical.get("resistivity_ohm_m", {})),
            "resistance_change_rel": resistance_delta,
            "total_power_w": total_power,
            "electrical_power_w": float(electrical.get("dissipated_power_w", sum(electrical.get("power_by_region_w", {}).values()))),
            "additional_fixed_heat_w": fixed_heat_power,
            "total_heat_source_w": thermal["generated_power_w"],
            "power_change_rel": power_delta,
            "electrical_energy_error_w": electrical_error,
            "thermal_generated_power_w": thermal["generated_power_w"],
            "thermal_boundary_removed_power_w": thermal["boundary_removed_power_w"],
            "thermal_energy_error_w": thermal_error,
            "energy_balance_error_w": energy_error,
            "energy_tolerance_w": energy_limit,
            "mesh": copy.deepcopy(thermal.get("mesh", config.get("mesh", {}))),
            "boundary_fluxes": thermal.get("boundary_fluxes", []),
        }
        base["iterations"].append(record)
        if not all(_finite(value) for value in updated.values()) or max(updated.values()) > max_temperature:
            status = "diverged"
            stop_reason = "temperature_limit"
            temperatures = updated
            last_electrical = electrical
            last_thermal = thermal
            break
        if energy_error > energy_limit:
            status = "power_unbalanced"
            stop_reason = "energy_balance"
            temperatures = updated
            last_electrical = electrical
            last_thermal = thermal
            break
        if previous_temp_delta is not None and temp_delta > previous_temp_delta * divergence_factor and temp_delta > temp_tol:
            growth_count += 1
        else:
            growth_count = 0
        if growth_count >= 3:
            status = "diverged"
            stop_reason = "iterative_growth"
            temperatures = updated
            last_electrical = electrical
            last_thermal = thermal
            break
        if (
            previous_resistance is not None
            and previous_power is not None
            and temp_delta <= temp_tol
            and resistance_delta <= resistance_tol
            and power_delta <= power_tol
        ):
            status = "converged"
            stop_reason = "all_tolerances_met"
            temperatures = updated
            last_electrical = electrical
            last_thermal = thermal
            break
        previous_temp_delta = temp_delta
        previous_resistance = dict(electrical.get("resistance_ohm", {}))
        previous_power = total_power
        temperatures = updated
        last_electrical = electrical
        last_thermal = thermal

    base.update(
        {
            "status": status,
            "stop_reason": stop_reason,
            "temperatures_c": dict(temperatures),
            "resistance_ohm": dict(last_electrical.get("resistance_ohm", {})) if last_electrical else {},
            "resistivity_ohm_m": dict(last_electrical.get("resistivity_ohm_m", {})) if last_electrical else {},
            "total_power_w": base["iterations"][-1]["total_power_w"] if base["iterations"] else None,
            "energy": {
                "electrical_input_power_w": float(last_electrical.get("input_power_w", 0.0)) if last_electrical else None,
                "electrical_dissipated_power_w": float(last_electrical.get("dissipated_power_w", 0.0)) if last_electrical else None,
                "additional_fixed_heat_w": float(sum(fixed_heat.values())),
                "thermal_generated_power_w": float(last_thermal.get("generated_power_w", 0.0)) if last_thermal else None,
                "thermal_boundary_removed_power_w": float(last_thermal.get("boundary_removed_power_w", 0.0)) if last_thermal else None,
                "electrical_error_w": float(last_electrical.get("electrical_energy_error_w", 0.0)) if last_electrical else None,
                "thermal_error_w": float(last_thermal.get("energy_balance_error_w", 0.0)) if last_thermal else None,
            },
        }
    )
    if status in {"converged", "nonconverged"}:
        base["temperature_comparison"] = compare_temperatures(base, config)
        if perform_sensitivity:
            base["boundary_sensitivity"] = boundary_sensitivity(
                config,
                electrical_solver=electrical_solver,
                initial_temperature_c=temperatures if status == "converged" else None,
            )
    elif status == "power_unbalanced":
        base["temperature_comparison"] = {"status": "not_run_power_unbalanced", "comparisons": []}
    else:
        base["temperature_comparison"] = {"status": "not_run", "comparisons": []}
    if status != "converged":
        base["limitations"].append(f"本轮未达到稳态收敛，停止原因为 {stop_reason}")
    if output_dir is not None:
        write_results(output_dir, base)
    return base


solve_electrothermal = run_electrothermal
solve = run_electrothermal


def boundary_sensitivity(
    config: Mapping[str, Any],
    *,
    factors: Sequence[float] = (0.5, 1.0, 2.0),
    electrical_solver: Callable | None = None,
    initial_temperature_c: Mapping[str, float] | float | None = None,
) -> dict[str, Any]:
    """按边界导热系数比例重复求解，保存边界假设敏感性。"""

    preflight = check_inputs(config, electrical_solver=electrical_solver)
    if not preflight["ready"]:
        return {"status": "blocked_input_incomplete", "factors": [], "cases": [], "summary": {}}
    cases = []
    scalable_boundaries: set[tuple[int, str]] = set()
    for factor in factors:
        if not _positive(factor):
            continue
        variant = copy.deepcopy(dict(config))
        thermal = variant.get("thermal", {})
        boundaries = thermal.get("boundaries", []) if isinstance(thermal, Mapping) else []
        for boundary_index, boundary in enumerate(boundaries):
            if not isinstance(boundary, dict):
                continue
            kind = str(boundary.get("type", "convection")).lower()
            _validate_thermal_resistance_boundary(
                boundary,
                node=str(_value(boundary, "node", "region", default="")).strip(),
            )
            if kind == "thermal_resistance":
                resistance_names = [
                    name
                    for name in ("resistance_k_per_w", "thermal_resistance_k_per_w")
                    if name in boundary
                ]
                if resistance_names:
                    if all(_positive(boundary.get(name)) for name in resistance_names):
                        for name in resistance_names:
                            boundary[name] = float(boundary[name]) / float(factor)
                        scalable_boundaries.add((boundary_index, "thermal_resistance"))
                elif _positive(boundary.get("conductance_w_per_k")):
                    boundary["conductance_w_per_k"] = float(boundary["conductance_w_per_k"]) * float(factor)
                    scalable_boundaries.add((boundary_index, "conductance"))
                elif _positive(boundary.get("h_w_m2k")):
                    boundary["h_w_m2k"] = float(boundary["h_w_m2k"]) * float(factor)
                    scalable_boundaries.add((boundary_index, "h"))
            elif kind in {"convection", "conductance"}:
                if _positive(boundary.get("conductance_w_per_k")):
                    boundary["conductance_w_per_k"] = float(boundary["conductance_w_per_k"]) * float(factor)
                    scalable_boundaries.add((boundary_index, "conductance"))
                elif _positive(boundary.get("h_w_m2k")):
                    boundary["h_w_m2k"] = float(boundary["h_w_m2k"]) * float(factor)
                    scalable_boundaries.add((boundary_index, "h"))
        solved = run_electrothermal(
            variant,
            electrical_solver=electrical_solver,
            perform_sensitivity=False,
            initial_temperature_c=initial_temperature_c,
        )
        max_temp = max(solved.get("temperatures_c", {}).values(), default=None)
        cases.append({
            "factor": float(factor),
            "status": solved.get("status"),
            "stop_reason": solved.get("stop_reason"),
            "max_temperature_c": max_temp,
            "total_power_w": solved.get("total_power_w"),
        })
    temps = [case["max_temperature_c"] for case in cases if _finite(case["max_temperature_c"])]
    baseline = next((case["max_temperature_c"] for case in cases if case["factor"] == 1.0), None)
    return {
        "status": "complete" if cases and scalable_boundaries else "no_scalable_boundary",
        "factors": [float(factor) for factor in factors],
        "cases": cases,
        "summary": {
            "scalable_boundary_count": len(scalable_boundaries),
            "max_temperature_span_c": max(temps) - min(temps) if temps else None,
            "baseline_max_temperature_c": baseline,
            "max_temperature_delta_from_baseline_c": max((abs(value - baseline) for value in temps), default=None) if baseline is not None else None,
        },
    }


def write_results(output_dir: str | Path, result: Mapping[str, Any]) -> Path:
    """把电热结果写入独立目录，不触碰 ``dc.json``。"""

    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    payload = json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
    preflight = payload.get("preflight", {})
    (folder / "preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "electrothermal.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "convergence.json").write_text(json.dumps({"iterations": payload.get("iterations", []), "status": payload.get("status"), "stop_reason": payload.get("stop_reason")}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "energy.json").write_text(json.dumps(payload.get("energy", {}), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "boundary-sensitivity.json").write_text(json.dumps(payload.get("boundary_sensitivity", {}), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "temperature-comparison.json").write_text(json.dumps(payload.get("temperature_comparison", {}), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# 稳态电热结果",
        "",
        f"- 状态：`{payload.get('status')}`",
        f"- 停止原因：`{payload.get('stop_reason', '')}`",
        f"- 迭代轮数：{len(payload.get('iterations', []))}",
        f"- 最高温度：{max(payload.get('temperatures_c', {}).values(), default='未计算')} °C",
        "",
        "本目录独立保存稳态电热结果，不覆盖基础直流结果。数值收敛不构成器件安全、载流能力或产品可投产结论。",
        "",
        "文件包括 `preflight.json`、`convergence.json`、`energy.json`、`boundary-sensitivity.json` 和 `temperature-comparison.json`。",
    ]
    (folder / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


def command(config_path: str | Path, output_dir: str | Path) -> int:
    """CLI 入口。"""

    path = Path(config_path)
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    result = run_electrothermal(config, output_dir=output_dir)
    print(json.dumps({"status": result["status"], "stop_reason": result.get("stop_reason"), "output": str(Path(output_dir).resolve())}, ensure_ascii=False))
    return 0 if result["status"] == "converged" else 2


__all__ = [
    "PREFLIGHT_SCHEMA",
    "SCHEMA",
    "ElectroThermalError",
    "boundary_sensitivity",
    "check_inputs",
    "command",
    "compare_temperatures",
    "make_dc_electrical_solver",
    "preflight_inputs",
    "run_electrothermal",
    "solve",
    "solve_electrothermal",
    "validate_inputs",
    "write_results",
]
