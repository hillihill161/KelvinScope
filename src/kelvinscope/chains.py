"""分层采样链拓扑识别引擎。

同时支持：
1. 外部同版双网表严格核验入口 ``identify(data, nets)``（``verification_level="dual_netlist"``）；
2. 工程自带符号+PCB 离线线索入口 ``identify_board(board, project=None)``（``verification_level="project_only"``）。

硬约束：
- 仅 ``dual_netlist`` 且 ``topology == "half_bridge_direct_differential"`` 的通道可进入 ``candidate()``；
- 非半桥通道绝不虚构 ``sources`` / ``sink`` / ``direction`` / ``polarity``；
- 热插拔/充电/电源控制回路显式归入 ``excluded_loops``，不计入采样通道；
- 通用运放带反馈网络严格标为 ``opamp_feedback_review`` / ``NEEDS_REVIEW``。
"""

import re

from .detection import ohms
from .proof import digest

TOPOLOGIES = (
    "half_bridge_direct_differential",
    "bus_differential_analog",
    "digital_current_monitor",
    "opamp_feedback_review",
    "control_loop_non_sampling",
)

_LEGACY_EVIDENCE_KEYS = (
    "name",
    "shunt",
    "part",
    "ohm",
    "amp",
    "amp_part",
    "shunt_in",
    "shunt_out",
    "sense_plus",
    "sense_minus",
    "output",
    "adc",
    "sink",
    "high",
    "low",
    "high_rail",
    "low_rail",
    "polarity",
)

_MAX_INPUT_SERIES_OHM = 10_000.0
_MAX_OUTPUT_SERIES_OHM = 100_000.0
_MAX_MID_NET_FANOUT = 8

_GROUND_NET_RE = re.compile(
    r"^(?:A|P|S|D|C|H|L)?GND(?:[_-].*)?$|^VSS(?:A|[_-].*)?$|^VEE$|^COM$|^BAT-$",
    re.IGNORECASE,
)

_RAIL_NET_RE = re.compile(
    r"^(?:A|P|S|D|C|H|L)?GND(?:[_-].*)?$"
    r"|^VSS(?:A|[_-].*)?$|^VEE$"
    r"|^V(?:CC|DD|DDA|SSA|BUS|BAT|IN|OUT|SYS|REF|PP|AA|DA)(?:[_-].*)?$"
    r"|^(?:AVDD|DVDD|PVDD|PVCC|AVCC|DVCC|VCC_\w+|VDD_\w+)$"
    r"|^[+-]?\d+(?:[._V]\d+)?V[A-Z0-9_]*$"
    r"|^RAIL[_-].*$",
    re.IGNORECASE,
)

_POWER_PIN_RE = re.compile(
    r"^(?:A|P|S|D|C|H|L)?GND(?:[_-]\w+)?$"
    r"|^VSS(?:A|[_-]\w+)?$|^VEE$"
    r"|^V(?:CC|DD|DDA|PP|AA|DA)(?:[_-]\w+)?$"
    r"|^(?:AVDD|DVDD|PVDD|AVCC|DVCC|PVCC)$"
    r"|^V[+-]$|^VS[+-]?$|^VM$|^VBAT$|^VBUS$|^EP(?:_GND)?$",
    re.IGNORECASE,
)

_DEDICATED_CSA_RE = re.compile(
    r"电流(?:分流|检测|感测|采样|监测|功率).{0,12}(?:放大器|监测器|监控器|监视器)"
    r"|分流.{0,10}(?:监测器|监控器|监视器|放大器)"
    r"|current[- ]?(?:sense|shunt)[- ]?(?:amp(?:lifier)?|monitor)"
    r"|power[- ]?monitor",
    re.IGNORECASE,
)

_OPAMP_RE = re.compile(
    r"运算放大器|双运放|四运放|单运放|通用运放|operational amplifier|\bop[- ]?amp\b",
    re.IGNORECASE,
)

_AUDIO_AMP_RE = re.compile(r"功放|音频|扬声器|audio|speaker|class[- ]?d", re.IGNORECASE)

_CONTROL_LOOP_RE = re.compile(
    r"热插拔|hot[- ]?swap|浪涌|inrush|充电|charger|开关稳压|降压|升压|dc[- ]?dc"
    r"|buck|boost|电源管理|pmic|限流开关|负载开关|load[- ]?switch|power[- ]?distribution"
    r"|电源分配开关",
    re.IGNORECASE,
)

_MCU_OR_ADC_RE = re.compile(
    r"\b(?:MCU|MPU|CPU|SoC|FPGA|DSP|ADC)\b|微控制器|单片机|处理器|模数转换器",
    re.IGNORECASE,
)

_MCU_HOST_RE = re.compile(
    r"\b(?:MCU|MPU|CPU|SoC|FPGA|DSP)\b|微控制器|单片机|处理器|主控",
    re.IGNORECASE,
)

_PERIPHERAL_ADC_RE = re.compile(
    r"\b(?:ADC|DAC)\b|模数转换器|数模转换器|analog[- ]?to[- ]?digital",
    re.IGNORECASE,
)

_SLAVE_PERIPHERAL_RE = re.compile(
    r"(?:I/?O|GPIO|port)[- ]?expander|I/?O\s*扩展|GPIO\s*扩展|\bEEPROM\b"
    r"|温度传感器|temp(?:erature)?[- ]?sensor|实时时钟|\bRTC\b",
    re.IGNORECASE,
)

_SLAVE_ADDR_PIN_RE = re.compile(
    r"^(?:I2C[_-]?)?(?:ADDR\d*|ADR\d*|AD[01]|SA[01])(?:[_-].*)?$"
)

_MCU_PIN_RE = re.compile(r"^(?:PA|PB|PC|PD|PE|PF|PG|PH|GPIO)\d+")
_MCU_SPECIAL_PINS = frozenset(
    {"NRST", "SWDIO", "SWCLK", "BOOT0", "TCK", "TMS", "TDI", "TDO"}
)

_DIFF_SIGN_RE = re.compile(
    r"^(?:(\d+))?(IN|VIN|VSENSE|VSHUNT|SENSE|SNS|RS|CS|IS|ISENSE|ISNS|SHUNT|SH|VS)(?:(\d+))?([+-])(?:(\d+))?$"
)
_DIFF_CH_SIGN_RE = re.compile(
    r"^CH(\d+)[_-](IN|VIN|VSENSE|VSHUNT|SENSE|SNS|RS|CS|IS|ISENSE|ISNS|SHUNT|SH)([+-])$"
)
_DIFF_PNM_RE = re.compile(
    r"^(?:(\d+))?(IN|VIN|CS|IS|SR|SH|SEN|SENSE|SNS|RS|S)(?:(\d+))?([PNM])(?:(\d+))?$"
)

_OUT_PIN_RE = re.compile(
    r"^(?:(\d+))?(?:V?OUT|IOUT|AMP_OUT|CSO|SO)(?:(\d+))?$|^CH(\d+)[_-]?OUT$"
)

_SDA_PIN_RE = re.compile(r"^(?:I2C\d?[_-]?)?SDA\d?$")
_SCL_PIN_RE = re.compile(r"^(?:I2C\d?[_-]?)?SCL\d?$")
_SPI_CLK_RE = re.compile(r"^(?:SPI\d?[_-]?)?(?:SCLK|SCK|CLK)$")
_SPI_DATA_RE = re.compile(r"^(?:SPI\d?[_-]?)?(?:MISO|MOSI|SDO|SDI|DOUT|DIN)$")
_SPI_CS_RE = re.compile(r"^(?:SPI\d?[_-]?)?(?:CS|CSB|CSN|NSS|SS|nCS)$", re.IGNORECASE)

_SHUNT_SENSE_PIN_RE = re.compile(
    r"^(?:E[12]|S[12]|S[+-]|KS[+-]|VS[+-]|V[+-]|SENSE\d*|KELVIN\d*)$",
    re.IGNORECASE,
)
_SHUNT_POWER_PIN_RE = re.compile(
    r"^(?:P[12]|F[12]|I[+-]|L[12]|POWER\d*|FORCE\d*)$",
    re.IGNORECASE,
)


def unique(values, what):
    values = list(values)
    if len(values) != 1:
        raise ValueError(f"{what} 需要唯一结果，实际 {len(values)}，请核对端口")
    return values[0]


def _norm_pin(name):
    return (
        str(name or "")
        .strip()
        .upper()
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
    )


def _comp_text(comp):
    props = comp.get("attributes") or {}
    return " ".join(
        str(props.get(k, ""))
        for k in (
            "Type",
            "Description",
            "LCSC Part Name",
            "Name",
            "Manufacturer Part",
        )
    )


