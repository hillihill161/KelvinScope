"""只提出候选。采样方向和电流边界必须显式确认。"""

import math
import re

from .geometry import Point
from .parser import issue, number, string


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
    ports = board["ports"] = {}
    components = board["components"]

    def fail(e):
        issue(board["diagnostics"], "BAD_CONFIG", str(e), board["source"])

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
            r"放大器|监控器|监测器|检测芯片|传感器|控制器|模数转换器|数模转换器|转换器|amplifier|monitor|sensor|controller|converter|\b(?:ADC|DAC)\b",
            text,
            re.IGNORECASE,
        )
        if (
            active
            and not resistor_package
            and not re.match(r"^R(?:S|SH)?\d", ref, re.IGNORECASE)
        ):
            is_r = hint = False
        value = ohms(c["value"]) if is_r or resistor_package or hint else None
        c["resistance_ohm"] = value
        low = value is not None and 0 < value <= 0.1
        spec = overrides.get(ref)
        if not (low or hint or spec):
            continue
        pins = [
            {k: p[k] for k in ("id", "num", "net", "islands", "center_mm")}
            for p in board["pads"]
            if p["component"] == c["id"]
        ]
        nets = {p["net"] for p in pins if p["net"]}
        reason = []
        if low:
            reason.append(f"低阻 {value * 1000:g} mΩ")
        if hint:
            reason.append("属性含采样或分流标识")
        if c["footprint"]:
            reason.append("封装 " + str(c["footprint"]))
        reason.append(f"{len(pins)} 焊盘，{len(nets)} 个非空网络")
        # 只标记候选强弱，网表不能决定电流方向。
        evidence = (
            "strong"
            if low and (hint or resistor_package) and len(nets) >= 2
            else "weak"
        )
        if len(nets) < 2:
            reason.append("缺少两个不同的端子网络")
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
        candidates.append(item)
        if spec:
            try:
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
