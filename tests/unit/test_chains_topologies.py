"""分层采样链拓扑识别与穿透保护最小夹具单测。"""

import pytest

from kelvinscope.chains import candidate, identify, identify_board
from kelvinscope.detection import detect


def _mk_board(components, pads, *, uuid="pcb-1", blocked=False):
    """构造最小离线板对象（含铜岛与连通区，无需依赖真实外部工程）。"""
    islands = []
    region_by_net = {}
    built_pads = []
    comp_ids = {c["ref"]: c["id"] for c in components}
    for idx, p in enumerate(pads):
        net = p.get("net", "")
        if net:
            if net not in region_by_net:
                region_by_net[net] = len(region_by_net)
            reg = region_by_net[net]
            isl_id = len(islands)
            islands.append({"id": isl_id, "layer": p.get("layer", 1), "net": net, "region": reg})
            isl_ids = [isl_id]
        else:
            isl_ids = []
        built_pads.append(
            {
                "id": p.get("id", f"{comp_ids[p['ref']]}/p{p['num']}_{idx}"),
                "component": comp_ids[p["ref"]],
                "ref": p["ref"],
                "num": str(p["num"]),
                "net": net,
                "layers": [p.get("layer", 1)],
                "islands": isl_ids,
                "center_mm": p.get("xy", [float(idx), 0.0]),
                "plated": p.get("plated", False),
                "source": {"file": "pcb/P1.epcb2", "line": idx + 1},
            }
        )
    board = {
        "uuid": uuid,
        "name": "P1",
        "components": components,
        "pads": built_pads,
        "islands": islands,
        "counts": {"components": len(components), "pads": len(built_pads)},
        "stack": [1, 2],
        "diagnostics": [{"level": "error", "code": "TEST_BLOCK"}] if blocked else [],
        "source": {"file": "pcb/P1.epcb2", "line": 1},
        "blocked": blocked,
    }
    detect(board, {})
    return board


def _mk_comp(
    ref,
    *,
    part="",
    value=None,
    footprint="SOIC-8",
    desc="",
    pin_names=None,
):
    return {
        "id": f"c_{ref}",
        "ref": ref,
        "part": part,
        "value": value,
        "footprint": footprint,
        "attributes": {
            "Manufacturer Part": part,
            "Description": desc,
            "Value": value or "",
        },
        "pin_names": dict(pin_names or {}),
        "pin_names_conflict": False,
        "sheet": {"file": "sch/P1.esch2", "line": 1},
        "source": {"file": "pcb/P1.epcb2", "line": 1},
    }


def _mk_dual_nets(board, *, files=None, tamper_pin=None, omit_pcb_value=()):
    """按板器件与焊盘生成同版双网表夹具。"""
    files = files or {"proj.eprj3": "sha-proj", "pcb/P1.epcb2": "sha-pcb"}
    sch_comps = {}
    pcb_comps = {}
    for c in board["components"]:
        ref = c["ref"]
        pin_map_sch = {}
        pin_map_pcb = {}
        pnames = c.get("pin_names") or {}
        seen = {}
        for p in board["pads"]:
            if p["ref"] != ref:
                continue
            num = str(p["num"])
            if num in seen:
                continue
            seen[num] = True
            net = p["net"]
            sch_net = net
            if tamper_pin and tamper_pin[:2] == (ref, num):
                sch_net = tamper_pin[2]
            pname = pnames.get(num, num)
            pin_map_sch[num] = {"number": num, "name": pname, "net": sch_net}
            pin_map_pcb[num] = {"number": num, "name": pname, "net": net}
        props_sch = {
            "Designator": ref,
            "Manufacturer Part": c["part"],
            "Value": c["value"] or "",
        }
        props_pcb = dict(props_sch)
        if ref in omit_pcb_value:
            props_pcb["Value"] = ""
        sch_comps[c["id"]] = {"props": props_sch, "pinInfoMap": pin_map_sch}
        pcb_comps[c["id"]] = {"props": props_pcb, "pinInfoMap": pin_map_pcb}
    data = {"project": {"files": files}, "pcbs": [board]}
    nets = {
        "uuid": board["uuid"],
        "files": dict(files),
        "schematic": {"components": sch_comps},
        "pcb": {"components": pcb_comps},
    }
    return data, nets


def _mcu(ref, net_pins):
    """构造 16 脚 MCU 夹具。"""
    pin_names = {str(i): f"PA{i}" for i in range(1, 17)}
    pads = []
    for i in range(1, 17):
        num = str(i)
        pads.append({"ref": ref, "num": num, "net": net_pins.get(num, "")})
    return (
        _mk_comp(ref, part="STM32_TEST", footprint="LQFP-48", desc="32位微控制器 MCU", pin_names=pin_names),
        pads,
    )