def _is_resistor(comp, pins):
    ref = str(comp.get("ref") or "")
    fp = str(comp.get("footprint") or "")
    text = _comp_text(comp)
    if re.search(
        r"放大器|监控器|监测器|传感器|控制器|转换器|驱动|amplifier|monitor|sensor|controller|converter|driver",
        text,
        re.IGNORECASE,
    ) and not re.match(r"^(?:R|RS|RSH)\d|^R_", ref, re.IGNORECASE):
        return False
    return bool(
        re.match(r"^(?:R|RS|RSH|RN)\d|^R_", ref, re.IGNORECASE)
        or re.search(r"^(?:R|RES)[-_]?(?:SMD|[0-9]{4})", fp, re.IGNORECASE)
        or re.search(r"电阻|resistor", text, re.IGNORECASE)
    )


def _is_capacitor(comp, pins):
    ref = str(comp.get("ref") or "")
    text = _comp_text(comp)
    return bool(
        re.match(r"^C\d|^C_", ref, re.IGNORECASE)
        or (len(pins) == 2 and re.search(r"电容|capacitor", text, re.IGNORECASE))
    )


def _is_diode_or_tvs(comp, pins):
    ref = str(comp.get("ref") or "")
    text = _comp_text(comp)
    return bool(
        re.match(r"^(?:D|TVS|ESD|Z|VD)\d", ref, re.IGNORECASE)
        or re.search(r"二极管|肖特基|稳压管|tvs|esd|diode", text, re.IGNORECASE)
    )


def _is_testpoint(comp, pins):
    ref = str(comp.get("ref") or "")
    return bool(re.match(r"^(?:TP|TEST)\d", ref, re.IGNORECASE) or len(pins) == 1)


def _is_connector(comp, pins):
    ref = str(comp.get("ref") or "")
    text = _comp_text(comp)
    return bool(
        re.match(r"^(?:J|P|CN|CON|H|X|USB|BT|BAT)\d", ref, re.IGNORECASE)
        or re.search(r"连接器|排针|排母|端子|插座|connector|header|terminal", text, re.IGNORECASE)
    )


def _is_inductor_or_bead(comp, pins):
    ref = str(comp.get("ref") or "")
    text = _comp_text(comp)
    return bool(
        re.match(r"^(?:L|FB)\d", ref, re.IGNORECASE)
        or (len(pins) == 2 and re.search(r"电感|磁珠|inductor|ferrite", text, re.IGNORECASE))
    )


def _is_transistor(comp, pins):
    ref = str(comp.get("ref") or "")
    names = {_norm_pin(p["name"]) for p in pins if p.get("name")}
    return bool(
        re.match(r"^(?:Q|M)\d", ref, re.IGNORECASE)
        or {"S", "G", "D"} <= names
        or {"B", "C", "E"} <= names
    )


def _is_active_ic(comp, pins):
    if (
        _is_resistor(comp, pins)
        or _is_capacitor(comp, pins)
        or _is_inductor_or_bead(comp, pins)
        or _is_diode_or_tvs(comp, pins)
        or _is_testpoint(comp, pins)
        or _is_connector(comp, pins)
        or _is_transistor(comp, pins)
    ):
        return False
    return len(pins) >= 3


def _is_mcu_or_adc(comp, pins):
    """判定模拟信号接收端候选（主控 MCU 或独立 ADC 芯片均可接收模拟电压输出）。"""
    if not _is_active_ic(comp, pins):
        return False
    text = _comp_text(comp)
    names = {_norm_pin(p["name"]) for p in pins if p.get("name")}
    if _MCU_OR_ADC_RE.search(text):
        return True
    if any(
        re.match(r"^(?:PA|PB|PC|PD|PE|PF|PG|GPIO|AIN|ADC|IO)\d+", n)
        or n in {"NRST", "SWDIO", "SWCLK"}
        for n in names
    ):
        return True
    return len(pins) >= 16 and not ({"A0", "A1"} <= names or "ADDR" in names)


def _is_bus_host(comp, pins):
    """判定 I²C/SPI 数字总线主机候选，显式排除独立从机 ADC 及带地址脚外设。

    规则优先级：
    1) 仅接受有源 IC，且排除专用电流检测放大器/监测器与通用运放；
    2) 显式 MCU/MPU/CPU/SoC/FPGA/DSP 描述直接放行（避免描述含内置 ADC 的 MCU 被误杀）；
    3) 独立 ADC/DAC 及典型 I²C/SPI 从机外设描述（IO 扩展器、EEPROM、温感、RTC）直接排除；
    4) 带显式从机地址配置脚（ADDR*/ADR*/AD0/AD1/SA0/SA1 或 <=24 脚且同含 A0/A1）排除；
    5) 具备 MCU 典型端口/调试引脚（不含易与 IO 扩展器混淆的 IO\\d+ 或 AIN\\d+/ADC\\d+）放行；
    6) 无描述大封装芯片（>=16 脚）保留为低置信度候选（仍须人工确认）。
    """
    if (
        not _is_active_ic(comp, pins)
        or _is_dedicated_csa(comp)
        or _is_generic_opamp(comp)
    ):
        return False
    text = _comp_text(comp)
    names = {_norm_pin(p["name"]) for p in pins if p.get("name")}
    if _MCU_HOST_RE.search(text):
        return True
    if _PERIPHERAL_ADC_RE.search(text) or _SLAVE_PERIPHERAL_RE.search(text):
        return False
    has_slave_addr_pin = any(_SLAVE_ADDR_PIN_RE.match(n) for n in names) or (
        {"A0", "A1"} <= names and len(pins) <= 24
    )
    if has_slave_addr_pin:
        return False
    if any(_MCU_PIN_RE.match(n) or n in _MCU_SPECIAL_PINS for n in names):
        return True
    return len(pins) >= 16


def _is_dedicated_csa(comp):
    text = _comp_text(comp)
    return bool(_DEDICATED_CSA_RE.search(text))


def _is_generic_opamp(comp):
    text = _comp_text(comp)
    if _is_dedicated_csa(comp) or _AUDIO_AMP_RE.search(text):
        return False
    return bool(_OPAMP_RE.search(text))


def _is_control_loop_ic(comp, pins):
    if _is_dedicated_csa(comp):
        return False
    text = _comp_text(comp)
    names = {_norm_pin(p["name"]) for p in pins if p.get("name")}
    if _CONTROL_LOOP_RE.search(text):
        return True
    if "GATE" in names and bool(names & {"UVLO", "OVLO", "TIMER", "PGD"}):
        return True
    if bool(names & {"SW", "PH", "LX"}) and bool(names & {"FB", "VSENSE", "COMP", "BOOT"}):
        return True
    return "BAT" in names and bool(names & {"CHRG", "STDBY", "PROG", "TRKL", "STAT"})


