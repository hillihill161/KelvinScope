"""只提出候选。采样方向和电流边界必须显式确认。"""

import math
import re

from .geometry import Point
from .parser import issue, number, string

DEFAULT_MAX_SHUNT_OHM = 0.1
SMALL_CURRENT_MAX_OHM = 5.0
VALUE_PART_CONFLICT_REL = 0.05

_PART_OHM_PATTERNS = (
    (
        "unit_mr",
        re.compile(
            r"(?<![0-9A-Za-z])(\d+(?:\.\d+)?)\s*m(?:[Rr]|Ω|[Oo][Hh][Mm])(?![0-9A-Za-z])"
        ),
        lambda m: (float(m[1]) * 1e-3, m[0]),
    ),
    (
        "zero_r",
        re.compile(r"(?<![0-9Rr])0[Rr](\d{2,4})(?![0-9])"),
        lambda m: (float("0." + m[1]), m[0]),
    ),
    (
        "r_zero",
        re.compile(
            r"(?:^|[-_/]|[0-9][FJDGBCKMNW]?)(?<!0)([Rr]0\d{2,3})(?![0-9])"
        ),
        lambda m: (float("0." + m[1][1:]), m[1]),
    ),
    (
        "l_milliohm_dec",
        re.compile(
            r"(?:^|[-_/]|(?:2512|2010|1206|0805|0603|2725|4527))(\d+[Ll]\d{2,3})(?![0-9])"
        ),
        lambda m: (
            float(m[1].upper().replace("L", ".")) * 1e-3,
            m[1],
        ),
    ),
    (
        "l_milliohm_zero",
        re.compile(
            r"(?:^|[-_/]|[0-9][FJDGBC]?)([Ll]0\d{2})(?![0-9])"
        ),
        lambda m: (float("0." + m[1][1:]), m[1]),
    ),
)

_HALL_CURRENT_RE = re.compile(
    r"(?:霍尔|磁隔离|磁阻|磁通门|隔离式?).{0,10}电流(?:传感|检测|监测|采样|感应)"
    r"|电流(?:传感|检测|监测)器?.{0,10}(?:霍尔|磁隔离|磁阻|磁通门|隔离)"
    r"|(?:hall[- ]?(?:effect)?|magnetic|magnetoresistive|fluxgate|galvanic(?:ally)?[- ]?isolated|isolated).{0,20}current[- ]?sens(?:or|ing)"
    r"|current[- ]?sens(?:or|ing).{0,20}(?:hall|magnetic|isolated)",
    re.IGNORECASE,
)

_HALL_NON_CURRENT_RE = re.compile(
    r"霍尔开关|霍尔锁存|位置传感器|hall[- ]?(?:switch|latch|position)",
    re.IGNORECASE,
)

_INTEGRATED_DRIVER_CURRENT_RE = re.compile(
    r"(?:集成|内置|内部).{0,8}电流(?:检测|采样|反馈|感测|镜像)"
    r"|(?:integrated|internal|built[- ]?in).{0,14}current[- ]?sens(?:e|ing|or|e[- ]?feedback|e[- ]?mirror)",
    re.IGNORECASE,
)

_DRIVER_ROLE_RE = re.compile(
    r"驱动|H\s*桥|半桥|全桥|电机|功率开关|driver|bridge|motor|power[- ]?switch",
    re.IGNORECASE,
)

_DEDICATED_CSA_RE = re.compile(
    r"电流(?:分流|检测|感测|采样|监测|功率).{0,12}(?:放大器|监测器|监控器|监视器)"
    r"|分流.{0,10}(?:监测器|监控器|监视器|放大器)"
    r"|current[- ]?(?:sense|shunt)[- ]?(?:amp(?:lifier)?|monitor)"
    r"|power[- ]?monitor",
    re.IGNORECASE,
)


def ohms(value):
    if value is None:
        return None
    raw = str(value).strip()
    # 只移除有明确分隔的百分比容差，不能把 10R1% 或第二个阻值拼成小数。
    tolerance = re.fullmatch(
        r"(.+?)(?:\s+(?:±\s*|\+/-\s*)?|±\s*|\+/-\s*)(\d+(?:\.\d+)?)\s*%", raw
    )
    if tolerance and float(tolerance[2]) <= 100:
        raw = tolerance[1]
    s = re.sub(r"\s+", "", raw).replace("Ω", "Ω").replace("ω", "Ω")
    m = re.fullmatch(r"(\d*)[Rr](\d+)(?:Ω)?", s)
    if m:
        return float((m[1] or "0") + "." + m[2])
    m = re.fullmatch(
        r"(\d+(?:\.\d+)?|\.\d+)([mMkKuµμ]?)(?:Ω|[Rr]|[Oo][Hh][Mm][Ss]?)?", s
    )
    if not m:
        return None
    v = (
        float(m[1])
        * {
            "": 1,
            "m": 0.001,
            "M": 1e6,
            "k": 1e3,
            "K": 1e3,
            "u": 1e-6,
            "µ": 1e-6,
            "μ": 1e-6,
        }[m[2]]
    )
    return v if math.isfinite(v) else None