def test_half_bridge_direct_differential_compat_and_tamper():
    mcu_c, mcu_p = _mcu("U1", {"1": "MUADC"})
    comps = [
        _mk_comp("R21", part="SHUNT-0.5mR", value="0.5mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U3", part="CSA240", desc="电流感测放大器", pin_names={"2": "IN+", "3": "IN-", "8": "OUT", "4": "GND"}),
        _mk_comp("Q1", part="MOS_H", footprint="DFN5X6", pin_names={"1": "S", "2": "G", "3": "D"}),
        _mk_comp("Q2", part="MOS_L", footprint="DFN5X6", pin_names={"1": "S", "2": "G", "3": "D"}),
        _mk_comp("J2", part="PAD_HOLE", footprint="HDR-1", pin_names={"1": "1"}),
        mcu_c,
    ]
    pads = [
        {"ref": "R21", "num": "2", "net": "PHASE_A"},
        {"ref": "R21", "num": "1", "net": "MOTOR_A"},
        {"ref": "U3", "num": "2", "net": "PHASE_A"},
        {"ref": "U3", "num": "3", "net": "MOTOR_A"},
        {"ref": "U3", "num": "8", "net": "MUADC"},
        {"ref": "U3", "num": "4", "net": "GND"},
        {"ref": "Q1", "num": "1", "net": "PHASE_A"},
        {"ref": "Q1", "num": "2", "net": "GH"},
        {"ref": "Q1", "num": "3", "net": "VBUS"},
        {"ref": "Q2", "num": "3", "net": "PHASE_A"},
        {"ref": "Q2", "num": "2", "net": "GL"},
        {"ref": "Q2", "num": "1", "net": "GND"},
        {"ref": "J2", "num": "1", "net": "MOTOR_A", "plated": True},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    data, nets = _mk_dual_nets(b)
    res = identify(data, nets)
    assert res["verification_level"] == "dual_netlist"
    assert len(res["channels"]) == 1
    ch = res["channels"][0]
    assert ch["topology"] == "half_bridge_direct_differential"
    assert ch["output_type"] == "analog_adc"
    assert ch["needs_confirmation"] is False
    assert ch["polarity"] == 1
    cand = candidate(res)
    assert len(cand["channels"]) == 1
    assert set(cand["channels"][0]["evidence"]) == {
        "name", "shunt", "part", "ohm", "amp", "amp_part",
        "shunt_in", "shunt_out", "sense_plus", "sense_minus",
        "output", "adc", "sink", "high", "low", "high_rail", "low_rail", "polarity",
    }

    # 离线 project_only 线索不得绕过进入 candidate()
    offline = identify_board(b, data["project"])
    assert offline["verification_level"] == "project_only"
    assert offline["channels"][0]["needs_confirmation"] is True
    with pytest.raises(ValueError, match="双网表"):
        candidate(offline)

    # 缺少 verification_level 或 topology 字段时须失败关闭（fail-closed）
    missing_vlevel = {k: v for k, v in res.items() if k != "verification_level"}
    with pytest.raises(ValueError, match="双网表"):
        candidate(missing_vlevel)
    missing_topo = dict(
        res,
        channels=[{k: v for k, v in ch.items() if k != "topology"}],
    )
    with pytest.raises(ValueError, match="半桥直连"):
        candidate(missing_topo)

    # 篡改双网表应立即报错阻断
    _, bad_nets = _mk_dual_nets(b, tamper_pin=("U3", "2", "MOTOR_A"))
    with pytest.raises(ValueError, match="网表与铜面"):
        identify(data, bad_nets)


def test_bus_differential_analog_direct():
    mcu_c, mcu_p = _mcu("U101", {"8": "CURR_ADC_CH1"})
    comps = [
        _mk_comp("R122", part="LR2512-0.5mR", value="0.5mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U301", part="INA240", desc="双向零漂移电流感测放大器", pin_names={"2": "IN+", "3": "IN-", "8": "OUT", "4": "GND"}),
        mcu_c,
    ]
    pads = [
        {"ref": "R122", "num": "1", "net": "VBAT_BUS"},
        {"ref": "R122", "num": "2", "net": "VBAT_CH1"},
        {"ref": "U301", "num": "2", "net": "VBAT_BUS"},
        {"ref": "U301", "num": "3", "net": "VBAT_CH1"},
        {"ref": "U301", "num": "8", "net": "CURR_ADC_CH1"},
        {"ref": "U301", "num": "4", "net": "GND"},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    data, nets = _mk_dual_nets(b)
    res = identify(data, nets)
    assert len(res["channels"]) == 1
    ch = res["channels"][0]
    assert ch["topology"] == "bus_differential_analog"
    assert ch["output_type"] == "analog_adc"
    assert ch["needs_confirmation"] is True
    assert ch["polarity"] is None
    assert "sources" not in ch and "sink" not in ch
    assert ch["adc"]["ref"] == "U101" and ch["adc"]["pad"] == "8"
    assert ch["evidence_chain"]["sense_plus_path"]["hops"] == 0
    with pytest.raises(ValueError, match="半桥直连"):
        candidate(res)


def test_multichannel_0ohm_and_rc_filter_differential():
    mcu_c, mcu_p = _mcu("U1", {"1": "ADC_CH1", "2": "ADC_CH2"})
    comps = [
        # 通道 1：0 Ω 串阻 + 1 nF 差分电容 + 47 Ω / 1 nF 输出 RC
        _mk_comp("R1", part="RL2512F5R001", value="1mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R9", part="0603-0R", value="0Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R10", part="0603-0R", value="0Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("C42", part="C0603-1nF", value="1nF", footprint="C0603", desc="陶瓷电容", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R11", part="0603-47R", value="47Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("C44", part="C0603-1nF", value="1nF", footprint="C0603", desc="陶瓷电容", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U7", part="CSA_BI", desc="双向电流检测放大器", pin_names={"8": "IN+", "1": "IN-", "5": "OUT", "2": "GND"}),
        # 通道 2：10 Ω 串阻 + 100 Ω 输出 RC
        _mk_comp("R4", part="SHUNT-2mR", value="2mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R18", part="0603-10R", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R19", part="0603-10R", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R20", part="0603-100R", value="100Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U5", part="CSA_BI", desc="双向电流检测放大器", pin_names={"8": "IN+", "1": "IN-", "5": "OUT", "2": "GND"}),
        mcu_c,
    ]
    pads = [
        {"ref": "R1", "num": "1", "net": "CIN+"},
        {"ref": "R1", "num": "2", "net": "CIN-"},
        {"ref": "R9", "num": "1", "net": "CIN+"},
        {"ref": "R9", "num": "2", "net": "N_INP1"},
        {"ref": "R10", "num": "1", "net": "CIN-"},
        {"ref": "R10", "num": "2", "net": "N_INM1"},
        {"ref": "C42", "num": "1", "net": "N_INP1"},
        {"ref": "C42", "num": "2", "net": "N_INM1"},
        {"ref": "U7", "num": "8", "net": "N_INP1"},
        {"ref": "U7", "num": "1", "net": "N_INM1"},
        {"ref": "U7", "num": "5", "net": "N_OUT1"},
        {"ref": "U7", "num": "2", "net": "GND"},
        {"ref": "R11", "num": "1", "net": "N_OUT1"},
        {"ref": "R11", "num": "2", "net": "ADC_CH1"},
        {"ref": "C44", "num": "1", "net": "ADC_CH1"},
        {"ref": "C44", "num": "2", "net": "GND"},
        {"ref": "R4", "num": "1", "net": "CA+"},
        {"ref": "R4", "num": "2", "net": "CA-"},
        {"ref": "R18", "num": "1", "net": "CA+"},
        {"ref": "R18", "num": "2", "net": "N_INP2"},
        {"ref": "R19", "num": "1", "net": "CA-"},
        {"ref": "R19", "num": "2", "net": "N_INM2"},
        {"ref": "U5", "num": "8", "net": "N_INP2"},
        {"ref": "U5", "num": "1", "net": "N_INM2"},
        {"ref": "U5", "num": "5", "net": "N_OUT2"},
        {"ref": "U5", "num": "2", "net": "GND"},
        {"ref": "R20", "num": "1", "net": "N_OUT2"},
        {"ref": "R20", "num": "2", "net": "ADC_CH2"},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    res = identify_board(b)
    assert len(res["channels"]) == 2
    by_shunt = {c["shunt"]: c for c in res["channels"]}
    c1 = by_shunt["R1"]
    assert c1["topology"] == "bus_differential_analog"
    assert c1["amp"] == "U7" and c1["adc"]["ref"] == "U1" and c1["adc"]["pad"] == "1"
    ev1 = c1["evidence_chain"]
    assert ev1["sense_plus_path"]["via"][0]["ref"] == "R9"
    assert ev1["sense_minus_path"]["via"][0]["ref"] == "R10"
    assert any(x["ref"] == "C42" and x["kind"] == "differential" for x in ev1["input_filter_caps"])
    assert ev1["output_path"]["via"][0]["ref"] == "R11"
    assert any(x["ref"] == "C44" and x["kind"] == "to_ground" for x in ev1["output_path"]["filter_caps"])


def test_four_wire_kelvin_rc_and_i2c_digital_monitor():
    mcu_c, mcu_p = _mcu("U4", {"10": "I2C_SDA", "11": "I2C_SCL"})
    comps = [
        _mk_comp(
            "RSH1",
            part="WSK2512R0200BEA",
            value="20mΩ",
            footprint="RES-SMD_4P",
            desc="四端 Kelvin 采样电阻",
            pin_names={"1": "P1", "2": "E1", "3": "E2", "4": "P2"},
        ),
        _mk_comp("R37", part="0603-10R", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R38", part="0603-10R", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("C8", part="C0603-100nF", value="100nF", footprint="C0603", desc="陶瓷电容", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U12",
            part="DIG_MON_I2C",
            desc="I2C 双向电流/功率监测器",
            pin_names={"10": "IN+", "9": "IN-", "4": "SDA", "5": "SCL", "7": "GND"},
        ),
        # 同总线温度从机传感器，不应被误判为主控 host
        _mk_comp(
            "U9",
            part="TEMP_SLAVE",
            desc="温度传感器",
            pin_names={"1": "SDA", "2": "SCL", "3": "A0", "4": "A1", "5": "GND"},
        ),
        mcu_c,
    ]
    pads = [
        {"ref": "RSH1", "num": "1", "net": "PWR_IN"},
        {"ref": "RSH1", "num": "4", "net": "PWR_OUT"},
        {"ref": "RSH1", "num": "2", "net": "KELVIN_P"},
        {"ref": "RSH1", "num": "3", "net": "KELVIN_N"},
        {"ref": "R37", "num": "1", "net": "KELVIN_P"},
        {"ref": "R37", "num": "2", "net": "FILT_P"},
        {"ref": "R38", "num": "1", "net": "KELVIN_N"},
        {"ref": "R38", "num": "2", "net": "FILT_N"},
        {"ref": "C8", "num": "1", "net": "FILT_P"},
        {"ref": "C8", "num": "2", "net": "FILT_N"},
        {"ref": "U12", "num": "10", "net": "FILT_P"},
        {"ref": "U12", "num": "9", "net": "FILT_N"},
        {"ref": "U12", "num": "4", "net": "I2C_SDA"},
        {"ref": "U12", "num": "5", "net": "I2C_SCL"},
        {"ref": "U12", "num": "7", "net": "GND"},
        {"ref": "U9", "num": "1", "net": "I2C_SDA"},
        {"ref": "U9", "num": "2", "net": "I2C_SCL"},
        {"ref": "U9", "num": "3", "net": "GND"},
        {"ref": "U9", "num": "4", "net": "GND"},
        {"ref": "U9", "num": "5", "net": "GND"},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    data, nets = _mk_dual_nets(b)
    res = identify(data, nets)
    assert len(res["channels"]) == 1
    ch = res["channels"][0]
    assert ch["topology"] == "digital_current_monitor"
    assert ch["output_type"] == "digital_i2c"
    assert ch["adc"] is None
    assert ch["needs_confirmation"] is True
    assert ch["evidence_chain"]["kelvin_4wire"] is True
    assert ch["evidence_chain"]["shunt_terminals"]["pairing_confirmed"] is True
    assert [h["ref"] for h in ch["bus"]["host_candidates"]] == ["U4"]


def test_spi_digital_current_monitor():
    mcu_c, mcu_p = _mcu("U1", {"1": "SPI_SCK", "2": "SPI_MISO", "3": "SPI_CS"})
    comps = [
        _mk_comp("R1", part="SHUNT-5mR", value="5mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U2",
            part="SPI_PWR_MON",
            desc="SPI 数字功率监测器",
            pin_names={"1": "SENSE+", "2": "SENSE-", "3": "SCLK", "4": "MISO", "5": "CS", "6": "GND"},
        ),
        mcu_c,
    ]
    pads = [
        {"ref": "R1", "num": "1", "net": "SH_P"},
        {"ref": "R1", "num": "2", "net": "SH_N"},
        {"ref": "U2", "num": "1", "net": "SH_P"},
        {"ref": "U2", "num": "2", "net": "SH_N"},
        {"ref": "U2", "num": "3", "net": "SPI_SCK"},
        {"ref": "U2", "num": "4", "net": "SPI_MISO"},
        {"ref": "U2", "num": "5", "net": "SPI_CS"},
        {"ref": "U2", "num": "6", "net": "GND"},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    res = identify_board(b)
    assert len(res["channels"]) == 1
    ch = res["channels"][0]
    assert ch["topology"] == "digital_current_monitor"
    assert ch["output_type"] == "digital_spi"
    assert ch["adc"] is None
    assert [h["ref"] for h in ch["bus"]["host_candidates"]] == ["U1"]


def test_opamp_feedback_review_low_side_and_no_buffer_fp():
    mcu_c, mcu_p = _mcu("U3", {"8": "ADC_ISENSE", "9": "ADC_VBUS"})
    comps = [
        _mk_comp("R9", part="0603WAF100MT5E", value="0.1Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R10", part="0603-1K", value="1kΩ", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R11", part="0603-47K", value="47kΩ", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R12", part="0603-1K", value="1kΩ", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U4",
            part="DUAL_OPAMP",
            desc="单电源双运算放大器",
            pin_names={"1": "1OUT", "2": "1IN-", "3": "1IN+", "4": "GND", "5": "2IN+", "6": "2IN-", "7": "2OUT", "8": "VCC"},
        ),
        mcu_c,
    ]
    pads = [
        {"ref": "R9", "num": "1", "net": "LOAD_RET"},
        {"ref": "R9", "num": "2", "net": "GND"},
        {"ref": "R10", "num": "1", "net": "ISENSE_FB"},
        {"ref": "R10", "num": "2", "net": "GND"},
        {"ref": "R11", "num": "1", "net": "ISENSE_AMP"},
        {"ref": "R11", "num": "2", "net": "ISENSE_FB"},
        {"ref": "R12", "num": "1", "net": "ISENSE_AMP"},
        {"ref": "R12", "num": "2", "net": "ADC_ISENSE"},
        {"ref": "U4", "num": "3", "net": "LOAD_RET"},
        {"ref": "U4", "num": "2", "net": "ISENSE_FB"},
        {"ref": "U4", "num": "1", "net": "ISENSE_AMP"},
        {"ref": "U4", "num": "4", "net": "GND"},
        # 第二通道为单位增益电压缓冲器，不得误报
        {"ref": "U4", "num": "5", "net": "VBUS_DIV"},
        {"ref": "U4", "num": "6", "net": "ADC_VBUS"},
        {"ref": "U4", "num": "7", "net": "ADC_VBUS"},
        {"ref": "U4", "num": "8", "net": "5V"},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    data, nets = _mk_dual_nets(b, omit_pcb_value=("R9",))
    res = identify(data, nets)
    assert len(res["channels"]) == 1
    ch = res["channels"][0]
    assert ch["topology"] == "opamp_feedback_review"
    assert ch["output_type"] == "opamp_feedback_review"
    assert ch["review_status"] == "NEEDS_REVIEW"
    assert ch["needs_confirmation"] is True
    assert ch["polarity"] is None
    assert ch["adc"]["ref"] == "U3" and ch["adc"]["pad"] == "8"
    assert {x["ref"] for x in ch["evidence_chain"]["feedback_network"]} == {"R10", "R11"}
    assert "双网表部分缺失分流器 Value 字段" in ch["missing_inputs"]
    with pytest.raises(ValueError, match="半桥直连"):
        candidate(res)


def test_control_loop_hotswap_and_charger_excluded_from_channels():
    comps = [
        _mk_comp("R1", part="SHUNT-2mR", value="2mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U1",
            part="HOTSWAP_CTRL",
            desc="正高压热插拔和浪涌电流控制器",
            pin_names={"1": "SEN", "2": "VIN", "3": "UVLO", "4": "OVLO", "5": "GND", "6": "TIMER", "9": "OUT", "10": "GATE"},
        ),
        _mk_comp("Rs1", part="SHUNT-50mR", value="50mΩ", footprint="R1206", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U3",
            part="CHG_CTRL",
            desc="开关充电管理芯片",
            pin_names={"1": "CHRG", "2": "PROG", "8": "VS", "9": "BAT", "5": "GND"},
        ),
    ]
    pads = [
        {"ref": "R1", "num": "1", "net": "VIN"},
        {"ref": "R1", "num": "2", "net": "SENSE"},
        {"ref": "U1", "num": "1", "net": "SENSE"},
        {"ref": "U1", "num": "2", "net": "VIN"},
        {"ref": "U1", "num": "3", "net": "UVLO"},
        {"ref": "U1", "num": "4", "net": "GND"},
        {"ref": "U1", "num": "5", "net": "GND"},
        {"ref": "U1", "num": "6", "net": "TIMER"},
        {"ref": "U1", "num": "9", "net": "VOUT"},
        {"ref": "U1", "num": "10", "net": "GATE"},
        {"ref": "Rs1", "num": "1", "net": "CHG_VS"},
        {"ref": "Rs1", "num": "2", "net": "BAT_8V4"},
        {"ref": "U3", "num": "1", "net": "LED_CHRG"},
        {"ref": "U3", "num": "2", "net": "PROG_R"},
        {"ref": "U3", "num": "8", "net": "CHG_VS"},
        {"ref": "U3", "num": "9", "net": "BAT_8V4"},
        {"ref": "U3", "num": "5", "net": "GND"},
    ]
    b = _mk_board(comps, pads)
    data, nets = _mk_dual_nets(b)
    res = identify(data, nets)
    assert res["channels"] == []
    assert {(x["shunt"], x["ic"], x["topology"]) for x in res["excluded_loops"]} == {
        ("R1", "U1", "control_loop_non_sampling"),
        ("Rs1", "U3", "control_loop_non_sampling"),
    }


@pytest.mark.parametrize(
    "case",
    ["two_hops", "via_gnd", "via_custom_power_rail", "via_active_ic", "via_capacitor", "ambiguous_branch"],
)
def test_passthrough_guardrails_block_unsafe_paths(case):
    mcu_c, mcu_p = _mcu("U_MCU", {"1": "ADC_OUT"})
    comps = [
        _mk_comp("R_SH", part="SHUNT-2mR", value="2mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U_CSA", part="CSA_CHIP", desc="电流检测放大器", pin_names={"1": "IN+", "2": "IN-", "3": "OUT", "4": "GND"}),
        mcu_c,
    ]
    pads = [
        {"ref": "R_SH", "num": "1", "net": "SH_P"},
        {"ref": "R_SH", "num": "2", "net": "SH_N"},
        {"ref": "U_CSA", "num": "2", "net": "SH_N"},
        {"ref": "U_CSA", "num": "3", "net": "ADC_OUT"},
        {"ref": "U_CSA", "num": "4", "net": "GND"},
        *mcu_p,
    ]
    if case == "two_hops":
        comps.extend([
            _mk_comp("R1", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
            _mk_comp("R2", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        ])
        pads.extend([
            {"ref": "R1", "num": "1", "net": "SH_P"},
            {"ref": "R1", "num": "2", "net": "MID1"},
            {"ref": "R2", "num": "1", "net": "MID1"},
            {"ref": "R2", "num": "2", "net": "MID2"},
            {"ref": "U_CSA", "num": "1", "net": "MID2"},
        ])
    elif case == "via_gnd":
        comps.append(_mk_comp("R1", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}))
        pads.extend([
            {"ref": "R1", "num": "1", "net": "SH_P"},
            {"ref": "R1", "num": "2", "net": "GND"},
            {"ref": "U_CSA", "num": "1", "net": "GND"},
        ])
    elif case == "via_custom_power_rail":
        comps.extend([
            _mk_comp("R1", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
            _mk_comp("U_OTHER", part="LOGIC", desc="逻辑芯片", pin_names={"1": "VDD", "2": "A", "3": "GND"}),
        ])
        pads.extend([
            {"ref": "R1", "num": "1", "net": "SH_P"},
            {"ref": "R1", "num": "2", "net": "CUSTOM_NET_X"},
            {"ref": "U_OTHER", "num": "1", "net": "CUSTOM_NET_X"},
            {"ref": "U_OTHER", "num": "2", "net": "SIG_A"},
            {"ref": "U_OTHER", "num": "3", "net": "GND"},
            {"ref": "U_CSA", "num": "1", "net": "CUSTOM_NET_X"},
        ])
    elif case == "via_active_ic":
        comps.append(_mk_comp("U_BUF", part="BUF", desc="缓冲芯片", pin_names={"1": "IN", "2": "OUT", "3": "GND"}))
        pads.extend([
            {"ref": "U_BUF", "num": "1", "net": "SH_P"},
            {"ref": "U_BUF", "num": "2", "net": "BUF_OUT"},
            {"ref": "U_BUF", "num": "3", "net": "GND"},
            {"ref": "U_CSA", "num": "1", "net": "BUF_OUT"},
        ])
    elif case == "via_capacitor":
        comps.append(_mk_comp("C1", value="100nF", footprint="C0603", desc="陶瓷电容", pin_names={"1": "1", "2": "2"}))
        pads.extend([
            {"ref": "C1", "num": "1", "net": "SH_P"},
            {"ref": "C1", "num": "2", "net": "AC_COUPLED"},
            {"ref": "U_CSA", "num": "1", "net": "AC_COUPLED"},
        ])
    elif case == "ambiguous_branch":
        comps.extend([
            _mk_comp("R1", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
            _mk_comp("R2", value="10Ω", footprint="R0603", desc="贴片电阻", pin_names={"1": "1", "2": "2"}),
        ])
        pads.extend([
            {"ref": "R1", "num": "1", "net": "SH_P"},
            {"ref": "R1", "num": "2", "net": "MID_BRANCH"},
            {"ref": "R2", "num": "1", "net": "OTHER_NODE"},
            {"ref": "R2", "num": "2", "net": "MID_BRANCH"},
            {"ref": "U_CSA", "num": "1", "net": "MID_BRANCH"},
        ])

    b = _mk_board(comps, pads)
    res = identify_board(b)
    assert res["channels"] == []


def test_parallel_shunts_and_multi_channel_diff_pin_pairing():
    mcu_c, mcu_p = _mcu("U1", {"1": "INA_OUT", "2": "I2C_SDA", "3": "I2C_SCL"})
    comps = [
        _mk_comp("R_SHUNT1", part="SHUNT-1mR", value="1mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R_SHUNT2", part="SHUNT-1mR", value="1mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U_INA", part="CSA240", desc="电流感测放大器", pin_names={"2": "IN+", "3": "IN-", "8": "OUT", "4": "GND"}),
        _mk_comp("R_CH1", part="SHUNT-10mR", value="10mΩ", footprint="R1206", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("R_CH2", part="SHUNT-10mR", value="10mΩ", footprint="R1206", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U_MULTI",
            part="MULTI_I2C_MON",
            desc="三通道分流电压监测器",
            pin_names={"1": "IN+1", "2": "IN-1", "3": "IN+2", "4": "IN-2", "5": "SDA", "6": "SCL", "7": "GND"},
        ),
        mcu_c,
    ]
    pads = [
        {"ref": "R_SHUNT1", "num": "1", "net": "VBAT_IN"},
        {"ref": "R_SHUNT1", "num": "2", "net": "VBAT_BUS"},
        {"ref": "R_SHUNT2", "num": "1", "net": "VBAT_IN"},
        {"ref": "R_SHUNT2", "num": "2", "net": "VBAT_BUS"},
        {"ref": "U_INA", "num": "2", "net": "VBAT_IN"},
        {"ref": "U_INA", "num": "3", "net": "VBAT_BUS"},
        {"ref": "U_INA", "num": "8", "net": "INA_OUT"},
        {"ref": "U_INA", "num": "4", "net": "GND"},
        {"ref": "R_CH1", "num": "1", "net": "N1P"},
        {"ref": "R_CH1", "num": "2", "net": "N1N"},
        {"ref": "R_CH2", "num": "1", "net": "N2P"},
        {"ref": "R_CH2", "num": "2", "net": "N2N"},
        {"ref": "U_MULTI", "num": "1", "net": "N1P"},
        {"ref": "U_MULTI", "num": "2", "net": "N1N"},
        {"ref": "U_MULTI", "num": "3", "net": "N2P"},
        {"ref": "U_MULTI", "num": "4", "net": "N2N"},
        {"ref": "U_MULTI", "num": "5", "net": "I2C_SDA"},
        {"ref": "U_MULTI", "num": "6", "net": "I2C_SCL"},
        {"ref": "U_MULTI", "num": "7", "net": "GND"},
        *mcu_p,
    ]
    b = _mk_board(comps, pads)
    res = identify_board(b)
    by_amp = {}
    for ch in res["channels"]:
        by_amp.setdefault(ch["amp"], []).append(ch)
    assert len(by_amp["U_INA"]) == 1
    par = by_amp["U_INA"][0]
    assert par["ohm"] is None
    assert par["evidence_chain"]["parallel_shunts"] == ["R_SHUNT1", "R_SHUNT2"]
    assert "并联分流器等效阻值与均流待人工确认" in par["missing_inputs"]
    assert len(by_amp["U_MULTI"]) == 2
    assert {c["shunt"] for c in by_amp["U_MULTI"]} == {"R_CH1", "R_CH2"}


def test_digital_bus_host_filtering_i2c_and_spi_excludes_slave_peripherals():
    # I²C 场景：真实主控（含内置 ADC 描述的 MCU + 8 脚小 MCU）应保留；
    # 带 ADDR 的 10 脚 I²C 从机 ADC、带 A0/A1 的 16 脚从机 ADC、带 IO0..7+A0/A1 的 GPIO 扩展器、
    # 8 脚温感/EEPROM、同总线第二颗电流监测芯片均应从 host_candidates 排除。
    comps = [
        _mk_comp("R1", part="SHUNT-20mR", value="20mΩ", footprint="R1206", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U_MON",
            part="MON_I2C",
            desc="电流分流监测器",
            pin_names={"1": "IN+", "2": "IN-", "3": "SDA", "4": "SCL", "5": "A0", "6": "A1", "7": "GND"},
        ),
        _mk_comp(
            "U_MON2",
            part="MON_I2C_2",
            desc="电流分流监测器",
            pin_names={"1": "IN+", "2": "IN-", "3": "SDA", "4": "SCL", "5": "A0", "6": "A1", "7": "GND"},
        ),
        _mk_comp(
            "U_MCU_MAIN",
            part="CTRL32",
            desc="32-bit MCU with 12-bit ADC",
            pin_names={
                "1": "PA0",
                "2": "PB6",
                "3": "PB7",
                "4": "NRST",
                "5": "SWDIO",
                "6": "VDD",
                "7": "GND",
            },
        ),
        _mk_comp(
            "U_MCU_TINY",
            part="TINY8",
            desc="",
            pin_names={"1": "PA0", "2": "PA1", "3": "PA2", "4": "NRST", "5": "SWDIO", "6": "VDD", "7": "GND", "8": "PA3"},
        ),
        _mk_comp(
            "U_MCU_A0A1",
            part="MEGA328",
            desc="8-bit MCU",
            pin_names={"1": "A0", "2": "A1", "3": "A2", "4": "SDA", "5": "SCL", "6": "VCC", "7": "GND"},
        ),
        _mk_comp(
            "U_SLAVE_ADC10",
            part="EXT_ADC_10",
            desc="16-bit I2C 模数转换器 ADC",
            pin_names={
                "1": "ADDR",
                "2": "ALERT",
                "3": "GND",
                "4": "AIN0",
                "5": "AIN1",
                "6": "AIN2",
                "7": "AIN3",
                "8": "VDD",
                "9": "SDA",
                "10": "SCL",
            },
        ),
        _mk_comp(
            "U_SLAVE_ADC16",
            part="EXT_ADC_16",
            desc="8通道采样模数转换器",
            pin_names={
                **{str(i): f"CH{i - 1}" for i in range(1, 9)},
                "9": "GND",
                "10": "VREF",
                "11": "A0",
                "12": "A1",
                "13": "SDA",
                "14": "SCL",
                "15": "VDD",
                "16": "COM",
            },
        ),
        _mk_comp(
            "U_IO_EXP",
            part="EXP16",
            desc="",
            pin_names={
                **{str(i): f"IO{i - 1}" for i in range(1, 13)},
                "13": "A0",
                "14": "A1",
                "15": "A2",
                "16": "SDA",
                "17": "SCL",
                "18": "INT",
                "19": "VDD",
                "20": "GND",
            },
        ),
        _mk_comp(
            "U_TEMP",
            part="TEMP_SNS",
            desc="温度传感器",
            pin_names={"1": "SDA", "2": "SCL", "3": "ALERT", "4": "GND", "5": "A2", "6": "A1", "7": "A0", "8": "VDD"},
        ),
        # SPI 场景：真实 MCU 保留，16 脚无 ADDR 独立 SPI 从机 ADC 排除
        _mk_comp("R2", part="SHUNT-10mR", value="10mΩ", footprint="R1206", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp(
            "U_SPI_MON",
            part="MON_SPI",
            desc="SPI 电流监测器",
            pin_names={"1": "IN+", "2": "IN-", "3": "SCLK", "4": "MOSI", "5": "MISO", "6": "CS", "7": "GND"},
        ),
        _mk_comp(
            "U_SPI_MCU",
            part="SPI_HOST",
            desc="",
            pin_names={"1": "PA4", "2": "PA5", "3": "PA6", "4": "PA7", "5": "SWDIO", "6": "SWCLK", "7": "VDD", "8": "GND"},
        ),
        _mk_comp(
            "U_SPI_ADC",
            part="EXT_SPI_ADC",
            desc="16-bit SAR ADC",
            pin_names={
                **{str(i): f"AIN{i - 1}" for i in range(1, 9)},
                "9": "SCLK",
                "10": "DIN",
                "11": "DOUT",
                "12": "CS",
                "13": "REF",
                "14": "AVDD",
                "15": "DVDD",
                "16": "GND",
            },
        ),
    ]
    pads = [
        {"ref": "R1", "num": "1", "net": "SH1_P"},
        {"ref": "R1", "num": "2", "net": "SH1_N"},
        {"ref": "U_MON", "num": "1", "net": "SH1_P"},
        {"ref": "U_MON", "num": "2", "net": "SH1_N"},
        {"ref": "U_MON", "num": "3", "net": "I2C_SDA"},
        {"ref": "U_MON", "num": "4", "net": "I2C_SCL"},
        {"ref": "U_MON", "num": "5", "net": "GND"},
        {"ref": "U_MON", "num": "6", "net": "GND"},
        {"ref": "U_MON", "num": "7", "net": "GND"},
        {"ref": "U_MON2", "num": "3", "net": "I2C_SDA"},
        {"ref": "U_MON2", "num": "4", "net": "I2C_SCL"},
        {"ref": "U_MON2", "num": "7", "net": "GND"},
        {"ref": "U_MCU_MAIN", "num": "2", "net": "I2C_SCL"},
        {"ref": "U_MCU_MAIN", "num": "3", "net": "I2C_SDA"},
        {"ref": "U_MCU_MAIN", "num": "7", "net": "GND"},
        {"ref": "U_MCU_TINY", "num": "1", "net": "I2C_SDA"},
        {"ref": "U_MCU_TINY", "num": "2", "net": "I2C_SCL"},
        {"ref": "U_MCU_TINY", "num": "7", "net": "GND"},
        {"ref": "U_MCU_A0A1", "num": "4", "net": "I2C_SDA"},
        {"ref": "U_MCU_A0A1", "num": "5", "net": "I2C_SCL"},
        {"ref": "U_MCU_A0A1", "num": "7", "net": "GND"},
        {"ref": "U_SLAVE_ADC10", "num": "9", "net": "I2C_SDA"},
        {"ref": "U_SLAVE_ADC10", "num": "10", "net": "I2C_SCL"},
        {"ref": "U_SLAVE_ADC10", "num": "3", "net": "GND"},
        {"ref": "U_SLAVE_ADC16", "num": "13", "net": "I2C_SDA"},
        {"ref": "U_SLAVE_ADC16", "num": "14", "net": "I2C_SCL"},
        {"ref": "U_SLAVE_ADC16", "num": "9", "net": "GND"},
        {"ref": "U_IO_EXP", "num": "16", "net": "I2C_SDA"},
        {"ref": "U_IO_EXP", "num": "17", "net": "I2C_SCL"},
        {"ref": "U_IO_EXP", "num": "20", "net": "GND"},
        {"ref": "U_TEMP", "num": "1", "net": "I2C_SDA"},
        {"ref": "U_TEMP", "num": "2", "net": "I2C_SCL"},
        {"ref": "U_TEMP", "num": "4", "net": "GND"},
        {"ref": "R2", "num": "1", "net": "SH2_P"},
        {"ref": "R2", "num": "2", "net": "SH2_N"},
        {"ref": "U_SPI_MON", "num": "1", "net": "SH2_P"},
        {"ref": "U_SPI_MON", "num": "2", "net": "SH2_N"},
        {"ref": "U_SPI_MON", "num": "3", "net": "SPI_SCK"},
        {"ref": "U_SPI_MON", "num": "4", "net": "SPI_MOSI"},
        {"ref": "U_SPI_MON", "num": "5", "net": "SPI_MISO"},
        {"ref": "U_SPI_MON", "num": "6", "net": "SPI_CS"},
        {"ref": "U_SPI_MON", "num": "7", "net": "GND"},
        {"ref": "U_SPI_MCU", "num": "1", "net": "SPI_CS"},
        {"ref": "U_SPI_MCU", "num": "2", "net": "SPI_SCK"},
        {"ref": "U_SPI_MCU", "num": "3", "net": "SPI_MISO"},
        {"ref": "U_SPI_MCU", "num": "4", "net": "SPI_MOSI"},
        {"ref": "U_SPI_MCU", "num": "8", "net": "GND"},
        {"ref": "U_SPI_ADC", "num": "9", "net": "SPI_SCK"},
        {"ref": "U_SPI_ADC", "num": "10", "net": "SPI_MOSI"},
        {"ref": "U_SPI_ADC", "num": "11", "net": "SPI_MISO"},
        {"ref": "U_SPI_ADC", "num": "12", "net": "SPI_CS"},
        {"ref": "U_SPI_ADC", "num": "16", "net": "GND"},
    ]
    res = identify_board(_mk_board(comps, pads))
    by_amp = {c["amp"]: c for c in res["channels"]}
    i2c_hosts = [h["ref"] for h in by_amp["U_MON"]["evidence_chain"]["bus"]["host_candidates"]]
    assert i2c_hosts == ["U_MCU_A0A1", "U_MCU_MAIN", "U_MCU_TINY"]
    assert by_amp["U_MON"]["needs_confirmation"] is True
    spi_hosts = [h["ref"] for h in by_amp["U_SPI_MON"]["evidence_chain"]["bus"]["host_candidates"]]
    assert spi_hosts == ["U_SPI_MCU"]


def test_standalone_i2c_adc_remains_valid_analog_receiver():
    # 独立带 ADDR 的 I²C 从机 ADC 不能做总线主机，但仍必须作为模拟采样输出接收端被识别。
    comps = [
        _mk_comp("R1", part="SHUNT-5mR", value="5mΩ", footprint="R2512", desc="采样电阻", pin_names={"1": "1", "2": "2"}),
        _mk_comp("U_CSA", part="CSA_ANALOG", desc="电流感测放大器", pin_names={"1": "IN+", "2": "IN-", "3": "OUT", "4": "GND"}),
        _mk_comp(
            "U_EXT_ADC",
            part="EXT_ADC_10",
            desc="16-bit I2C 模数转换器 ADC",
            pin_names={
                "1": "ADDR",
                "2": "GND",
                "3": "AIN0",
                "4": "AIN1",
                "5": "SDA",
                "6": "SCL",
                "7": "VDD",
            },
        ),
    ]
    pads = [
        {"ref": "R1", "num": "1", "net": "BUS_IN"},
        {"ref": "R1", "num": "2", "net": "BUS_OUT"},
        {"ref": "U_CSA", "num": "1", "net": "BUS_IN"},
        {"ref": "U_CSA", "num": "2", "net": "BUS_OUT"},
        {"ref": "U_CSA", "num": "3", "net": "ISENSE_OUT"},
        {"ref": "U_CSA", "num": "4", "net": "GND"},
        {"ref": "U_EXT_ADC", "num": "1", "net": "GND"},
        {"ref": "U_EXT_ADC", "num": "2", "net": "GND"},
        {"ref": "U_EXT_ADC", "num": "3", "net": "ISENSE_OUT"},
        {"ref": "U_EXT_ADC", "num": "4", "net": ""},
        {"ref": "U_EXT_ADC", "num": "5", "net": "I2C_SDA"},
        {"ref": "U_EXT_ADC", "num": "6", "net": "I2C_SCL"},
        {"ref": "U_EXT_ADC", "num": "7", "net": "V33"},
    ]
    res = identify_board(_mk_board(comps, pads))
    assert len(res["channels"]) == 1
    ch = res["channels"][0]
    assert ch["topology"] == "bus_differential_analog"
    assert ch["output_type"] == "analog_adc"
    assert ch["adc"]["ref"] == "U_EXT_ADC"
    assert ch["adc"]["pad"] == "3"