class _BoardGraph:
    """统一封装双网表与离线工程的引脚/网络视图，同时严格隔离可信等级。"""

    def __init__(self, board, *, verification_level, sch=None, pcb=None):
        self.board = board
        self.verification_level = verification_level
        self.sch = sch
        self.pcb = pcb
        self.components = {c["ref"]: c for c in board["components"]}
        self.shunts = {s["ref"]: s for s in board.get("shunts", [])}
        self.pads_by_ref_num = {}
        self.pads_by_net = {}
        for p in board["pads"]:
            self.pads_by_ref_num.setdefault((p["ref"], str(p["num"])), []).append(p)
            if p.get("net"):
                self.pads_by_net.setdefault(p["net"], []).append(p)

        # 构建每个器件的规范引脚列表 [{number, name, net}]
        self.comp_pins = {}
        self.pin_index = {}
        if verification_level == "dual_netlist":
            for ref, entry in sch.items():
                plist = []
                for x in entry["pinInfoMap"].values():
                    rec = {
                        "number": str(x["number"]),
                        "name": str(x.get("name") or ""),
                        "net": str(x.get("net") or ""),
                    }
                    plist.append(rec)
                    self.pin_index[(ref, rec["number"])] = rec
                self.comp_pins[ref] = plist
        else:
            for c in board["components"]:
                ref = c["ref"]
                pnames = c.get("pin_names") or {}
                seen_nums = {}
                for p in board["pads"]:
                    if p["ref"] != ref:
                        continue
                    num = str(p["num"])
                    net = str(p.get("net") or "")
                    if num not in seen_nums:
                        seen_nums[num] = {
                            "number": num,
                            "name": str(pnames.get(num) or num),
                            "net": net,
                        }
                    elif net and not seen_nums[num]["net"]:
                        seen_nums[num]["net"] = net
                plist = list(seen_nums.values())
                self.comp_pins[ref] = plist
                for rec in plist:
                    self.pin_index[(ref, rec["number"])] = rec

        # 按网络索引 (ref, pin_rec)
        self.pins_by_net = {}
        for ref, plist in self.comp_pins.items():
            for rec in plist:
                if rec["net"]:
                    self.pins_by_net.setdefault(rec["net"], []).append((ref, rec))

    def pins(self, ref):
        return self.comp_pins.get(ref, [])

    def verify_pin(self, ref, num, uid=None, *, strict_region=True):
        """校验并返回端子记录。双网表模式下严格核对 sch/pcb/pad 三方一致。"""
        num = str(num)
        matches = [
            p
            for p in self.pads_by_ref_num.get((ref, num), [])
            if uid is None or uid == p["id"]
        ]
        if strict_region:
            p = unique(matches, ref + "." + num)
        else:
            if not matches:
                raise ValueError(f"{ref}.{num} 缺少实体焊盘")
            p = matches[0]

        if self.verification_level == "dual_netlist":
            for table in (self.sch, self.pcb):
                if ref not in table:
                    raise ValueError(f"{ref} 不在网表中")
                pin = unique(
                    (
                        x
                        for x in table[ref]["pinInfoMap"].values()
                        if str(x["number"]) == num
                    ),
                    ref + "." + num,
                )
                if pin["net"] != p["net"] or not p["net"]:
                    raise ValueError(f"{ref}.{num} 网表与铜面不符")
        elif not p.get("net"):
            raise ValueError(f"{ref}.{num} 焊盘网络为空")

        regions = {self.board["islands"][k]["region"] for k in p.get("islands", [])}
        if strict_region:
            region = unique(regions, ref + "." + num + " 导电区")
        else:
            region = next(iter(regions)) if len(regions) == 1 else None

        pin_rec = self.pin_index.get((ref, num))
        pin_name = pin_rec["name"] if pin_rec else num
        comp = self.components.get(ref, {})
        layers = p.get("layers") or []
        return {
            "ref": ref,
            "pad": num,
            "id": p["id"],
            "net": p["net"],
            "layer": layers[0] if layers else None,
            "region": region,
            "xy_mm": p["center_mm"],
            "source": p.get("mapping") or p["source"],
            "sheet": comp.get("sheet"),
            "pin": pin_name,
        }

    def is_forbidden_mid_net(self, net):
        """穿透中间网络禁穿判定：覆盖电源/地网名、任意 IC 电源/地引脚及高扇出网。"""
        if not net or _RAIL_NET_RE.match(net):
            return True
        if len(self.pads_by_net.get(net, [])) > _MAX_MID_NET_FANOUT:
            return True
        for ref, rec in self.pins_by_net.get(net, []):
            comp = self.components.get(ref)
            if not comp:
                continue
            if _is_active_ic(comp, self.pins(ref)) and _POWER_PIN_RE.match(
                _norm_pin(rec["name"])
            ):
                return True
        return False

    def passive_resistor_ohm(self, ref):
        comp = self.components.get(ref)
        if not comp:
            return None
        val = comp.get("resistance_ohm")
        if val is not None:
            return val
        if self.verification_level == "dual_netlist" and ref in self.sch:
            v = ohms(self.sch[ref]["props"].get("Value"))
            if v is not None:
                return v
        return ohms(comp.get("value"))

    def filter_caps_on_net(self, net, diff_peer_net=None):
        """审计挂载在指定网络上的 2 端滤波电容（绝不穿透电容传直流信号）。"""
        out = []
        seen = set()
        for ref, _rec in self.pins_by_net.get(net, []):
            if ref in seen:
                continue
            comp = self.components.get(ref)
            if not comp:
                continue
            plist = self.pins(ref)
            if not _is_capacitor(comp, plist) or len(plist) != 2:
                continue
            nets = [x["net"] for x in plist if x["net"]]
            if len(nets) != 2 or nets[0] == nets[1]:
                continue
            other = nets[1] if nets[0] == net else nets[0]
            kind = None
            if diff_peer_net and other == diff_peer_net:
                kind = "differential"
            elif _GROUND_NET_RE.match(other):
                kind = "to_ground"
            if kind:
                seen.add(ref)
                out.append(
                    {
                        "ref": ref,
                        "value": comp.get("value"),
                        "kind": kind,
                        "nets": sorted(nets),
                    }
                )
        return out


def _extract_diff_pairs(graph, ref):
    """严格配对器件的差分采样引脚，防止通道号碰撞或将双电源供电脚误判为采样端。"""
    comp = graph.components.get(ref, {})
    plist = graph.pins(ref)
    if comp.get("pin_names_conflict"):
        return []
    is_opamp = _is_generic_opamp(comp)
    is_csa = _is_dedicated_csa(comp)

    buckets = {}
    ambiguous = set()
    for rec in plist:
        norm = _norm_pin(rec["name"])
        if not norm:
            continue
        ch = stem = sign = None
        m = _DIFF_CH_SIGN_RE.fullmatch(norm)
        if m:
            ch, stem, sign = m[1], m[2], m[3]
        else:
            m = _DIFF_SIGN_RE.fullmatch(norm)
            if m and sum(bool(g) for g in (m[1], m[3], m[5])) <= 1:
                ch = m[1] or m[3] or m[5] or ""
                stem = m[2]
                sign = m[4]
            else:
                m = _DIFF_PNM_RE.fullmatch(norm)
                if m and sum(bool(g) for g in (m[1], m[3], m[5])) <= 1:
                    ch = m[1] or m[3] or m[5] or ""
                    stem = m[2]
                    sign = "+" if m[4] == "P" else "-"
        if stem is None:
            continue
        key = (ch, stem)
        group = buckets.setdefault(key, {})
        if sign in group:
            ambiguous.add(key)
        else:
            group[sign] = rec

    has_in_pair = any(
        k not in ambiguous and "+" in g and "-" in g and k[1] in ("IN", "VIN")
        for k, g in buckets.items()
    )
    pairs = []
    for (ch, stem), g in sorted(buckets.items()):
        if (ch, stem) in ambiguous or "+" not in g or "-" not in g:
            continue
        if stem == "VS":
            if has_in_pair or is_opamp:
                continue
            if not is_csa and (
                _RAIL_NET_RE.match(g["+"]["net"]) or _RAIL_NET_RE.match(g["-"]["net"])
            ):
                continue
        if stem == "S" and not is_csa:
            # 避免把其他芯片的普通 SP/SN 引脚（如外接分流驱动器）误归入未知差分对，
            # 仅当两端确实挂分流器时再结合器件角色判定。
            pass
        pairs.append((ch, stem, g["+"], g["-"]))
    return pairs


def _extract_out_pins(graph, ref):
    """按通道编号提取模拟输出引脚。"""
    out = {}
    ambiguous = set()
    for rec in graph.pins(ref):
        norm = _norm_pin(rec["name"])
        m = _OUT_PIN_RE.fullmatch(norm)
        if not m:
            continue
        if sum(bool(g) for g in (m[1], m[2], m[3])) > 1:
            continue
        ch = m[1] or m[2] or m[3] or ""
        if ch in out:
            ambiguous.add(ch)
        else:
            out[ch] = rec
    for ch in ambiguous:
        out.pop(ch, None)
    return out