def part_ohms(part):
    """保守解析贴片低阻料号中的显式阻值编码，仅用于冲突提示，绝不覆写工程 Value。"""
    if not part:
        return None, None, None
    raw = str(part).strip()
    if not raw:
        return None, None, None
    hits = {}
    for rule, pattern, decoder in _PART_OHM_PATTERNS:
        for m in pattern.finditer(raw):
            try:
                val, token = decoder(m)
            except ValueError:
                continue
            if not math.isfinite(val) or val <= 0 or val > 100:
                continue
            key = round(val, 9)
            hits.setdefault(key, (val, token, rule))
    if len(hits) != 1:
        return None, None, None
    return next(iter(hits.values()))


def _norm_pin_name(name):
    return (
        str(name or "")
        .strip()
        .upper()
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
    )


def _classify_non_shunt_sensor(c, text):
    """识别非电阻分流电流传感方案（霍尔/磁隔离或集成电流检测驱动 IC），仅作显式提示。"""
    pin_names = {_norm_pin_name(v) for v in (c.get("pin_names") or {}).values() if v}
    matched_terms = []
    matched_pins = []

    hall_m = _HALL_CURRENT_RE.search(text)
    has_ip_pair = (
        ("IP+" in pin_names and "IP-" in pin_names)
        or ("IP1+" in pin_names and "IP1-" in pin_names)
        or ("IP+1" in pin_names and "IP-1" in pin_names)
    )
    if hall_m:
        matched_terms.append(hall_m.group(0))
    if has_ip_pair:
        matched_pins.extend(["IP+", "IP-"])
    if (hall_m or has_ip_pair) and not (
        _HALL_NON_CURRENT_RE.search(text) and not hall_m
    ):
        return {
            "ref": c["ref"],
            "id": c["id"],
            "part": c.get("part"),
            "kind": "hall_or_magnetic_current_sensor",
            "classification_basis": {
                "matched_terms": matched_terms,
                "matched_pins": matched_pins,
                "attribute_excerpt": text.strip()[:160],
            },
            "model_applicable": False,
            "needs_confirmation": True,
            "note": "霍尔/磁隔离非电阻分流电流传感方案（属性/引脚提示，非实板验证结论），不适用铜箔分流误差模型",
            "source": c.get("source"),
        }

    drv_cur_m = _INTEGRATED_DRIVER_CURRENT_RE.search(text)
    drv_role_m = _DRIVER_ROLE_RE.search(text)
    has_ipropi = any(re.fullmatch(r"IPROPI\d*", p) for p in pin_names)
    has_ext_shunt_pins = (
        ("SP" in pin_names and "SN" in pin_names)
        or ("ISEN+" in pin_names and "ISEN-" in pin_names)
        or ("SENSE+" in pin_names and "SENSE-" in pin_names)
    )
    has_bridge_pins = bool(pin_names & {"OUT1", "OUT2", "VM", "PGND"})
    if (drv_cur_m and drv_role_m) or (
        has_ipropi and not has_ext_shunt_pins and (drv_role_m or has_bridge_pins)
    ):
        if drv_cur_m:
            matched_terms.append(drv_cur_m.group(0))
        if drv_role_m:
            matched_terms.append(drv_role_m.group(0))
        if has_ipropi:
            matched_pins.extend(
                sorted(p for p in pin_names if re.fullmatch(r"IPROPI\d*", p))
            )
        return {
            "ref": c["ref"],
            "id": c["id"],
            "part": c.get("part"),
            "kind": "integrated_driver_current_sense",
            "classification_basis": {
                "matched_terms": matched_terms,
                "matched_pins": matched_pins,
                "attribute_excerpt": text.strip()[:160],
            },
            "model_applicable": False,
            "needs_confirmation": True,
            "note": "集成内部电流检测的驱动芯片（属性/引脚提示，非实板验证结论），无外部分流电阻，不适用铜箔分流误差模型",
            "source": c.get("source"),
        }
    return None


