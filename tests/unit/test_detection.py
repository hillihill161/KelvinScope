import pytest
from conftest import head, pad, shunt

from kelvinscope.api import analyze
from kelvinscope.detection import detect, ohms, part_ohms


@pytest.mark.parametrize(
    "text,r",
    [
        ("R005", 0.005),
        ("5mΩ", 0.005),
        ("0.005Ω", 0.005),
        ("R010", 0.01),
        ("10mR", 0.01),
        ("0R001", 0.001),
        ("1 MΩ", 1e6),
        ("5.1kΩ", 5100),
        ("5 mOhm", 0.005),
        ("5uF", None),
        ("unknown", None),
        ("0R", 0),
    ],
)
def test_ohms(text, r):
    assert ohms(text) == r


def test_manual(factory):
    f = factory(shunt())
    obj = analyze(f)["pcbs"][0]["shunts"][0]
    assert obj["negative"]["net"] == "GND" and obj["needs_confirmation"]
    spec = {
        "ref": "RS8",
        "ohm": 0.003,
        "positive": {"pad": "2", "net": "GND"},
        "negative": {"pad": "1", "net": "BUS"},
    }
    cfg = {
        "pcbs": {
            "P": {
                "targets": [spec],
                "ports": {"sense": {"ref": "RS8", "pad": "2", "net": "GND"}},
            }
        }
    }
    b = analyze(f, cfg)["pcbs"][0]
    assert not b["blocked"] and b["ports"]["sense"]["num"] == "2"
    assert (
        b["shunts"][0]["resistance_ohm"] == 0.003
        and not b["shunts"][0]["needs_confirmation"]
    )
    assert b["components"][0]["resistance_ohm"] == 0.005
    spec["negative"]["net"] = "OUT"
    assert analyze(f, cfg)["pcbs"][0]["blocked"]


def test_point_port_and_ambiguity(factory):
    f = factory([head(), pad("a", num="1"), pad("b", x=20, num="1")])
    cfg = {
        "pcbs": {"p": {"ports": {"in": {"net": "N", "layer": 1, "xy_mm": [0.05, 0]}}}}
    }
    assert analyze(f, cfg)["pcbs"][0]["ports"]["in"]["islands"] == [0]
    for spec in (
        {"net": "N", "layer": 2, "xy_mm": [0.05, 0]},
        {"net": "N", "pad": "1"},
    ):
        cfg["pcbs"]["p"]["ports"]["bad"] = spec
        assert analyze(f, cfg)["pcbs"][0]["blocked"]


@pytest.mark.parametrize(
    "part,expected",
    [
        ("LMJ25NF2P0R002", 0.002),
        ("MA251230FR003MZ", 0.003),
        ("RL2512F5R001", 0.001),
        ("WSK2512R0200BEA", 0.02),
        ("LR2512D-3W-0.5mR-1%", 0.0005),
        ("HoJLR2512-3W-82mR-1%", 0.082),
        ("RL2512L002", 0.002),
        ("WSL25122L00FEA", 0.002),
        # 对抗性普通型号数字，必须返回 None 避免误报
        ("0603WAF100MT5E", None),
        ("0402WGF1004TCE", None),
        ("ASR-K-3-2F", None),
        ("YLR12-3-0.5F-W", None),
        ("WB_R1206_R_1", None),
        ("FOC_R02_REV1", None),
        ("ABCR0023XYZ", None),
        ("WSL2512L5000FEA", None),
        ("LM5069MM-2/NOPB", None),
        ("INA241A1IDDFR", None),
    ],
)
def test_part_ohms_conservative(part, expected):
    val, _token, _rule = part_ohms(part)
    if expected is None:
        assert val is None
    else:
        assert val == pytest.approx(expected)