def _extract_digital_bus(graph, ref):
    """识别器件的 I²C 或 SPI 数字监测总线及同总线主控候选。"""
    plist = graph.pins(ref)
    sda = [r for r in plist if _SDA_PIN_RE.fullmatch(_norm_pin(r["name"])) and r["net"]]
    scl = [r for r in plist if _SCL_PIN_RE.fullmatch(_norm_pin(r["name"])) and r["net"]]
    if len(sda) == 1 and len(scl) == 1 and sda[0]["net"] != scl[0]["net"]:
        sda_net, scl_net = sda[0]["net"], scl[0]["net"]
        if not _GROUND_NET_RE.match(sda_net) and not _GROUND_NET_RE.match(scl_net):
            sda_refs = {r for r, _ in graph.pins_by_net.get(sda_net, []) if r != ref}
            scl_refs = {r for r, _ in graph.pins_by_net.get(scl_net, []) if r != ref}
            hosts = []
            for h_ref in sorted(sda_refs & scl_refs):
                h_comp = graph.components.get(h_ref)
                if not h_comp or not _is_bus_host(h_comp, graph.pins(h_ref)):
                    continue
                h_sda = [
                    x for x in graph.pins(h_ref) if x["net"] == sda_net
                ]
                h_scl = [
                    x for x in graph.pins(h_ref) if x["net"] == scl_net
                ]
                if h_sda and h_scl:
                    hosts.append(
                        {
                            "ref": h_ref,
                            "part": h_comp.get("part"),
                            "sda_pin": h_sda[0]["number"],
                            "sda_pin_name": h_sda[0]["name"],
                            "scl_pin": h_scl[0]["number"],
                            "scl_pin_name": h_scl[0]["name"],
                        }
                    )
            return {
                "output_type": "digital_i2c",
                "bus_pins": {"sda": sda[0], "scl": scl[0]},
                "nets": {"sda": sda_net, "scl": scl_net},
                "host_candidates": hosts,
            }

    sclk = [r for r in plist if _SPI_CLK_RE.fullmatch(_norm_pin(r["name"])) and r["net"]]
    data = [r for r in plist if _SPI_DATA_RE.fullmatch(_norm_pin(r["name"])) and r["net"]]
    cs = [r for r in plist if _SPI_CS_RE.fullmatch(_norm_pin(r["name"])) and r["net"]]
    if len(sclk) == 1 and data and len(cs) == 1:
        bus_nets = {sclk[0]["net"], cs[0]["net"], *(x["net"] for x in data)}
        if not any(_GROUND_NET_RE.match(n) for n in bus_nets):
            shared = None
            for n in bus_nets:
                refs_n = {r for r, _ in graph.pins_by_net.get(n, []) if r != ref}
                shared = refs_n if shared is None else (shared & refs_n)
            hosts = []
            for h_ref in sorted(shared or ()):
                h_comp = graph.components.get(h_ref)
                if not h_comp or not _is_bus_host(h_comp, graph.pins(h_ref)):
                    continue
                hosts.append(
                    {
                        "ref": h_ref,
                        "part": h_comp.get("part"),
                        "pins": [
                            {"pad": x["number"], "pin": x["name"], "net": x["net"]}
                            for x in graph.pins(h_ref)
                            if x["net"] in bus_nets
                        ],
                    }
                )
            return {
                "output_type": "digital_spi",
                "bus_pins": {"sclk": sclk[0], "cs": cs[0], "data": data},
                "nets": sorted(bus_nets),
                "host_candidates": hosts,
            }
    return None


def _audit_input_mid_net(graph, mid_net, amp_ref, amp_pin_num):
    """严格审计输入侧 1 跳中间网络的全部邻接器件，确保唯一无歧义无源串联路径。"""
    if graph.is_forbidden_mid_net(mid_net):
        return None
    series_candidates = []
    seen_res = set()
    for n_ref, n_rec in graph.pins_by_net.get(mid_net, []):
        if n_ref == amp_ref and n_rec["number"] == amp_pin_num:
            continue
        comp = graph.components.get(n_ref)
        if not comp:
            return None
        plist = graph.pins(n_ref)
        if _is_capacitor(comp, plist) and len(plist) == 2:
            continue
        if _is_diode_or_tvs(comp, plist) or _is_testpoint(comp, plist):
            continue
        if _is_resistor(comp, plist) and len(plist) == 2 and n_ref not in graph.shunts:
            if n_ref in seen_res:
                return None
            seen_res.add(n_ref)
            nets = [x["net"] for x in plist if x["net"]]
            if len(nets) != 2 or nets[0] == nets[1]:
                return None
            other_net = nets[1] if nets[0] == mid_net else nets[0]
            ohm = graph.passive_resistor_ohm(n_ref)
            if ohm is None or ohm < 0 or ohm > _MAX_INPUT_SERIES_OHM:
                return None
            if _GROUND_NET_RE.match(other_net):
                # 对地分压/偏置电阻不应静默视为纯净串联采样路径，阻断以防误穿。
                return None
            series_candidates.append(
                {
                    "ref": n_ref,
                    "ohm": ohm,
                    "value": comp.get("value"),
                    "from_net": mid_net,
                    "to_net": other_net,
                    "pins": [x["number"] for x in plist],
                }
            )
            continue
        # 任何其他有源芯片、连接器、晶体管、电感或未知器件均直接阻断 1 跳穿透。
        return None

    if len(series_candidates) != 1:
        return None
    return series_candidates[0]


def _resolve_input_to_shunts(graph, amp_ref, amp_pin, shunt_net_map):
    """将放大器/监测器输入脚解析至分流器端子网络（仅允许 0 跳或唯一审计 1 跳）。"""
    net = amp_pin["net"]
    if not net:
        return None
    if net in shunt_net_map:
        return {
            "hops": 0,
            "amp_pin": amp_pin,
            "target_net": net,
            "via": [],
            "shunt_refs": set(shunt_net_map[net]),
        }
    step = _audit_input_mid_net(graph, net, amp_ref, amp_pin["number"])
    if step is None:
        return None
    target_net = step["to_net"]
    if target_net not in shunt_net_map:
        return None
    return {
        "hops": 1,
        "amp_pin": amp_pin,
        "target_net": target_net,
        "via": [step],
        "shunt_refs": set(shunt_net_map[target_net]),
    }


def _collect_receivers_on_net(graph, net, exclude_ref):
    """收集网络上的有效信号接收端（MCU/ADC 引脚或信号连接器，排除电源/MOSFET 栅极/无源件）。"""
    if not net or _RAIL_NET_RE.match(net):
        return []
    receivers = []
    for n_ref, n_rec in graph.pins_by_net.get(net, []):
        if n_ref == exclude_ref:
            continue
        comp = graph.components.get(n_ref)
        if not comp:
            continue
        plist = graph.pins(n_ref)
        if (
            _is_resistor(comp, plist)
            or _is_capacitor(comp, plist)
            or _is_inductor_or_bead(comp, plist)
            or _is_diode_or_tvs(comp, plist)
            or _is_testpoint(comp, plist)
            or _is_transistor(comp, plist)
        ):
            continue
        if _POWER_PIN_RE.match(_norm_pin(n_rec["name"])):
            continue
        kind = (
            "mcu_or_adc"
            if _is_mcu_or_adc(comp, plist)
            else "connector"
            if _is_connector(comp, plist)
            else "active_ic"
        )
        receivers.append((n_ref, n_rec, kind))
    return receivers


def _resolve_output_chain(graph, amp_ref, out_pin, *, feedback_in_minus_net=None):
    """解析模拟输出脚至接收端（允许 0 跳或唯一审计 1 跳输出串联滤波电阻）。"""
    out_net = out_pin["net"]
    if not out_net or _RAIL_NET_RE.match(out_net):
        return None

    direct_rx = _collect_receivers_on_net(graph, out_net, amp_ref)
    out_caps = graph.filter_caps_on_net(out_net)
    if direct_rx:
        return {
            "hops": 0,
            "out_net": out_net,
            "adc_net": out_net,
            "via": [],
            "filter_caps": out_caps,
            "receivers": direct_rx,
        }

    # 1 跳输出串联电阻路径（必须严格审计中间网络）
    if graph.is_forbidden_mid_net(out_net):
        return None

    series_candidates = []
    seen_res = set()
    for n_ref, n_rec in graph.pins_by_net.get(out_net, []):
        if n_ref == amp_ref and n_rec["number"] == out_pin["number"]:
            continue
        comp = graph.components.get(n_ref)
        if not comp:
            return None
        plist = graph.pins(n_ref)
        if _is_capacitor(comp, plist) and len(plist) == 2:
            continue
        if _is_diode_or_tvs(comp, plist) or _is_testpoint(comp, plist):
            continue
        if _is_resistor(comp, plist) and len(plist) == 2 and n_ref not in graph.shunts:
            if n_ref in seen_res:
                return None
            seen_res.add(n_ref)
            nets = [x["net"] for x in plist if x["net"]]
            if len(nets) != 2 or nets[0] == nets[1]:
                return None
            other_net = nets[1] if nets[0] == out_net else nets[0]
            if feedback_in_minus_net and other_net == feedback_in_minus_net:
                # 运放反馈电阻（OUT -> IN-），不是输出串联滤波电阻。
                continue
            if _GROUND_NET_RE.match(other_net):
                # 输出下拉电阻，不穿透。
                continue
            ohm = graph.passive_resistor_ohm(n_ref)
            if ohm is None or ohm < 0 or ohm > _MAX_OUTPUT_SERIES_OHM:
                return None
            rx = _collect_receivers_on_net(graph, other_net, amp_ref)
            if rx:
                series_candidates.append(
                    (
                        {
                            "ref": n_ref,
                            "ohm": ohm,
                            "value": comp.get("value"),
                            "from_net": out_net,
                            "to_net": other_net,
                            "pins": [x["number"] for x in plist],
                        },
                        other_net,
                        rx,
                    )
                )
            continue
        # 若输出中间网络连有未知有源器件，保守阻断 1 跳。
        return None

    if len(series_candidates) != 1:
        return None
    step, adc_net, rx = series_candidates[0]
    all_caps = out_caps + [
        c
        for c in graph.filter_caps_on_net(adc_net)
        if c["ref"] not in {x["ref"] for x in out_caps}
    ]
    return {
        "hops": 1,
        "out_net": out_net,
        "adc_net": adc_net,
        "via": [step],
        "filter_caps": all_caps,
        "receivers": rx,
    }