def _csa_differential_net_pairs(board):
    """提取板上专用电流检测放大器/监测器的差分输入网络对，用于小电流高阻受控匹配。"""
    pairs = set()
    pads_by_comp = {}
    for p in board.get("pads", []):
        comp_id = p.get("component")
        if comp_id:
            pads_by_comp.setdefault(comp_id, []).append(p)
    for c in board.get("components", []):
        props = c.get("attributes") or {}
        text = " ".join(
            str(props.get(k, ""))
            for k in (
                "Type",
                "Description",
                "LCSC Part Name",
                "Name",
                "Manufacturer Part",
            )
        )
        if not _DEDICATED_CSA_RE.search(text):
            continue
        pnames = c.get("pin_names") or {}
        if not pnames:
            continue
        net_by_pin = {
            str(p["num"]): p.get("net")
            for p in pads_by_comp.get(c["id"], [])
            if p.get("net")
        }
        grouped = {}
        for num, raw_name in pnames.items():
            name = _norm_pin_name(raw_name)
            m = re.fullmatch(
                r"(?:(\d+))?(IN|VIN|VSENSE|VSHUNT|SENSE|SNS|RS|CS|IS|SHUNT|SH)(?:(\d+))?([+-])(?:(\d+))?",
                name,
            )
            if m and sum(bool(g) for g in (m[1], m[3], m[5])) <= 1:
                ch = m[1] or m[3] or m[5] or ""
                grouped.setdefault((ch, m[2]), {})[m[4]] = net_by_pin.get(str(num))
                continue
            m = re.fullmatch(
                r"(?:(\d+))?(IN|VIN|CS|IS|SR|SH|SEN|SENSE|SNS|RS)(?:(\d+))?([PNM])(?:(\d+))?",
                name,
            )
            if m and sum(bool(g) for g in (m[1], m[3], m[5])) <= 1:
                ch = m[1] or m[3] or m[5] or ""
                sign = "+" if m[4] == "P" else "-"
                grouped.setdefault((ch, m[2]), {})[sign] = net_by_pin.get(str(num))
        for ends in grouped.values():
            a, b = ends.get("+"), ends.get("-")
            if a and b and a != b:
                pairs.add(frozenset((a, b)))
    return pairs


def port(board, spec):
    if not isinstance(spec, dict):
        raise TypeError("端口必须是对象")
    allowed = (
        {"net", "layer", "xy_mm"}
        if "xy_mm" in spec
        else {"net", "ref", "pad", "id", "layer"}
    )
    if set(spec) - allowed:
        raise ValueError("未知或冲突的端口字段")
    net = string(spec["net"])
    if not net:
        raise ValueError("端口网络为空")
    if "xy_mm" in spec:
        x, y = map(number, spec["xy_mm"])
        layer = spec["layer"]
        found = [
            i
            for i in board["islands"]
            if i["layer"] == layer
            and i["net"] == net
            and i["geometry"].covers(Point(x, y))
        ]
        if len(found) != 1:
            raise ValueError(f"{net} 坐标不在唯一铜面上")
        return {
            "net": net,
            "layer": layer,
            "xy_mm": [x, y],
            "islands": [found[0]["id"]],
        }
    pads = [
        p
        for p in board["pads"]
        if p["ref"] == spec.get("ref")
        and str(spec["pad"]) == p["num"]
        and p["net"] == net
        and spec.get("id", p["id"]) == p["id"]
    ]
    if len(pads) != 1 or not pads[0]["islands"]:
        raise ValueError(f"{spec} 找不到唯一实体焊盘")
    result = {
        k: pads[0][k] for k in ("ref", "num", "id", "center_mm", "net", "islands")
    }
    if "layer" in spec:
        result["islands"] = [
            i
            for i in result["islands"]
            if board["islands"][i]["layer"] == spec["layer"]
        ]
        if not result["islands"]:
            raise ValueError("指定层没有该焊盘")
        result["layer"] = spec["layer"]
    return result