def test_value_part_conflict_warning_and_gate():
    board = {
        "components": [
            {
                "id": "r31",
                "ref": "R31",
                "part": "LMJ25NF2P0R002",
                "value": "25mΩ",
                "footprint": "R2512",
                "attributes": {
                    "Manufacturer Part": "LMJ25NF2P0R002",
                    "Description": "合金电阻",
                },
                "source": {"file": "pcb/P.epcb2", "line": 10},
            },
            {
                "id": "r32",
                "ref": "R32",
                "part": "LMJ25NF2P0R002",
                "value": "2mΩ",
                "footprint": "R2512",
                "attributes": {
                    "Manufacturer Part": "LMJ25NF2P0R002",
                    "Description": "合金电阻",
                },
                "source": {"file": "pcb/P.epcb2", "line": 11},
            },
        ],
        "pads": [
            {"id": "p1", "component": "r31", "ref": "R31", "num": "1", "net": "N1", "islands": [0], "center_mm": [0, 0]},
            {"id": "p2", "component": "r31", "ref": "R31", "num": "2", "net": "N2", "islands": [1], "center_mm": [2, 0]},
            {"id": "p3", "component": "r32", "ref": "R32", "num": "1", "net": "N3", "islands": [2], "center_mm": [0, 5]},
            {"id": "p4", "component": "r32", "ref": "R32", "num": "2", "net": "N4", "islands": [3], "center_mm": [2, 5]},
        ],
        "diagnostics": [],
        "source": {"file": "pcb/P.epcb2", "line": 1},
    }
    detect(board, {})
    by_ref = {s["ref"]: s for s in board["shunts"]}
    assert "value_conflict" in by_ref["R31"]
    assert by_ref["R31"]["needs_confirmation"] is True
    assert "value_conflict" not in by_ref["R32"]
    conflicts = [d for d in board["diagnostics"] if d["code"] == "VALUE_PART_CONFLICT"]
    assert len(conflicts) == 1 and conflicts[0]["level"] == "warning"

    # targets 未显式给 ohm 时仍禁止解除确认
    board["diagnostics"] = []
    detect(
        board,
        {
            "targets": [
                {
                    "ref": "R31",
                    "positive": {"pad": "1", "net": "N1"},
                    "negative": {"pad": "2", "net": "N2"},
                }
            ]
        },
    )
    assert any(d["code"] == "BAD_CONFIG" for d in board["diagnostics"])
    assert board["shunts"][0]["needs_confirmation"] is True

    # targets 显式给 ohm 后保留冲突告警但记录 resolved_by_config
    board["diagnostics"] = []
    detect(
        board,
        {
            "targets": [
                {
                    "ref": "R31",
                    "ohm": 0.002,
                    "positive": {"pad": "1", "net": "N1"},
                    "negative": {"pad": "2", "net": "N2"},
                }
            ]
        },
    )
    assert any(d["code"] == "VALUE_PART_CONFLICT" for d in board["diagnostics"])
    assert board["shunts"][0]["value_conflict"]["resolved_by_config"] is True
    assert board["shunts"][0]["needs_confirmation"] is False


def test_non_shunt_sensors_hall_and_integrated_driver():
    board = {
        "components": [
            {
                "id": "u_hall",
                "ref": "U111",
                "part": "HALL_ISO_20A",
                "value": None,
                "footprint": "SOP-8",
                "attributes": {"Description": "隔离霍尔电流传感器 20A"},
                "pin_names": {"1": "IP+", "2": "IP-", "7": "OUT", "5": "GND"},
                "source": {"file": "pcb/P.epcb2", "line": 1},
            },
            {
                "id": "u_drv_int",
                "ref": "U4",
                "part": "HBRIDGE_INT",
                "value": None,
                "footprint": "HTSSOP-16",
                "attributes": {"Description": "具有集成电流检测反馈功能的 40V H 桥电机驱动器"},
                "pin_names": {"6": "IPROPI", "8": "OUT1", "10": "OUT2", "11": "VM"},
                "source": {"file": "pcb/P.epcb2", "line": 2},
            },
            # 反例：普通栅极驱动器、外接分流驱动器、霍尔位置开关均不得误报
            {
                "id": "u_gate",
                "ref": "U201",
                "part": "GATE_DRV",
                "value": None,
                "footprint": "QFN-24",
                "attributes": {"Description": "三相 250V 栅极驱动器"},
                "pin_names": {"1": "HIN1", "2": "LIN1"},
                "source": {"file": "pcb/P.epcb2", "line": 3},
            },
            {
                "id": "u_ext",
                "ref": "U202",
                "part": "EXT_DRV",
                "value": None,
                "footprint": "QFN-24",
                "attributes": {"Description": "有刷直流电机驱动器"},
                "pin_names": {"20": "SN", "21": "SP", "11": "SO", "1": "VM"},
                "source": {"file": "pcb/P.epcb2", "line": 4},
            },
            {
                "id": "u_sw",
                "ref": "U203",
                "part": "HALL_SW",
                "value": None,
                "footprint": "SOT-23",
                "attributes": {"Description": "全极霍尔开关位置传感器"},
                "pin_names": {"1": "VDD", "2": "GND", "3": "OUT"},
                "source": {"file": "pcb/P.epcb2", "line": 5},
            },
        ],
        "pads": [],
        "diagnostics": [],
        "source": {"file": "pcb/P.epcb2", "line": 1},
    }
    detect(board, {})
    assert board["shunts"] == []
    kinds = {x["ref"]: x["kind"] for x in board["non_shunt_sensors"]}
    assert kinds == {
        "U111": "hall_or_magnetic_current_sensor",
        "U4": "integrated_driver_current_sense",
    }
    assert all(x["model_applicable"] is False for x in board["non_shunt_sensors"])
    infos = [d for d in board["diagnostics"] if d["code"] == "NON_SHUNT_SENSING"]
    assert len(infos) == 2 and all(d["level"] == "info" for d in infos)