def _shunt_terminals_info(graph, shunt_ref, plus_net, minus_net):
    """解析 2 端或 4 端 Kelvin 分流器的采样端与功率端信息。"""
    shunt = graph.shunts[shunt_ref]
    comp = graph.components.get(shunt_ref, {})
    pnames = comp.get("pin_names") or {}
    pins = shunt["pins"]
    distinct_nets = {p["net"] for p in pins if p.get("net")}
    sense_plus_pads = [p for p in pins if p.get("net") == plus_net]
    sense_minus_pads = [p for p in pins if p.get("net") == minus_net]
    other_pads = [
        p for p in pins if p.get("net") not in (plus_net, minus_net)
    ]

    kelvin_4wire = len(pins) == 4
    pairing_confirmed = False
    if kelvin_4wire:
        sense_names = [
            _norm_pin(pnames.get(str(p["num"]), ""))
            for p in sense_plus_pads + sense_minus_pads
        ]
        power_names = [
            _norm_pin(pnames.get(str(p["num"]), "")) for p in other_pads
        ]
        if (
            len(other_pads) == 2
            and all(_SHUNT_SENSE_PIN_RE.match(n) for n in sense_names if n)
            and all(_SHUNT_POWER_PIN_RE.match(n) for n in power_names if n)
            and any(sense_names)
            and any(power_names)
        ):
            pairing_confirmed = True

    return {
        "kelvin_4wire": kelvin_4wire,
        "pad_count": len(pins),
        "distinct_net_count": len(distinct_nets),
        "pairing_confirmed": pairing_confirmed,
        "sense_plus_pads": [str(p["num"]) for p in sense_plus_pads],
        "sense_minus_pads": [str(p["num"]) for p in sense_minus_pads],
        "power_pads": [
            {"pad": str(p["num"]), "net": p.get("net")} for p in other_pads
        ],
    }


def _try_half_bridge_direct(graph, amp_ref, shunt_ref, byname, ohm):
    """尝试按既有严格规则识别半桥直连模拟差分通道（100% 兼容 FOC R02）。"""
    if graph.verification_level != "dual_netlist":
        return None
    shunt = graph.shunts[shunt_ref]
    if len(shunt["pins"]) != 2:
        return None
    if shunt.get("value_conflict"):
        return None
    sch, pcb = graph.sch, graph.pcb
    components = graph.components
    if not ohm or any(ohms(t[shunt_ref]["props"].get("Value")) != ohm for t in (sch, pcb)):
        raise ValueError(shunt_ref + " 阻值不一致")
    for device in (shunt_ref, amp_ref):
        if any(
            t[device]["props"].get("Manufacturer Part") != components[device]["part"]
            for t in (sch, pcb)
        ):
            raise ValueError(device + " 型号不一致")

    pos, neg, out = [
        graph.verify_pin(amp_ref, byname[k]["number"], strict_region=True)
        for k in ("IN+", "IN-", "OUT")
    ]
    b = graph.board
    adc_candidates = [
        p
        for p in b["pads"]
        if p["net"] == out["net"] and p["ref"] != amp_ref
    ]
    if len(adc_candidates) != 1:
        return None
    adc = graph.verify_pin(
        adc_candidates[0]["ref"], adc_candidates[0]["num"], strict_region=True
    )

    fets = [
        r
        for r in sch
        if {"S", "G", "D"} <= {p["name"] for p in graph.pins(r)}
    ]
    if not fets:
        return None
    pair = {pos["net"], neg["net"]}

    def terminals(r, p):
        pads = [q for q in b["pads"] if q["ref"] == r and q["num"] == p["number"]]
        if not pads:
            raise ValueError(r + " 缺少实体焊盘")
        return [graph.verify_pin(r, p["number"], q["id"], strict_region=True) for q in pads]

    def group(pin_name):
        return [
            q
            for r in fets
            for p in graph.pins(r)
            if p["name"] == pin_name and p["net"] in pair
            for q in terminals(r, p)
        ]

    high, low = group("S"), group("D")
    common_phase = {p["net"] for p in high} & {p["net"] for p in low}
    if len(common_phase) != 1:
        return None
    phase = next(iter(common_phase))
    motor = unique(pair - {phase}, amp_ref + " 负载网")

    def end(net):
        p = unique((p for p in shunt["pins"] if p["net"] == net), shunt_ref)
        return graph.verify_pin(shunt_ref, p["num"], strict_region=True)

    a, z = end(phase), end(motor)
    plated_wires = [
        p for p in b["pads"] if p["net"] == motor and p["plated"]
    ]
    if len(plated_wires) != 1:
        return None
    wire = graph.verify_pin(
        plated_wires[0]["ref"], plated_wires[0]["num"], strict_region=True
    )
    polarity = 1 if pos["region"] == a["region"] else -1
    if (
        any(p["region"] != a["region"] for p in high + low)
        or wire["region"] != z["region"]
        or {pos["region"], neg["region"]} != {a["region"], z["region"]}
        or out["region"] != adc["region"]
    ):
        raise ValueError(amp_ref + " 端点物理断开")

    def rail(grp, pin_name):
        return unique(
            {
                t["net"]
                for r in {q["ref"] for q in grp}
                for p in graph.pins(r)
                if p["name"] == pin_name
                for t in terminals(r, p)
            },
            amp_ref + " 桥臂电源端",
        )

    return {
        "name": out["net"],
        "shunt": shunt_ref,
        "part": components[shunt_ref]["part"],
        "ohm": ohm,
        "amp": amp_ref,
        "amp_part": components[amp_ref]["part"],
        "shunt_in": a,
        "shunt_out": z,
        "sense_plus": pos,
        "sense_minus": neg,
        "output": out,
        "adc": adc,
        "sink": wire,
        "high": high,
        "low": low,
        "high_rail": rail(high, "D"),
        "low_rail": rail(low, "S"),
        "polarity": polarity,
        "topology": "half_bridge_direct_differential",
        "output_type": "analog_adc",
        "verification_level": "dual_netlist",
        "dual_netlist_verified": True,
        "needs_confirmation": False,
        "missing_inputs": [],
        "evidence_chain": {
            "shunt": shunt_ref,
            "shunt_ohm": ohm,
            "amp": amp_ref,
            "amp_part": components[amp_ref]["part"],
            "kelvin_4wire": False,
            "sense_plus_path": {"hops": 0, "net": pos["net"], "via": []},
            "sense_minus_path": {"hops": 0, "net": neg["net"], "via": []},
            "input_filter_caps": [],
            "output_path": {
                "hops": 0,
                "out_net": out["net"],
                "adc_net": adc["net"],
                "via": [],
                "filter_caps": [],
                "receivers": [
                    {"ref": adc["ref"], "pad": adc["pad"], "pin": adc["pin"], "kind": "mcu_or_adc"}
                ],
            },
        },
    }