def detect(board, config):
    candidates = board["shunts"] = []
    non_shunt = board["non_shunt_sensors"] = []
    ports = board["ports"] = {}
    components = board["components"]
    diag = board.setdefault("diagnostics", [])

    def fail(e):
        issue(diag, "BAD_CONFIG", str(e), board.get("source"))

    explicit_max_ohm = None
    if "max_shunt_ohm" in config and config["max_shunt_ohm"] is not None:
        raw_max = config["max_shunt_ohm"]
        if (
            isinstance(raw_max, bool)
            or not isinstance(raw_max, (int, float))
            or not math.isfinite(float(raw_max))
            or float(raw_max) <= 0
        ):
            fail(f"max_shunt_ohm 须为正有限数值，实际 {raw_max!r}")
        else:
            explicit_max_ohm = float(raw_max)

    small_current_mode = False
    if "small_current_mode" in config:
        if isinstance(config["small_current_mode"], bool):
            small_current_mode = config["small_current_mode"]
        else:
            fail("small_current_mode 须为布尔值")

    max_shunt_ohm = (
        explicit_max_ohm
        if explicit_max_ohm is not None
        else (SMALL_CURRENT_MAX_OHM if small_current_mode else DEFAULT_MAX_SHUNT_OHM)
    )
    csa_pairs = (
        _csa_differential_net_pairs(board)
        if (small_current_mode or (explicit_max_ohm is not None and explicit_max_ohm > DEFAULT_MAX_SHUNT_OHM))
        else set()
    )

    for role, spec in config.get("ports", {}).items():
        try:
            ports[role] = port(board, spec)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            fail(e)
    overrides = {}
    for spec in config.get("targets", []):
        try:
            ref = string(spec["ref"])
            if ref in overrides or sum(c["ref"] == ref for c in components) != 1:
                raise ValueError(f"目标位号 {ref} 不存在或重复")
            overrides[ref] = spec
        except (ValueError, KeyError, TypeError) as e:
            fail(e)

    for c in components:
        ref = c["ref"]
        props = c["attributes"]
        text = " ".join(
            str(props.get(k, ""))
            for k in [
                "Type",
                "Description",
                "LCSC Part Name",
                "Name",
                "Manufacturer Part",
            ]
        )
        hint = bool(
            re.search(
                "分流|采样(?!率|频率)|检流|取样(?!率|频率)|shunt|current sense|kelvin",
                text,
                re.IGNORECASE,
            )
        )
        is_r = bool(
            re.match(r"^(?:R|RS|RSH)\d", ref, re.IGNORECASE)
            or re.search("电阻|resistor", text, re.IGNORECASE)
        )
        package = str(c["footprint"] or "")
        resistor_package = bool(
            re.search(r"^(?:R|RES)[-_]?(?:SMD|[0-9]{4})", package, re.IGNORECASE)
        )
        # “电流分流监控器”和 current sense amplifier 也含分流关键词。
        # 不用引脚数量作硬阈值，四端 Kelvin 电阻仍可作为候选。
        active = re.search(
            r"放大器|监控器|监测器|检测芯片|传感器|控制器|模数转换器|数模转换器|转换器|驱动器|驱动芯片|amplifier|monitor|sensor|controller|converter|driver|\b(?:ADC|DAC)\b",
            text,
            re.IGNORECASE,
        )
        is_resistor_ref = bool(re.match(r"^R(?:S|SH)?\d", ref, re.IGNORECASE))
        if active and not resistor_package and not is_resistor_ref:
            is_r = hint = False
            sensor_info = _classify_non_shunt_sensor(c, text)
            if sensor_info is not None:
                non_shunt.append(sensor_info)
                issue(
                    diag,
                    "NON_SHUNT_SENSING",
                    f"{ref} ({sensor_info['part'] or '未知型号'}) 识别为非电阻分流电流传感方案（{sensor_info['kind']}），不适用铜箔分流误差模型",
                    c.get("source"),
                    "info",
                    ref=ref,
                    kind=sensor_info["kind"],
                )
        elif not resistor_package and not is_resistor_ref:
            sensor_info = _classify_non_shunt_sensor(c, text)
            if sensor_info is not None:
                is_r = hint = False
                non_shunt.append(sensor_info)
                issue(
                    diag,
                    "NON_SHUNT_SENSING",
                    f"{ref} ({sensor_info['part'] or '未知型号'}) 识别为非电阻分流电流传感方案（{sensor_info['kind']}），不适用铜箔分流误差模型",
                    c.get("source"),
                    "info",
                    ref=ref,
                    kind=sensor_info["kind"],
                )

        value = ohms(c["value"]) if is_r or resistor_package or hint else None
        c["resistance_ohm"] = value
        pins = [
            {k: p[k] for k in ("id", "num", "net", "islands", "center_mm")}
            for p in board["pads"]
            if p["component"] == c["id"]
        ]
        nets = {p["net"] for p in pins if p["net"]}
        csa_matched = len(nets) == 2 and frozenset(nets) in csa_pairs
        low_default = value is not None and 0 < value <= min(DEFAULT_MAX_SHUNT_OHM, max_shunt_ohm)
        low_extended = (
            value is not None
            and value > DEFAULT_MAX_SHUNT_OHM
            and value <= max_shunt_ohm
            and (is_r or resistor_package)
            and (
                explicit_max_ohm is not None
                or (small_current_mode and (hint or csa_matched))
            )
        )
        low = low_default or low_extended
        spec = overrides.get(ref)
        if not (low or hint or spec):
            continue
        reason = []
        if low_default:
            reason.append(f"低阻 {value * 1000:g} mΩ")
        elif low_extended:
            if csa_matched:
                reason.append(
                    f"小电流高阻取样 {value:g} Ω（≤ {max_shunt_ohm:g} Ω，且匹配专用电流检测差分输入）"
                )
            else:
                reason.append(f"显式小电流阈值 {value:g} Ω（≤ {max_shunt_ohm:g} Ω）")
        if hint:
            reason.append("属性含采样或分流标识")
        if c["footprint"]:
            reason.append("封装 " + str(c["footprint"]))
        reason.append(f"{len(pins)} 焊盘，{len(nets)} 个非空网络")
        # 只标记候选强弱，网表不能决定电流方向。
        evidence = (
            "strong"
            if low_default and (hint or resistor_package) and len(nets) >= 2
            else "weak"
        )
        if len(nets) < 2:
            reason.append("缺少两个不同的端子网络")

        value_conflict = None
        part_raw = props.get("Manufacturer Part") or c.get("part")
        if value is not None and value > 0 and part_raw:
            part_val, part_token, part_rule = part_ohms(part_raw)
            if part_val is not None:
                rel_diff = abs(value - part_val) / max(value, part_val)
                if rel_diff > VALUE_PART_CONFLICT_REL:
                    value_conflict = {
                        "value_raw": str(c.get("value") or ""),
                        "value_ohm": value,
                        "part_raw": str(part_raw),
                        "part_ohm": part_val,
                        "part_token": part_token,
                        "rule": part_rule,
                        "relative_diff": round(rel_diff, 4),
                        "resolved_by_config": False,
                    }
                    reason.append(
                        f"Value ({c.get('value')}) 与 Manufacturer Part ({part_raw} / {part_token}={part_val * 1000:g} mΩ) 阻值冲突，须人工核实"
                    )
                    issue(
                        diag,
                        "VALUE_PART_CONFLICT",
                        f"{ref} 阻值冲突：Value={c.get('value')} ({value * 1000:g} mΩ) 与 Manufacturer Part={part_raw} 解析值 {part_val * 1000:g} mΩ ({part_token}) 差异显著，禁止自动采信",
                        c.get("source"),
                        "warning",
                        ref=ref,
                        value_raw=str(c.get("value") or ""),
                        value_ohm=value,
                        part_raw=str(part_raw),
                        part_ohm=part_val,
                        part_token=part_token,
                    )

        item = {
            "evidence": evidence,
            "ref": ref,
            "id": c["id"],
            "resistance_ohm": value,
            "pins": pins,
            "reasons": reason,
            "source": "project",
            "positive": None,
            "negative": None,
            "needs_confirmation": True,
        }
        if value_conflict is not None:
            item["value_conflict"] = value_conflict
        candidates.append(item)
        if spec:
            try:
                if value_conflict is not None and "ohm" not in spec:
                    raise ValueError(
                        "存在 Value/料号阻值冲突，须在 targets 中显式指定 ohm"
                    )
                v = number(spec.get("ohm", value))
                if v <= 0:
                    raise ValueError("分流阻值须大于零")
                ends = []
                for sign in ("positive", "negative"):
                    end = spec[sign]
                    match = port(
                        board,
                        {
                            "ref": ref,
                            "pad": end["pad"],
                            "net": end["net"],
                            **{k: end[k] for k in ("id", "layer") if k in end},
                        },
                    )
                    ends.append(match)
                if ends[0]["net"] == ends[1]["net"]:
                    raise ValueError("分流两端同网")
                if value_conflict is not None:
                    value_conflict["resolved_by_config"] = True
                item.update(
                    positive=ends[0],
                    negative=ends[1],
                    source="config",
                    resistance_ohm=v,
                    needs_confirmation=False,
                )
                reason.append("用户指定两端，已核对焊盘及网络")
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                fail(f"{ref} 配置有误 {e}")
        elif len(pins) == 2 and len(nets) == 2:
            neg = [
                p
                for p in pins
                if re.fullmatch(
                    r"(?:A|P|S|D)?GND|VSS|BAT-|.*(?:SNS|SENSE)[_-]?(?:N|MINUS|-)",
                    p["net"],
                    re.IGNORECASE,
                )
            ]
            if len(neg) == 1:
                item.update(
                    negative=neg[0], positive=next(p for p in pins if p != neg[0])
                )
                reason.append("按地或负采样网名推测极性，须确认电流方向")
            else:
                reason.append("无可靠极性标识，须指定正负端")