def test_small_current_high_ohm_configurable_entry(factory):
    board = {
        "components": [
            {
                "id": "r10",
                "ref": "R10",
                "part": "ARG05BTC0020",
                "value": "2Ω",
                "footprint": "R0805",
                "attributes": {"Description": "精密薄膜电阻"},
                "source": {"file": "pcb/P.epcb2", "line": 1},
            },
            {
                "id": "r99",
                "ref": "R99",
                "part": "R0603-2R",
                "value": "2Ω",
                "footprint": "R0603",
                "attributes": {"Description": "普通贴片电阻"},
                "source": {"file": "pcb/P.epcb2", "line": 2},
            },
            {
                "id": "u5",
                "ref": "U5",
                "part": "INA199",
                "value": None,
                "footprint": "SC70-6",
                "attributes": {"Description": "双向零漂移电流分流监控器"},
                "pin_names": {"4": "IN+", "5": "IN-", "6": "OUT"},
                "source": {"file": "pcb/P.epcb2", "line": 3},
            },
        ],
        "pads": [
            {"id": "a1", "component": "r10", "ref": "R10", "num": "1", "net": "S_IN-", "islands": [0], "center_mm": [0, 0]},
            {"id": "a2", "component": "r10", "ref": "R10", "num": "2", "net": "S_IN+", "islands": [1], "center_mm": [1, 0]},
            {"id": "b1", "component": "r99", "ref": "R99", "num": "1", "net": "LED_A", "islands": [2], "center_mm": [0, 3]},
            {"id": "b2", "component": "r99", "ref": "R99", "num": "2", "net": "LED_K", "islands": [3], "center_mm": [1, 3]},
            {"id": "c1", "component": "u5", "ref": "U5", "num": "4", "net": "S_IN+", "islands": [1], "center_mm": [2, 0]},
            {"id": "c2", "component": "u5", "ref": "U5", "num": "5", "net": "S_IN-", "islands": [0], "center_mm": [2, 1]},
        ],
        "diagnostics": [],
        "source": {"file": "pcb/P.epcb2", "line": 1},
    }
    # 默认 <= 0.1 Ω 保持 0 误报
    detect(board, {})
    assert board["shunts"] == []

    # 启用 small_current_mode：仅匹配专用电流检测放大器差分输入的 R10 入选，普通 R99 不误报
    detect(board, {"small_current_mode": True})
    assert [s["ref"] for s in board["shunts"]] == ["R10"]
    assert board["shunts"][0]["needs_confirmation"] is True

    # 显式指定 max_shunt_ohm：允许覆盖至 2.5 Ω 且仍保持 needs_confirmation=True
    detect(board, {"max_shunt_ohm": 2.5})
    assert {s["ref"] for s in board["shunts"]} == {"R10", "R99"}
    assert all(s["needs_confirmation"] is True for s in board["shunts"])

    # 拒绝 bool 陷阱（True 是 int 子类）与非正/NaN
    f = factory(shunt())
    for bad in (True, -1, 0, float("nan"), "2"):
        with pytest.raises(ValueError, match="max_shunt_ohm"):
            analyze(f, {"pcbs": {"P": {"max_shunt_ohm": bad}}})