def _check_control_loop(graph, ref, shunt_net_map):
    """识别并显式排除热插拔/充电/电源内环限流控制回路（绝不计入采样通道）。"""
    comp = graph.components.get(ref)
    if not comp:
        return None
    plist = graph.pins(ref)
    if not _is_active_ic(comp, plist) or not _is_control_loop_ic(comp, plist):
        return None
    # 安全兜底：若控制器本身带 I²C/SPI 遥测总线或有模拟采样输出到 MCU/ADC，则不静默排除。
    if _extract_digital_bus(graph, ref) is not None:
        return None
    out_pins = _extract_out_pins(graph, ref)
    for op in out_pins.values():
        rx = _resolve_output_chain(graph, ref, op)
        if rx and any(k == "mcu_or_adc" for _, _, k in rx["receivers"]):
            return None

    # 查找跨接分流器的感测引脚对
    by_norm = {_norm_pin(r["name"]): r for r in plist if r["name"] and r["net"]}
    candidate_pairs = []
    for _ch, _stem, p_plus, p_minus in _extract_diff_pairs(graph, ref):
        candidate_pairs.append((p_plus, p_minus))
    for a_name, b_name in (
        ("SEN", "VIN"),
        ("SENSE", "VIN"),
        ("CS", "VIN"),
        ("ISENSE", "VIN"),
        ("VS", "VIN"),
        ("VS", "BAT"),
        ("VS", "VBAT"),
        ("CS", "BAT"),
        ("SENSE", "BAT"),
        ("ISENSE", "BAT"),
        ("CS", "GND"),
        ("ISENSE", "GND"),
        ("SNS", "GND"),
    ):
        if a_name in by_norm and b_name in by_norm:
            candidate_pairs.append((by_norm[a_name], by_norm[b_name]))

    found = []
    seen = set()
    for p1, p2 in candidate_pairs:
        if p1["net"] == p2["net"]:
            continue
        r1 = _resolve_input_to_shunts(graph, ref, p1, shunt_net_map)
        r2 = _resolve_input_to_shunts(graph, ref, p2, shunt_net_map)
        if not r1 or not r2 or r1["target_net"] == r2["target_net"]:
            continue
        common_shunts = sorted(r1["shunt_refs"] & r2["shunt_refs"])
        if not common_shunts:
            continue
        for rs in common_shunts:
            if (rs, ref) in seen:
                continue
            seen.add((rs, ref))
            # 双网表模式下同样核对控制芯片相关引脚一致性
            t1 = graph.verify_pin(ref, p1["number"], strict_region=False)
            t2 = graph.verify_pin(ref, p2["number"], strict_region=False)
            found.append(
                {
                    "topology": "control_loop_non_sampling",
                    "output_type": "none",
                    "shunt": rs,
                    "ic": ref,
                    "ic_part": comp.get("part"),
                    "sense_pins": [
                        {"pad": t1["pad"], "pin": t1["pin"], "net": t1["net"]},
                        {"pad": t2["pad"], "pin": t2["pin"], "net": t2["net"]},
                    ],
                    "verification_level": graph.verification_level,
                    "verified_no_adc_or_bus_output": True,
                    "excluded_from_sampling_channels": True,
                    "reason": "热插拔/充电/电源管理内环限流控制回路，无外部 ADC 或数字电流采样输出，不计入采样通道",
                }
            )
    return found


def _check_opamp_feedback(graph, ref, shunt_net_map):
    """识别单端/通用运放带反馈网络拓扑，严格标为 opamp_feedback_review / NEEDS_REVIEW。"""
    comp = graph.components.get(ref)
    if not comp:
        return []
    plist = graph.pins(ref)
    if not _is_active_ic(comp, plist) or not _is_generic_opamp(comp):
        return []
    pairs = _extract_diff_pairs(graph, ref)
    outs = _extract_out_pins(graph, ref)
    results = []
    seen = set()

    for ch, _stem, p_plus, p_minus in pairs:
        out_pin = outs.get(ch) or (outs.get("") if len(outs) == 1 else None)
        if not out_pin or not out_pin["net"]:
            continue
        # 排除单位增益电压跟随器（OUT 直接短接 IN-）
        if out_pin["net"] == p_minus["net"]:
            continue
        # 核查反馈电阻（OUT <-> IN-）与反馈分压对地电阻（IN- <-> GND）
        fb_resistors = []
        for n_ref, _n_rec in graph.pins_by_net.get(p_minus["net"], []):
            if n_ref == ref or n_ref in graph.shunts:
                continue
            r_comp = graph.components.get(n_ref)
            if not r_comp:
                continue
            r_pins = graph.pins(n_ref)
            if not _is_resistor(r_comp, r_pins) or len(r_pins) != 2:
                continue
            nets = {x["net"] for x in r_pins if x["net"]}
            if nets == {out_pin["net"], p_minus["net"]}:
                fb_resistors.append(
                    {
                        "ref": n_ref,
                        "role": "feedback",
                        "ohm": graph.passive_resistor_ohm(n_ref),
                        "value": r_comp.get("value"),
                        "nets": sorted(nets),
                    }
                )
            elif p_minus["net"] in nets and any(
                _GROUND_NET_RE.match(x) for x in nets - {p_minus["net"]}
            ):
                fb_resistors.append(
                    {
                        "ref": n_ref,
                        "role": "gain_to_ground",
                        "ohm": graph.passive_resistor_ohm(n_ref),
                        "value": r_comp.get("value"),
                        "nets": sorted(nets),
                    }
                )
        has_feedback = any(x["role"] == "feedback" for x in fb_resistors)

        # 检查 IN+ 或 IN- 是否经 0/1 跳接分流器非地端
        r_plus = _resolve_input_to_shunts(graph, ref, p_plus, shunt_net_map)
        r_minus = _resolve_input_to_shunts(graph, ref, p_minus, shunt_net_map)

        matched_shunts = []
        mode = None
        if r_plus and r_minus and r_plus["target_net"] != r_minus["target_net"]:
            common = sorted(r_plus["shunt_refs"] & r_minus["shunt_refs"])
            if common:
                matched_shunts = common
                mode = "differential_opamp"
        if not matched_shunts and has_feedback:
            for side_name, resolved in (("plus", r_plus), ("minus", r_minus)):
                if not resolved or _GROUND_NET_RE.match(resolved["target_net"]):
                    continue
                for rs in sorted(resolved["shunt_refs"]):
                    s_nets = {
                        p["net"] for p in graph.shunts[rs]["pins"] if p.get("net")
                    }
                    other_nets = s_nets - {resolved["target_net"]}
                    if other_nets and all(_GROUND_NET_RE.match(n) for n in other_nets):
                        matched_shunts.append(rs)
                        mode = f"low_side_non_inverting_{side_name}"
                if matched_shunts:
                    break

        if not matched_shunts:
            continue

        out_chain = _resolve_output_chain(
            graph, ref, out_pin, feedback_in_minus_net=p_minus["net"]
        )
        if not out_chain or not any(
            k in ("mcu_or_adc", "connector") for _, _, k in out_chain["receivers"]
        ):
            continue

        rs = matched_shunts[0]
        if (rs, ref, ch) in seen:
            continue
        seen.add((rs, ref, ch))

        # 核验引脚一致性
        t_plus = graph.verify_pin(ref, p_plus["number"], strict_region=False)
        t_minus = graph.verify_pin(ref, p_minus["number"], strict_region=False)
        t_out = graph.verify_pin(ref, out_pin["number"], strict_region=False)
        for via in (r_plus["via"] if r_plus else []) + (r_minus["via"] if r_minus else []) + out_chain["via"]:
            for pnum in via["pins"]:
                graph.verify_pin(via["ref"], pnum, strict_region=False)
        rx_entries = []
        for rx_ref, rx_pin, rx_kind in out_chain["receivers"]:
            t_rx = graph.verify_pin(rx_ref, rx_pin["number"], strict_region=False)
            rx_entries.append({**t_rx, "kind": rx_kind})

        shunt = graph.shunts[rs]
        missing = [
            "运放反馈网络增益与极性人工复核",
            "实际电流方向",
            "电流入口和出口",
            "Kelvin 取样位置与接触区",
        ]
        if graph.verification_level != "dual_netlist":
            missing.append("外部双网表一致性核验")
        else:
            pcb_val = graph.pcb[rs]["props"].get("Value")
            sch_val = graph.sch[rs]["props"].get("Value")
            if not pcb_val or not sch_val:
                missing.append("双网表部分缺失分流器 Value 字段")
            elif ohms(pcb_val) != ohms(sch_val):
                raise ValueError(f"{rs} 双网表阻值不一致")
        if shunt.get("value_conflict"):
            missing.append("Value 与 Manufacturer Part 阻值冲突待核实")
        if len(matched_shunts) > 1:
            missing.append("并联分流器等效阻值与均流待人工确认")

        primary_rx = rx_entries[0] if len(rx_entries) == 1 else None
        results.append(
            {
                "name": out_chain["adc_net"],
                "shunt": rs,
                "part": graph.components[rs]["part"],
                "ohm": None if len(matched_shunts) > 1 or shunt.get("value_conflict") else shunt["resistance_ohm"],
                "amp": ref,
                "amp_part": comp.get("part"),
                "unit": ch or "1",
                "sense_plus": t_plus,
                "sense_minus": t_minus,
                "output": t_out,
                "adc": primary_rx,
                "receivers": rx_entries,
                "polarity": None,
                "topology": "opamp_feedback_review",
                "output_type": "opamp_feedback_review",
                "review_status": "NEEDS_REVIEW",
                "verification_level": graph.verification_level,
                "dual_netlist_verified": graph.verification_level == "dual_netlist",
                "needs_confirmation": True,
                "missing_inputs": missing,
                "evidence_chain": {
                    "mode": mode,
                    "shunt": rs,
                    "parallel_shunts": matched_shunts if len(matched_shunts) > 1 else [],
                    "shunt_ohm": shunt["resistance_ohm"],
                    "value_conflict": shunt.get("value_conflict"),
                    "amp": ref,
                    "amp_part": comp.get("part"),
                    "sense_plus_path": {
                        "hops": r_plus["hops"] if r_plus else None,
                        "net": p_plus["net"],
                        "target_net": r_plus["target_net"] if r_plus else None,
                        "via": r_plus["via"] if r_plus else [],
                    },
                    "sense_minus_path": {
                        "hops": r_minus["hops"] if r_minus else None,
                        "net": p_minus["net"],
                        "target_net": r_minus["target_net"] if r_minus else None,
                        "via": r_minus["via"] if r_minus else [],
                    },
                    "feedback_network": fb_resistors,
                    "output_path": {
                        "hops": out_chain["hops"],
                        "out_net": out_chain["out_net"],
                        "adc_net": out_chain["adc_net"],
                        "via": out_chain["via"],
                        "filter_caps": out_chain["filter_caps"],
                        "receivers": [
                            {
                                "ref": r["ref"],
                                "pad": r["pad"],
                                "pin": r["pin"],
                                "kind": r["kind"],
                            }
                            for r in rx_entries
                        ],
                    },
                },
            }
        )
    return results


def _identify_graph(graph):
    """在统一图视图上执行 5 类显式拓扑分层识别。"""
    shunt_net_map = {}
    for rs, s in graph.shunts.items():
        nets = {p["net"] for p in s["pins"] if p.get("net")}
        if len(nets) < 2:
            continue
        for net in nets:
            shunt_net_map.setdefault(net, set()).add(rs)

    channels = []
    excluded_loops = []
    seen_channel_keys = set()

    if not shunt_net_map:
        return channels, excluded_loops

    refs = sorted(graph.comp_pins)
    for ref in refs:
        comp = graph.components.get(ref)
        if not comp:
            continue
        plist = graph.pins(ref)
        if not _is_active_ic(comp, plist):
            continue

        # 1. 优先识别并排除热插拔/充电/电源管理内环控制回路
        ctrl = _check_control_loop(graph, ref, shunt_net_map)
        if ctrl:
            excluded_loops.extend(ctrl)
            continue

        # 2. 通用运放带反馈网络 -> opamp_feedback_review (NEEDS_REVIEW)
        if _is_generic_opamp(comp):
            channels.extend(_check_opamp_feedback(graph, ref, shunt_net_map))
            continue

        # 3. 差分采样输入对（覆盖半桥直连、母线/多通道模拟差分、I²C/SPI 数字电流监测器）
        pairs = _extract_diff_pairs(graph, ref)
        if not pairs:
            continue
        outs = _extract_out_pins(graph, ref)
        bus = _extract_digital_bus(graph, ref)

        for ch, stem, p_plus, p_minus in pairs:
            if not p_plus["net"] or not p_minus["net"]:
                continue
            if p_plus["net"] == p_minus["net"]:
                # 双网表模式下先核对是否因原理图/PCB 篡改导致伪同网
                if graph.verification_level == "dual_netlist":
                    graph.verify_pin(ref, p_plus["number"], strict_region=False)
                    graph.verify_pin(ref, p_minus["number"], strict_region=False)
                continue
            r_plus = _resolve_input_to_shunts(graph, ref, p_plus, shunt_net_map)
            r_minus = _resolve_input_to_shunts(graph, ref, p_minus, shunt_net_map)
            if not r_plus or not r_minus:
                continue
            if r_plus["target_net"] == r_minus["target_net"]:
                continue
            common_shunts = sorted(r_plus["shunt_refs"] & r_minus["shunt_refs"])
            if not common_shunts:
                continue

            rs = common_shunts[0]
            if (rs, ref, ch) in seen_channel_keys:
                continue

            # 3a. 检查是否满足既有半桥直连模拟差分（双网表 + 0 跳 + 单分流 + 精确 IN+/IN-/OUT）
            if (
                len(common_shunts) == 1
                and r_plus["hops"] == 0
                and r_minus["hops"] == 0
                and graph.verification_level == "dual_netlist"
            ):
                byname = {p["name"]: p for p in plist}
                if {"IN+", "IN-", "OUT"} <= byname.keys() and {
                    byname["IN+"]["net"],
                    byname["IN-"]["net"],
                } == {r_plus["target_net"], r_minus["target_net"]}:
                    hb = _try_half_bridge_direct(
                        graph, ref, rs, byname, graph.shunts[rs]["resistance_ohm"]
                    )
                    if hb is not None:
                        seen_channel_keys.add((rs, ref, ch))
                        channels.append(hb)
                        continue

            # 双网表模式下核验全部链路涉及引脚的一致性
            t_plus = graph.verify_pin(ref, p_plus["number"], strict_region=False)
            t_minus = graph.verify_pin(ref, p_minus["number"], strict_region=False)
            for via in r_plus["via"] + r_minus["via"]:
                for pnum in via["pins"]:
                    graph.verify_pin(via["ref"], pnum, strict_region=False)

            shunt = graph.shunts[rs]
            shunt_term_info = _shunt_terminals_info(
                graph, rs, r_plus["target_net"], r_minus["target_net"]
            )
            # 审计输入差分与对地滤波电容
            in_caps = []
            seen_caps = set()
            for cap in (
                graph.filter_caps_on_net(p_plus["net"], diff_peer_net=p_minus["net"])
                + graph.filter_caps_on_net(p_minus["net"], diff_peer_net=p_plus["net"])
            ):
                if cap["ref"] not in seen_caps:
                    seen_caps.add(cap["ref"])
                    in_caps.append(cap)

            # 校验双网表分流阻值一致性（允许单侧缺失但记入缺项，若双侧非空且矛盾则报错）
            missing = [
                "实际电流方向",
                "电流入口和出口",
                "相对电流正向的极性",
                "Kelvin 取样位置与接触区",
            ]
            if graph.verification_level != "dual_netlist":
                missing.append("外部双网表一致性核验")
            else:
                sch_v = graph.sch[rs]["props"].get("Value")
                pcb_v = graph.pcb[rs]["props"].get("Value")
                if not sch_v or not pcb_v:
                    missing.append("双网表部分缺失分流器 Value 字段")
                elif ohms(sch_v) != ohms(pcb_v):
                    raise ValueError(f"{rs} 双网表阻值不一致")

            if shunt.get("value_conflict"):
                missing.append("Value 与 Manufacturer Part 阻值冲突待核实")
            if len(common_shunts) > 1:
                missing.append("并联分流器等效阻值与均流待人工确认")
            if shunt_term_info["kelvin_4wire"] and not shunt_term_info["pairing_confirmed"]:
                missing.append("四端分流器功率端/采样端内部配对确认")
            if t_plus["region"] is None or t_minus["region"] is None:
                missing.append("物理连通区待复验")

            # 3b. I²C / SPI 数字电流/功率监测器（无模拟 OUT -> ADC）
            out_pin = outs.get(ch) or (outs.get("") if len(outs) == 1 else None)
            out_chain = (
                _resolve_output_chain(graph, ref, out_pin) if out_pin else None
            )
            if bus is not None and out_chain is None:
                # 核验数字总线引脚双网表一致性
                bus_pin_objs = {}
                if bus["output_type"] == "digital_i2c":
                    for bk in ("sda", "scl"):
                        bp = bus["bus_pins"][bk]
                        bus_pin_objs[bk] = graph.verify_pin(
                            ref, bp["number"], strict_region=False
                        )
                else:
                    for bk in ("sclk", "cs"):
                        bp = bus["bus_pins"][bk]
                        bus_pin_objs[bk] = graph.verify_pin(
                            ref, bp["number"], strict_region=False
                        )
                    bus_pin_objs["data"] = [
                        graph.verify_pin(ref, bp["number"], strict_region=False)
                        for bp in bus["bus_pins"]["data"]
                    ]
                seen_channel_keys.add((rs, ref, ch))
                ch_name = f"{ref}_{rs}" if not ch else f"{ref}_CH{ch}_{rs}"
                channels.append(
                    {
                        "name": ch_name,
                        "shunt": rs,
                        "part": graph.components[rs]["part"],
                        "ohm": None
                        if len(common_shunts) > 1 or shunt.get("value_conflict")
                        else shunt["resistance_ohm"],
                        "amp": ref,
                        "amp_part": comp.get("part"),
                        "unit": ch or None,
                        "sense_plus": t_plus,
                        "sense_minus": t_minus,
                        "output": None,
                        "adc": None,
                        "bus": {
                            "type": bus["output_type"],
                            "nets": bus["nets"],
                            "pins": bus_pin_objs,
                            "host_candidates": bus["host_candidates"],
                        },
                        "polarity": None,
                        "topology": "digital_current_monitor",
                        "output_type": bus["output_type"],
                        "verification_level": graph.verification_level,
                        "dual_netlist_verified": graph.verification_level == "dual_netlist",
                        "needs_confirmation": True,
                        "missing_inputs": missing,
                        "evidence_chain": {
                            "shunt": rs,
                            "parallel_shunts": common_shunts if len(common_shunts) > 1 else [],
                            "shunt_ohm": shunt["resistance_ohm"],
                            "value_conflict": shunt.get("value_conflict"),
                            "shunt_terminals": shunt_term_info,
                            "kelvin_4wire": shunt_term_info["kelvin_4wire"],
                            "amp": ref,
                            "amp_part": comp.get("part"),
                            "diff_stem": stem,
                            "sense_plus_path": {
                                "hops": r_plus["hops"],
                                "net": p_plus["net"],
                                "target_net": r_plus["target_net"],
                                "via": r_plus["via"],
                            },
                            "sense_minus_path": {
                                "hops": r_minus["hops"],
                                "net": p_minus["net"],
                                "target_net": r_minus["target_net"],
                                "via": r_minus["via"],
                            },
                            "input_filter_caps": in_caps,
                            "bus": {
                                "type": bus["output_type"],
                                "nets": bus["nets"],
                                "host_candidates": bus["host_candidates"],
                            },
                        },
                    }
                )
                continue

            # 3c. 母线/高侧/多通道双向模拟差分（含直连或 0 Ω / RC 滤波）
            if out_pin is not None and out_chain is not None:
                if not any(
                    k in ("mcu_or_adc", "connector")
                    for _, _, k in out_chain["receivers"]
                ):
                    continue
                t_out = graph.verify_pin(ref, out_pin["number"], strict_region=False)
                for via in out_chain["via"]:
                    for pnum in via["pins"]:
                        graph.verify_pin(via["ref"], pnum, strict_region=False)
                rx_entries = []
                for rx_ref, rx_pin, rx_kind in out_chain["receivers"]:
                    t_rx = graph.verify_pin(
                        rx_ref, rx_pin["number"], strict_region=False
                    )
                    rx_entries.append({**t_rx, "kind": rx_kind})
                primary_rx = rx_entries[0] if len(rx_entries) == 1 else None
                seen_channel_keys.add((rs, ref, ch))
                channels.append(
                    {
                        "name": out_chain["adc_net"],
                        "shunt": rs,
                        "part": graph.components[rs]["part"],
                        "ohm": None
                        if len(common_shunts) > 1 or shunt.get("value_conflict")
                        else shunt["resistance_ohm"],
                        "amp": ref,
                        "amp_part": comp.get("part"),
                        "unit": ch or None,
                        "sense_plus": t_plus,
                        "sense_minus": t_minus,
                        "output": t_out,
                        "adc": primary_rx,
                        "receivers": rx_entries,
                        "polarity": None,
                        "topology": "bus_differential_analog",
                        "output_type": "analog_adc",
                        "verification_level": graph.verification_level,
                        "dual_netlist_verified": graph.verification_level == "dual_netlist",
                        "needs_confirmation": True,
                        "missing_inputs": missing,
                        "evidence_chain": {
                            "shunt": rs,
                            "parallel_shunts": common_shunts if len(common_shunts) > 1 else [],
                            "shunt_ohm": shunt["resistance_ohm"],
                            "value_conflict": shunt.get("value_conflict"),
                            "shunt_terminals": shunt_term_info,
                            "kelvin_4wire": shunt_term_info["kelvin_4wire"],
                            "amp": ref,
                            "amp_part": comp.get("part"),
                            "diff_stem": stem,
                            "sense_plus_path": {
                                "hops": r_plus["hops"],
                                "net": p_plus["net"],
                                "target_net": r_plus["target_net"],
                                "via": r_plus["via"],
                            },
                            "sense_minus_path": {
                                "hops": r_minus["hops"],
                                "net": p_minus["net"],
                                "target_net": r_minus["target_net"],
                                "via": r_minus["via"],
                            },
                            "input_filter_caps": in_caps,
                            "output_path": {
                                "hops": out_chain["hops"],
                                "out_net": out_chain["out_net"],
                                "adc_net": out_chain["adc_net"],
                                "via": out_chain["via"],
                                "filter_caps": out_chain["filter_caps"],
                                "receivers": [
                                    {
                                        "ref": r["ref"],
                                        "pad": r["pad"],
                                        "pin": r["pin"],
                                        "kind": r["kind"],
                                    }
                                    for r in rx_entries
                                ],
                            },
                        },
                    }
                )

    channels.sort(key=lambda c: (c["name"], c["shunt"], c["amp"]))
    excluded_loops.sort(key=lambda x: (x["shunt"], x["ic"]))
    return channels, excluded_loops


def identify_board(board, project=None):
    """基于工程自带 SYMBOL 引脚与 PCB 焊盘网络离线识别采样链线索（无外部双网表）。"""
    graph = _BoardGraph(board, verification_level="project_only")
    channels, excluded_loops = _identify_graph(graph)
    files = (project or {}).get("files") or {}
    return {
        "pcb": board["uuid"],
        "input_sha256": digest(files) if files else None,
        "counts": board.get("counts"),
        "stack": board.get("stack"),
        "errors": [d for d in board.get("diagnostics", []) if d["level"] == "error"],
        "verification_level": "project_only",
        "dual_netlist_verified": False,
        "channels": channels,
        "excluded_loops": excluded_loops,
    }


def identify(data, nets):
    """基于同版 JLCEDA 双网表与物理连通区执行分层采样链识别。"""
    b = unique(data["pcbs"], "PCB")
    files = data["project"]["files"]
    if (
        b["uuid"] != nets["uuid"]
        or not files
        or any(nets["files"].get(k) != v for k, v in files.items())
    ):
        raise ValueError("网表与输入摘要或 PCB 身份不符")

    def index(side):
        rows = list(nets[side]["components"].values())
        by_ref = {x["props"]["Designator"]: x for x in rows}
        if len(rows) != len(by_ref):
            raise ValueError("重复位号，请人工消歧")
        return by_ref

    sch, pcb = index("schematic"), index("pcb")
    graph = _BoardGraph(b, verification_level="dual_netlist", sch=sch, pcb=pcb)
    channels, excluded_loops = _identify_graph(graph)

    return {
        "pcb": b["uuid"],
        "input_sha256": digest(files),
        "counts": b["counts"],
        "stack": b["stack"],
        "errors": [d for d in b["diagnostics"] if d["level"] == "error"],
        "verification_level": "dual_netlist",
        "dual_netlist_verified": True,
        "channels": channels,
        "excluded_loops": excluded_loops,
    }


def candidate(identified):
    """仅对显式标为双网表核验的半桥直连模拟差分通道建议上管源极均流，绝不自动进入求解。"""
    if (
        not isinstance(identified, dict)
        or identified.get("verification_level") != "dual_netlist"
    ):
        raise ValueError("仅双网表核验的半桥直连模拟差分通道支持自动生成候选工况，缺少或未通过双网表核验须人工确认")
    hb_channels = [
        c
        for c in identified.get("channels", [])
        if c.get("topology") == "half_bridge_direct_differential"
        and c.get("needs_confirmation") is False
    ]
    if not hb_channels or len(hb_channels) != len(identified.get("channels", [])):
        raise ValueError("仅双网表核验的半桥直连模拟差分通道支持自动生成候选工况，其他拓扑须人工确认")

    def selector(p):
        return {k: p[k] for k in ("ref", "pad", "net", "layer", "id")}

    channels = []
    for c in hb_channels:
        ends = {
            k: selector(c[k])
            for k in (
                "shunt_in",
                "shunt_out",
                "sense_plus",
                "sense_minus",
                "output",
                "adc",
                "sink",
            )
        }
        sources = [dict(selector(p), weight=1 / len(c["high"])) for p in c["high"]]
        legacy_evidence = {k: c[k] for k in _LEGACY_EVIDENCE_KEYS if k in c}
        channels.append(
            dict(
                name=c["name"],
                direction=1,
                polarity=c["polarity"],
                sources=sources,
                **ends,
                ohm=c["ohm"],
                evidence=legacy_evidence,
            )
        )
    return {
        "engine": "differential",
        "pcb": identified["pcb"],
        "input_sha256": identified["input_sha256"],
        "channels": channels,
    }
